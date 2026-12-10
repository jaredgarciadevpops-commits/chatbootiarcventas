"""Base de datos PostgreSQL: conversaciones, mensajes, cola de eventos, preguntas y conocimiento."""
from contextlib import contextmanager

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

import config

pool = ConnectionPool(
    config.DATABASE_URL,
    min_size=2,
    max_size=config.MAX_CONEXIONES,
    timeout=10,
    kwargs={"autocommit": True, "row_factory": dict_row},
    open=True,
)

# Campos que el bot puede modificar
CAMPOS_EDITABLES = {"nombre", "necesidad", "notas", "etapa", "handoff", "optout", "seguimientos"}

ESQUEMA = [
    """CREATE TABLE IF NOT EXISTS conversaciones (
        id TEXT PRIMARY KEY,
        canal TEXT NOT NULL,
        nombre TEXT,
        necesidad TEXT,
        notas TEXT,
        etapa TEXT NOT NULL DEFAULT 'explorando',
        handoff INTEGER NOT NULL DEFAULT 0,
        optout INTEGER NOT NULL DEFAULT 0,
        seguimientos INTEGER NOT NULL DEFAULT 0,
        ultimo_mensaje_cliente TIMESTAMPTZ,
        creada TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS mensajes (
        id BIGSERIAL PRIMARY KEY,
        conv_id TEXT NOT NULL,
        rol TEXT NOT NULL,
        contenido TEXT NOT NULL,
        fecha TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS mensajes_conv_idx ON mensajes (conv_id, id)",
    """CREATE TABLE IF NOT EXISTS cola (
        id BIGSERIAL PRIMARY KEY,
        tipo TEXT NOT NULL,
        datos JSONB NOT NULL,
        estado TEXT NOT NULL DEFAULT 'pendiente',
        intentos INTEGER NOT NULL DEFAULT 0,
        tomada TIMESTAMPTZ,
        creada TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS cola_estado_idx ON cola (estado, id)",
    """CREATE TABLE IF NOT EXISTS procesados (
        clave TEXT PRIMARY KEY,
        fecha TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS preguntas (
        id BIGSERIAL PRIMARY KEY,
        conv_id TEXT,
        pregunta TEXT NOT NULL,
        estado TEXT NOT NULL DEFAULT 'pendiente',
        respuesta TEXT,
        entregada BOOLEAN NOT NULL DEFAULT false,
        creada TIMESTAMPTZ NOT NULL DEFAULT now(),
        respondida TIMESTAMPTZ
    )""",
    """CREATE TABLE IF NOT EXISTS conocimiento (
        id BIGSERIAL PRIMARY KEY,
        tema TEXT,
        contenido TEXT NOT NULL,
        fecha TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS eventos (
        id BIGSERIAL PRIMARY KEY,
        conv_id TEXT,
        tipo TEXT NOT NULL,
        detalle TEXT,
        fecha TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
]


def iniciar():
    with pool.connection() as c:
        for sentencia in ESQUEMA:
            c.execute(sentencia)


def _q(sql, params=(), uno=False):
    with pool.connection() as c:
        cur = c.execute(sql, params)
        if cur.description is None:
            return None
        return cur.fetchone() if uno else cur.fetchall()


@contextmanager
def bloqueo_conversacion(conv_id):
    """Un mensaje a la vez por conversación, para no responder en desorden."""
    with pool.connection() as c:
        c.execute("SELECT pg_advisory_lock(hashtext(%s))", (conv_id,))
        try:
            yield
        finally:
            c.execute("SELECT pg_advisory_unlock(hashtext(%s))", (conv_id,))


# ---------- Cola de eventos (la web solo encola; los hilos del worker procesan) ----------

def encolar_varios(items):
    if not items:
        return
    with pool.connection() as c:
        with c.cursor() as cur:
            cur.executemany(
                "INSERT INTO cola (tipo, datos) VALUES (%s, %s)",
                [(tipo, Jsonb(datos)) for tipo, datos in items],
            )


def tomar_de_cola():
    return _q(
        """UPDATE cola SET estado = 'procesando', tomada = now(), intentos = intentos + 1
           WHERE id = (
               SELECT id FROM cola
               WHERE estado = 'pendiente'
                  OR (estado = 'procesando' AND tomada < now() - interval '5 minutes')
               ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED
           )
           RETURNING id, tipo, datos, intentos""",
        uno=True,
    )


def cerrar_item(item_id, estado):
    _q("UPDATE cola SET estado = %s WHERE id = %s", (estado, item_id))


def marcar_procesado(clave):
    """Devuelve False si este evento ya se procesó (Meta a veces reenvía webhooks)."""
    fila = _q(
        "INSERT INTO procesados (clave) VALUES (%s) ON CONFLICT DO NOTHING RETURNING clave",
        (clave,),
        uno=True,
    )
    return fila is not None


def limpiar():
    _q("DELETE FROM cola WHERE estado = 'hecho' AND creada < now() - interval '3 days'")
    _q("DELETE FROM procesados WHERE fecha < now() - interval '30 days'")


# ---------- Conversaciones ----------

def asegurar_conversacion(conv_id, canal, nombre=None):
    _q(
        """INSERT INTO conversaciones (id, canal, nombre) VALUES (%s, %s, %s)
           ON CONFLICT (id) DO UPDATE SET nombre = COALESCE(conversaciones.nombre, EXCLUDED.nombre)""",
        (conv_id, canal, nombre),
    )


def obtener(conv_id):
    return _q("SELECT * FROM conversaciones WHERE id = %s", (conv_id,), uno=True)


def actualizar(conv_id, **campos):
    campos = {k: v for k, v in campos.items() if k in CAMPOS_EDITABLES and v is not None}
    if campos:
        sets = ", ".join(f"{k} = %s" for k in campos)
        _q(f"UPDATE conversaciones SET {sets} WHERE id = %s", (*campos.values(), conv_id))


def marcar_cliente_escribio(conv_id):
    # Al escribir el cliente se reinicia el contador de seguimientos
    _q(
        "UPDATE conversaciones SET ultimo_mensaje_cliente = now(), seguimientos = 0 WHERE id = %s",
        (conv_id,),
    )


def para_seguimiento():
    """Clientes que dejaron de responder dentro de la ventana de 24 horas."""
    filas = _q(
        """SELECT * FROM conversaciones
           WHERE seguimientos < 1 AND handoff = 0 AND optout = 0
             AND etapa <> 'no_interesado'
             AND ultimo_mensaje_cliente BETWEEN now() - interval '22 hours'
                                           AND now() - interval '2 hours'"""
    )
    return [f for f in filas if ultimo_rol(f["id"]) == "assistant"]


def registrar_evento(conv_id, tipo, detalle=""):
    _q("INSERT INTO eventos (conv_id, tipo, detalle) VALUES (%s, %s, %s)", (conv_id, tipo, detalle))


# ---------- Mensajes ----------

def agregar_mensaje(conv_id, rol, contenido):
    _q("INSERT INTO mensajes (conv_id, rol, contenido) VALUES (%s, %s, %s)", (conv_id, rol, contenido))


def historial(conv_id, limite=20):
    filas = _q(
        """SELECT t.rol, t.contenido FROM
           (SELECT id, rol, contenido FROM mensajes WHERE conv_id = %s ORDER BY id DESC LIMIT %s) t
           ORDER BY t.id""",
        (conv_id, limite),
    )
    mensajes = [{"role": f["rol"], "content": f["contenido"]} for f in filas]
    # La conversación para Claude debe empezar con un mensaje del cliente
    while mensajes and mensajes[0]["role"] != "user":
        mensajes.pop(0)
    return mensajes


def ultimo_rol(conv_id):
    fila = _q("SELECT rol FROM mensajes WHERE conv_id = %s ORDER BY id DESC LIMIT 1", (conv_id,), uno=True)
    return fila["rol"] if fila else None


def transcripciones(horas=24, max_conversaciones=40, max_mensajes=30):
    h = float(horas)
    ids = _q(
        "SELECT DISTINCT conv_id FROM mensajes WHERE fecha >= now() - %s * interval '1 hour' LIMIT %s",
        (h, max_conversaciones),
    )
    bloques = []
    for fila in ids:
        msgs = _q(
            "SELECT rol, contenido FROM mensajes WHERE conv_id = %s "
            "AND fecha >= now() - %s * interval '1 hour' ORDER BY id",
            (fila["conv_id"], h),
        )
        lineas = [f"{'Cliente' if m['rol'] == 'user' else 'Bot'}: {m['contenido']}" for m in msgs[-max_mensajes:]]
        bloques.append(f"--- {fila['conv_id']} ---\n" + "\n".join(lineas))
    return "\n\n".join(bloques)


def _contar_eventos(tipo, horas):
    fila = _q(
        "SELECT COUNT(*) AS n FROM eventos WHERE tipo = %s AND fecha >= now() - %s * interval '1 hour'",
        (tipo, horas),
        uno=True,
    )
    return fila["n"]


def resumen(horas=24):
    h = float(horas)
    etapas = _q(
        "SELECT etapa, COUNT(*) AS n FROM conversaciones "
        "WHERE ultimo_mensaje_cliente >= now() - %s * interval '1 hour' GROUP BY etapa",
        (h,),
    )
    activas = _q(
        "SELECT COUNT(DISTINCT conv_id) AS n FROM mensajes WHERE fecha >= now() - %s * interval '1 hour'",
        (h,),
        uno=True,
    )
    sin_responder = _q("SELECT COUNT(*) AS n FROM preguntas WHERE estado <> 'respondida'", uno=True)
    return {
        "conversaciones_activas": activas["n"],
        "por_etapa": {f["etapa"]: f["n"] for f in etapas},
        "escalados_a_humano": _contar_eventos("escalado", h),
        "links_de_pago_enviados": _contar_eventos("link_enviado", h),
        "preguntas_sin_responder_del_dueno": sin_responder["n"],
    }


# ---------- Preguntas y conocimiento confirmado por el dueño ----------

def registrar_pregunta(conv_id, pregunta):
    repetida = _q(
        "SELECT 1 FROM preguntas WHERE estado <> 'respondida' AND lower(pregunta) = lower(%s) LIMIT 1",
        (pregunta,),
        uno=True,
    )
    if not repetida:
        _q("INSERT INTO preguntas (conv_id, pregunta) VALUES (%s, %s)", (conv_id, pregunta))


def preguntas_pendientes():
    return _q("SELECT id, pregunta FROM preguntas WHERE estado = 'pendiente' ORDER BY id")


def marcar_preguntas_enviadas(ids):
    if ids:
        _q("UPDATE preguntas SET estado = 'enviada' WHERE id = ANY(%s)", (ids,))


def responder_pregunta(pid, respuesta):
    fila = _q(
        """UPDATE preguntas SET estado = 'respondida', respuesta = %s, respondida = now()
           WHERE id = %s AND estado <> 'respondida' RETURNING pregunta""",
        (respuesta, pid),
        uno=True,
    )
    if fila:
        agregar_conocimiento(fila["pregunta"], respuesta)
        return True
    return False


def preguntas_por_entregar():
    return _q(
        """SELECT p.id, p.conv_id, p.pregunta, p.respuesta,
                  COALESCE(c.handoff, 0) AS handoff,
                  COALESCE(c.ultimo_mensaje_cliente > now() - interval '22 hours', false) AS ventana
           FROM preguntas p LEFT JOIN conversaciones c ON c.id = p.conv_id
           WHERE p.estado = 'respondida' AND p.entregada = false"""
    )


def marcar_entregada(pid):
    _q("UPDATE preguntas SET entregada = true WHERE id = %s", (pid,))


def agregar_conocimiento(tema, contenido):
    _q("INSERT INTO conocimiento (tema, contenido) VALUES (%s, %s)", (tema, contenido))


def conocimiento(limite=300):
    filas = _q("SELECT tema, contenido FROM conocimiento ORDER BY id DESC LIMIT %s", (limite,))
    return [f"- {f['tema'] or 'Info'}: {f['contenido']}" for f in reversed(filas)]
