"""Servidor web: verifica los webhooks de Meta, guarda cada evento en la cola y responde al instante.
El trabajo pesado lo hace worker.py, así el servidor aguanta picos grandes."""
import hashlib
import hmac

from flask import Flask, abort, request

import config
import db

app = Flask(__name__)

try:
    db.iniciar()
except Exception as e:
    print("No se pudo preparar la base de datos:", e)


def extraer_eventos(data):
    """Convierte el webhook de Meta en una lista de (tipo, datos) para la cola."""
    items = []
    objeto = data.get("object")
    for entrada in data.get("entry", []):
        if objeto == "page":
            for ev in entrada.get("messaging", []):
                items.append(("messenger", ev))
            for cambio in entrada.get("changes", []):
                if cambio.get("field") == "feed":
                    items.append(("comentario_fb", {"page_id": entrada.get("id"), **cambio.get("value", {})}))
        elif objeto == "instagram":
            for ev in entrada.get("messaging", []):
                items.append(("instagram", ev))
            for cambio in entrada.get("changes", []):
                if cambio.get("field") == "comments":
                    items.append(("comentario_ig", cambio.get("value", {})))
        elif objeto == "whatsapp_business_account":
            for cambio in entrada.get("changes", []):
                valor = cambio.get("value", {})
                nombres = {c.get("wa_id"): c.get("profile", {}).get("name") for c in valor.get("contacts", [])}
                for msg in valor.get("messages", []):
                    items.append(("whatsapp", {"mensaje": msg, "nombre": nombres.get(msg.get("from"))}))
    return items


@app.get("/")
def inicio():
    return "Vendedor activo ✅"


@app.get("/webhook")
def verificar():
    if request.args.get("hub.mode") == "subscribe" and request.args.get("hub.verify_token") == config.VERIFY_TOKEN:
        return request.args.get("hub.challenge", ""), 200
    abort(403)


@app.post("/webhook")
def webhook():
    if config.APP_SECRET:
        firma = request.headers.get("X-Hub-Signature-256", "")
        esperada = "sha256=" + hmac.new(config.APP_SECRET.encode(), request.get_data(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(firma, esperada):
            abort(403)
    data = request.get_json(silent=True) or {}
    db.encolar_varios(extraer_eventos(data))
    return "EVENT_RECEIVED", 200


@app.post("/admin/liberar")
def liberar():
    # Devuelve el control al bot tras una atención humana.
    # Uso: POST con el header X-Admin-Token y el JSON {"conv_id": "whatsapp:521..."}
    if not config.ADMIN_TOKEN or request.headers.get("X-Admin-Token") != config.ADMIN_TOKEN:
        abort(403)
    conv_id = (request.get_json(silent=True) or {}).get("conv_id")
    if not conv_id:
        abort(400)
    db.actualizar(conv_id, handoff=0)
    return {"ok": True}
