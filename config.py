"""Configuración central. Lee las variables de entorno (en Render o en tu archivo .env)."""
import os

from dotenv import load_dotenv

load_dotenv()


def _v(nombre, defecto=""):
    return os.getenv(nombre, defecto)


# Meta: Messenger, Instagram y WhatsApp
VERIFY_TOKEN = _v("VERIFY_TOKEN")
APP_SECRET = _v("APP_SECRET")
ADMIN_TOKEN = _v("ADMIN_TOKEN")
PAGE_ACCESS_TOKEN = _v("PAGE_ACCESS_TOKEN")
WHATSAPP_TOKEN = _v("WHATSAPP_TOKEN")
WHATSAPP_PHONE_NUMBER_ID = _v("WHATSAPP_PHONE_NUMBER_ID")
IG_USER_ID = _v("IG_USER_ID")
GRAPH_URL = f"https://graph.facebook.com/{_v('GRAPH_VERSION', 'v21.0')}"

# Claude
MODELO = _v("CLAUDE_MODEL", "claude-sonnet-5-5")

# Base de datos y capacidad
DATABASE_URL = _v("DATABASE_URL")
WORKERS = int(_v("WORKERS", "20"))  # hilos que procesan mensajes en paralelo
MAX_CONEXIONES = int(_v("MAX_CONEXIONES", "45"))  # usa al menos 2 x WORKERS + 5

# Correo: cuenta del BOT (envía avisos y lee tus respuestas)
SMTP_HOST = _v("SMTP_HOST")
SMTP_PORT = int(_v("SMTP_PORT", "465"))
IMAP_HOST = _v("IMAP_HOST", "imap.gmail.com")
SMTP_USER = _v("SMTP_USER")
SMTP_PASSWORD = _v("SMTP_PASSWORD")
OWNER_EMAIL = _v("OWNER_EMAIL")

# Horario y servidor
ZONA_HORARIA = _v("ZONA_HORARIA", "UTC")
HORA_REPORTE = int(_v("HORA_REPORTE", "20"))
PORT = int(_v("PORT", "5000"))
