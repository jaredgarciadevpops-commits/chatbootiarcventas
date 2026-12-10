"""Worker: procesa mensajes y comentarios en paralelo y corre las tareas programadas."""
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import agente
import canales
import config
import db
import tareas

PALABRAS_BAJA = {"baja", "stop", "no me escribas", "no quiero mensajes"}
PALABRAS_INTERES = (
    "precio", "cuánto", "cuanto", "costo", "info", "quiero", "comprar",
    "horario", "dónde", "donde", "envío", "envio", "disponible", "?", "¿",
)
MEDIA = ("image", "audio", "video", "document", "sticker")
NO_TEXTO = "Por ahora solo puedo leer mensajes de texto 🙂"
FALLBACK = "Disculpa, tuve un problema técnico. Intenta de nuevo en unos minutos."


def _interesado(texto):
    t = texto.lower()
    return any(p in t for p in PALABRAS_INTERES)


# ---------- Conversación ----------

def atender(conv_id, nombre, texto):
    canal = conv_id.split(":", 1)[0]
    with db.bloqueo_conversacion(conv_id):  # un mensaje a la vez por cliente, en orden
        db.asegurar_conversacion(conv_id, canal, nombre)
        db.agregar_mensaje(conv_id, "user", texto)
        db.marcar_cliente_escribio(conv_id)

        if texto.strip().lower() in PALABRAS_BAJA:
            db.actualizar(conv_id, optout=1)
            respuesta = "Listo, no te enviaremos mensajes de seguimiento. Si necesitas algo, aquí estaremos."
        elif db.obtener(conv_id)["handoff"]:
            return  # una persona del equipo está atendiendo esta conversación
        else:
            try:
                respuesta = agente.responder(conv_id, db.historial(conv_id))
            except Exception as e:
                print("Error del agente:", e)
                respuesta = FALLBACK

        db.agregar_mensaje(conv_id, "assistant", respuesta)
        canales.enviar_a(conv_id, respuesta)


def procesar_messenger(ev, canal):
    remitente = ev.get("sender", {}).get("id")
    if not remitente:
        return
    if "postback" in ev:
        texto = ev["postback"].get("title", "")
        clave = f"pb:{remitente}:{ev.get('timestamp')}"
    elif "message" in ev and not ev["message"].get("is_echo"):
        texto = ev["message"].get("text")
        clave = f"msg:{ev['message'].get('mid')}"
    else:
        return  # recibos de lectura o entrega, ecos, etc.
    if not db.marcar_procesado(clave):
        return
    conv_id = f"{canal}:{remitente}"
    if not texto:
        canales.enviar_a(conv_id, NO_TEXTO)
        return
    atender(conv_id, None, texto)


def procesar_whatsapp(datos):
    msg = datos["mensaje"]
    if not db.marcar_procesado(f"wa:{msg.get('id')}"):
        return
    conv_id = f"whatsapp:{msg.get('from')}"
    tipo = msg.get("type")
    if tipo == "text":
        atender(conv_id, datos.get("nombre"), msg["text"]["body"])
    elif tipo in MEDIA:
        canales.enviar_a(conv_id, NO_TEXTO)


# ---------- Comentarios ----------

def procesar_comentario(datos, canal):
    if canal == "facebook":
        if datos.get("item") != "comment" or datos.get("verb") != "add":
            return
        if datos.get("parent_id") and datos.get("parent_id") != datos.get("post_id"):
            return  # respuesta a otro comentario, no a la publicación
        autor = datos.get("from", {})
        cid, texto = datos.get("comment_id"), datos.get("message", "")
        propio = autor.get("id") == datos.get("page_id")
        nombre = autor.get("name", "")
    else:
        autor = datos.get("from", {})
        cid, texto = datos.get("id"), datos.get("text", "")
        propio = autor.get("id") == config.IG_USER_ID
        nombre = autor.get("username", "")

    if not cid or not texto or propio:
        return  # "propio" evita que el bot responda a sus propias respuestas
    if not db.marcar_procesado(f"comentario:{cid}"):
        return

    partes = nombre.split()
    gracias = f"¡Gracias, {partes[0]}!" if partes else "¡Gracias!"
    if not _interesado(texto):
        canales.responder_publico(canal, cid, f"{gracias} 🙌")
        return

    apertura = agente.apertura_comentario(texto, nombre)
    psid = canales.responder_privado(canal, cid, apertura)
    if psid:
        canal_conv = "messenger" if canal == "facebook" else "instagram"
        conv_id = f"{canal_conv}:{psid}"
        db.asegurar_conversacion(conv_id, canal_conv, nombre or None)
        db.agregar_mensaje(conv_id, "user", f"[Comentó en nuestra publicación: {texto}]")
        db.agregar_mensaje(conv_id, "assistant", apertura)
        canales.responder_publico(canal, cid, f"{gracias} Te escribí por mensaje privado 📩")
    else:
        canales.responder_publico(canal, cid, f"{gracias} Te respondemos enseguida 🙌")


def procesar(item):
    tipo, datos = item["tipo"], item["datos"]
    if tipo == "messenger":
        procesar_messenger(datos, "messenger")
    elif tipo == "instagram":
        procesar_messenger(datos, "instagram")
    elif tipo == "whatsapp":
        procesar_whatsapp(datos)
    elif tipo == "comentario_fb":
        procesar_comentario(datos, "facebook")
    elif tipo == "comentario_ig":
        procesar_comentario(datos, "instagram")


# ---------- Hilos y programador ----------

def hilo_cola():
    while True:
        try:
            item = db.tomar_de_cola()
            if not item:
                time.sleep(1)
                continue
            try:
                procesar(item)
                db.cerrar_item(item["id"], "hecho")
            except Exception as e:
                print("Error procesando", item["id"], e)
                db.cerrar_item(item["id"], "pendiente" if item["intentos"] < 3 else "error")
        except Exception as e:
            print("Error de base de datos en el worker:", e)
            time.sleep(3)


def _seguro(funcion, nombre):
    try:
        funcion()
    except Exception as e:
        print(f"Error en la tarea {nombre}:", e)


def programar():
    zona = ZoneInfo(config.ZONA_HORARIA)
    intervalos = [
        ("seguimientos", tareas.seguimientos, 3600),
        ("correo_dueno", tareas.leer_respuestas_dueno, 300),
        ("entregas", tareas.entregar_respuestas, 300),
        ("preguntas", tareas.enviar_preguntas, 7200),
        ("limpieza", db.limpiar, 86400),
    ]
    ultima = {nombre: 0.0 for nombre, _, _ in intervalos}
    dia_reporte = None
    while True:
        ahora_ts = time.time()
        for nombre, funcion, cada in intervalos:
            if ahora_ts - ultima[nombre] >= cada:
                ultima[nombre] = ahora_ts
                _seguro(funcion, nombre)
        ahora = datetime.now(zona)
        if ahora.hour >= config.HORA_REPORTE and dia_reporte != ahora.date():
            dia_reporte = ahora.date()
            _seguro(tareas.reporte_diario, "reporte")
        time.sleep(30)


if __name__ == "__main__":
    try:
        db.iniciar()
    except Exception as e:
        print("No se pudo preparar la base de datos:", e)
    for _ in range(config.WORKERS):
        threading.Thread(target=hilo_cola, daemon=True).start()
    print(f"Worker listo con {config.WORKERS} hilos en paralelo")
    programar()
