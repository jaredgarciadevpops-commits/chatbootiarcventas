"""Canales: mensajes a clientes, respuestas a comentarios y correo con el dueño."""
import email
import imaplib
import smtplib
from email.header import decode_header, make_header
from email.message import EmailMessage

import requests

import config


def _graph(metodo, ruta, payload=None, token=None):
    headers = {"Authorization": f"Bearer {token or config.PAGE_ACCESS_TOKEN}"}
    try:
        r = requests.request(metodo, f"{config.GRAPH_URL}/{ruta}", json=payload, headers=headers, timeout=15)
    except requests.RequestException as e:
        print("Error de red:", e)
        return None
    if r.status_code >= 400:
        print("Error de Meta:", r.status_code, r.text[:300])
        return None
    return r.json() if r.content else {}


# ---------- Mensajes directos ----------

def enviar_a(conv_id, texto):
    """conv_id tiene el formato 'canal:contacto', por ejemplo 'whatsapp:5215512345678'."""
    canal, contacto = conv_id.split(":", 1)
    if canal == "messenger":
        _graph("POST", "me/messages", {"recipient": {"id": contacto}, "message": {"text": texto[:2000]}})
    elif canal == "instagram":
        _graph("POST", f"{config.IG_USER_ID}/messages", {"recipient": {"id": contacto}, "message": {"text": texto[:1000]}})
    elif canal == "whatsapp":
        _graph(
            "POST",
            f"{config.WHATSAPP_PHONE_NUMBER_ID}/messages",
            {"messaging_product": "whatsapp", "to": contacto, "type": "text", "text": {"body": texto[:4096]}},
            token=config.WHATSAPP_TOKEN,
        )


# ---------- Comentarios ----------

def responder_publico(canal, comentario_id, texto):
    """Respuesta visible en la publicación. canal: 'facebook' o 'instagram'."""
    ruta = "comments" if canal == "facebook" else "replies"
    _graph("POST", f"{comentario_id}/{ruta}", {"message": texto})


def responder_privado(canal, comentario_id, texto):
    """Mensaje privado a quien comentó. Devuelve su ID de contacto, o None si no se pudo."""
    if canal == "facebook":
        r = _graph("POST", f"{comentario_id}/private_replies", {"message": texto})
    else:
        r = _graph(
            "POST",
            f"{config.IG_USER_ID}/messages",
            {"recipient": {"comment_id": comentario_id}, "message": {"text": texto}},
        )
    return r.get("recipient_id") if r else None


# ---------- Correo con el dueño ----------

def enviar_correo(asunto, cuerpo):
    if not config.SMTP_HOST:
        print(f"[CORREO NO CONFIGURADO] {asunto}\n{cuerpo}")
        return
    msg = EmailMessage()
    msg["Subject"] = asunto
    msg["From"] = config.SMTP_USER
    msg["To"] = config.OWNER_EMAIL
    msg.set_content(cuerpo)
    try:
        with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT) as servidor:
            servidor.login(config.SMTP_USER, config.SMTP_PASSWORD)
            servidor.send_message(msg)
    except Exception as e:
        print("Error enviando correo:", e)


def alerta(asunto, conv_id, detalle=""):
    enviar_correo(f"[Vendedor] {asunto}", f"Conversación: {conv_id}\n{detalle}".strip())


def _texto_plano(msg):
    for parte in msg.walk():
        if parte.get_content_type() == "text/plain" and not parte.get_filename():
            payload = parte.get_payload(decode=True) or b""
            return payload.decode(parte.get_content_charset() or "utf-8", errors="replace")
    return ""


def leer_correos_dueno():
    """Devuelve (asunto, texto) de los correos no leídos que el dueño envió a la cuenta del bot."""
    if not config.IMAP_HOST:
        return []
    salida = []
    try:
        with imaplib.IMAP4_SSL(config.IMAP_HOST) as m:
            m.login(config.SMTP_USER, config.SMTP_PASSWORD)
            m.select("INBOX")
            _, datos = m.search(None, "UNSEEN", "FROM", f'"{config.OWNER_EMAIL}"')
            for num in datos[0].split():
                _, partes = m.fetch(num, "(RFC822)")
                msg = email.message_from_bytes(partes[0][1])
                asunto = str(make_header(decode_header(msg.get("Subject", ""))))
                salida.append((asunto, _texto_plano(msg)))
    except Exception as e:
        print("Error leyendo correo:", e)
    return salida
