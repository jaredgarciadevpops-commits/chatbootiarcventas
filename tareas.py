"""Tareas programadas: seguimientos, aprendizaje por correo y reporte diario."""
import json
import re

import agente
import canales
import db

# Líneas de respuesta del dueño: "P12: texto" (también "P12 - texto")
RE_RESPUESTA = re.compile(r"^\s*P(\d+)\s*[:.\-]\s*(.*)$", re.IGNORECASE)
# Punto donde empieza el texto citado de un correo, para no leerlo como respuesta
RE_CORTE = re.compile(
    r"^\s*(>|-{2,}|_{2,}|De: |From: |El .*escribió:|On .*wrote:|.*escribió:\s*$|.*wrote:\s*$)",
    re.IGNORECASE,
)
# El asunto contiene "info" como palabra: el dueño está enviando información nueva
RE_INFO = re.compile(r"\binfo\b", re.IGNORECASE)


def _hasta_corte(cuerpo):
    lineas = []
    for linea in cuerpo.splitlines():
        if RE_CORTE.match(linea):
            break
        lineas.append(linea)
    return "\n".join(lineas).strip()


def respuestas_por_pregunta(cuerpo):
    """Extrae las respuestas 'P12: ...' (con sus líneas de continuación) del correo."""
    respuestas, actual = {}, None
    for linea in _hasta_corte(cuerpo).splitlines():
        m = RE_RESPUESTA.match(linea)
        if m:
            actual = int(m.group(1))
            respuestas[actual] = m.group(2).strip()
        elif actual is not None and linea.strip():
            respuestas[actual] = f"{respuestas[actual]} {linea.strip()}".strip()
    return {k: v for k, v in respuestas.items() if v}


# ---------- Aprendizaje ----------

def leer_respuestas_dueno():
    """Procesa los correos del dueño: respuestas a preguntas o información nueva."""
    for asunto, cuerpo in canales.leer_correos_dueno():
        respuestas = respuestas_por_pregunta(cuerpo)
        for pid, texto in respuestas.items():
            db.responder_pregunta(pid, texto)
        if not respuestas and RE_INFO.search(asunto):
            info = _hasta_corte(cuerpo)
            if info:
                db.agregar_conocimiento(asunto, info)


def enviar_preguntas():
    """Correo con las preguntas que el bot no pudo responder."""
    pendientes = db.preguntas_pendientes()
    if not pendientes:
        return
    lista = "\n".join(f"[{p['id']}] {p['pregunta']}" for p in pendientes)
    canales.enviar_correo(
        "[Vendedor] Necesito confirmar algunos datos",
        "Hola. Mis clientes preguntaron algo que todavía no tengo confirmado.\n\n"
        "Responde este correo con una línea por respuesta. Empieza cada línea con la letra P, "
        "el número entre corchetes y tu respuesta. Por ejemplo: P12 seguido de dos puntos y tu respuesta.\n\n"
        "Solo usaré lo que tú confirmes. Para agregar información nueva, envía un correo con la palabra Info en el asunto.\n\n"
        f"Preguntas:\n{lista}",
    )
    db.marcar_preguntas_enviadas([p["id"] for p in pendientes])


def entregar_respuestas():
    """Le avisa al cliente la respuesta confirmada, si la ventana de 24 horas sigue abierta."""
    for p in db.preguntas_por_entregar():
        if p["handoff"] or not p["conv_id"]:
            db.marcar_entregada(p["id"])  # una persona lo atiende o no hay a quién avisar
            continue
        if not p["ventana"]:
            continue  # fuera de 24 h no se puede escribir; la respuesta ya queda en el conocimiento
        texto = agente.informar_respuesta(db.historial(p["conv_id"]), p["pregunta"], p["respuesta"])
        if texto:
            canales.enviar_a(p["conv_id"], texto)
            db.agregar_mensaje(p["conv_id"], "assistant", texto)
        db.marcar_entregada(p["id"])


# ---------- Seguimientos y reporte ----------

def seguimientos():
    for conv in db.para_seguimiento():
        try:
            texto = agente.generar_seguimiento(db.historial(conv["id"]))
            if texto:
                canales.enviar_a(conv["id"], texto)
                db.agregar_mensaje(conv["id"], "assistant", texto)
                db.actualizar(conv["id"], seguimientos=conv["seguimientos"] + 1)
        except Exception as e:
            print("Error en seguimiento", conv["id"], e)


def reporte_diario(horas=24):
    conversaciones = db.transcripciones(horas)
    if not conversaciones:
        return
    metricas = db.resumen(horas)
    analisis = agente.analizar_jornada(conversaciones, horas)
    canales.enviar_correo(
        "[Vendedor] Reporte diario",
        f"MÉTRICAS (últimas {horas} horas)\n{json.dumps(metricas, ensure_ascii=False, indent=2)}\n\n{analisis}",
    )
