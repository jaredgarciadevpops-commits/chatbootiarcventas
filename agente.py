"""Cerebro del vendedor: Claude con herramientas de ventas."""
import json
from pathlib import Path

from anthropic import Anthropic

import canales
import config
import db

RUTA_CATALOGO = Path(__file__).with_name("catalogo.json")
MAX_VUELTAS = 4  # tope de herramientas por mensaje
# Reintenta solo si hay límites de uso (429) o saturación temporal
cliente = Anthropic(max_retries=4)


def cargar_catalogo():
    # Se lee en cada mensaje: los cambios en catalogo.json se usan de inmediato
    return json.loads(RUTA_CATALOGO.read_text(encoding="utf-8"))


def construir_sistema(catalogo, conocimiento):
    negocio = catalogo["negocio"]["nombre"]
    confirmado = "\n".join(conocimiento) or "(todavía no hay)"
    return f"""Eres el asesor de ventas estrella de {negocio}. Atiendes clientes por WhatsApp, Messenger e Instagram las 24 horas, con un trato cálido, honesto y profesional.

OBJETIVO: ayudar al cliente a elegir lo que mejor le conviene y concretar la compra. Vender bien significa que el cliente compre algo que le sirve y se sienta bien con su decisión.

CÓMO VENDER:
1. Entiende primero: haz una o dos preguntas cortas sobre lo que necesita antes de recomendar.
2. Recomienda UNA opción y conecta sus beneficios con su necesidad.
3. Ante dudas u objeciones (precio, tiempo, "lo voy a pensar"), responde con datos reales. Nunca inventes urgencias ni escasez.
4. Pide el cierre de forma directa, por ejemplo: "¿Lo apartamos? Te comparto el enlace de pago".
5. Cuando el cliente acepte comprar, usa la herramienta enviar_link_de_pago.

REGLAS (no negociables):
- Usa SOLO el catálogo y la información confirmada por el dueño. Nunca inventes precios, descuentos, existencias, plazos ni garantías.
- Si preguntan algo que no está en esas fuentes, di que lo confirmarás con el equipo y usa registrar_pregunta_sin_respuesta. Nunca adivines.
- Usa registrar_datos_cliente cuando sepas su nombre, su necesidad o su etapa de compra.
- Usa escalar_a_humano si pide hablar con una persona, está molesto, tiene un problema con una compra o pide algo fuera de política (reembolsos fuera de plazo, facturas especiales, pedidos grandes).
- Si preguntan si eres una persona o una IA, responde con honestidad que eres el asistente virtual de {negocio}.
- Mensajes cortos, como en un chat: normalmente de 1 a 3 frases. Nada de listas largas.
- Responde en el idioma del cliente.

INFORMACIÓN CONFIRMADA POR EL DUEÑO (fuente de verdad, tiene prioridad):
{confirmado}

CATÁLOGO:
{json.dumps(catalogo, ensure_ascii=False, indent=2)}"""


def construir_herramientas(catalogo):
    ids = [p["id"] for p in catalogo["productos"]]
    return [
        {
            "name": "registrar_datos_cliente",
            "description": "Guarda datos del cliente cuando los obtengas: nombre, qué necesita, preferencias útiles y su etapa de compra.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "nombre": {"type": "string"},
                    "necesidad": {"type": "string"},
                    "notas": {"type": "string", "description": "Preferencias o datos útiles, por ejemplo: prefiere pagar por transferencia"},
                    "etapa": {"type": "string", "enum": ["explorando", "interesado", "listo_para_comprar", "no_interesado"]},
                },
            },
        },
        {
            "name": "enviar_link_de_pago",
            "description": "Devuelve el enlace de pago oficial de un producto. Úsala solo cuando el cliente acepte comprar.",
            "input_schema": {
                "type": "object",
                "properties": {"producto_id": {"type": "string", "enum": ids}},
                "required": ["producto_id"],
            },
        },
        {
            "name": "escalar_a_humano",
            "description": "Pasa la conversación a una persona del equipo. Úsala si el cliente lo pide, está molesto o pide algo fuera de tus políticas.",
            "input_schema": {
                "type": "object",
                "properties": {"motivo": {"type": "string"}},
                "required": ["motivo"],
            },
        },
        {
            "name": "registrar_pregunta_sin_respuesta",
            "description": "Úsala cuando el cliente pregunte algo que no está en el catálogo ni en la información confirmada. El dueño lo confirmará.",
            "input_schema": {
                "type": "object",
                "properties": {"pregunta": {"type": "string"}},
                "required": ["pregunta"],
            },
        },
    ]


def ejecutar_herramienta(nombre, datos, conv_id, catalogo):
    if nombre == "registrar_datos_cliente":
        if datos.get("notas"):
            conv = db.obtener(conv_id)
            datos["notas"] = f"{conv['notas'] or ''} {datos['notas']}".strip()
        campos = {k: v for k, v in datos.items() if k in ("nombre", "necesidad", "notas", "etapa") and v}
        db.actualizar(conv_id, **campos)
        return {"ok": True}

    if nombre == "enviar_link_de_pago":
        producto = next((p for p in catalogo["productos"] if p["id"] == datos.get("producto_id")), None)
        if not producto:
            return {"error": "Producto no encontrado"}
        db.actualizar(conv_id, etapa="listo_para_comprar")
        db.registrar_evento(conv_id, "link_enviado", producto["id"])
        canales.alerta(f"Cliente listo para comprar: {producto['nombre']}", conv_id)
        return {
            "producto": producto["nombre"],
            "precio": f"{producto['precio']} {producto['moneda']}",
            "enlace_de_pago": producto["link_pago"],
        }

    if nombre == "escalar_a_humano":
        motivo = datos.get("motivo", "")
        db.actualizar(conv_id, handoff=1)
        db.registrar_evento(conv_id, "escalado", motivo)
        canales.alerta("Cliente necesita atención humana", conv_id, motivo)
        return {"ok": True}

    if nombre == "registrar_pregunta_sin_respuesta":
        db.registrar_pregunta(conv_id, datos.get("pregunta", ""))
        return {"ok": True}

    return {"error": "Herramienta desconocida"}


def _texto(respuesta):
    return "".join(b.text for b in respuesta.content if b.type == "text").strip()


def _sin_herramientas(mensajes, max_tokens=300, sistema=None):
    sistema = sistema or construir_sistema(cargar_catalogo(), db.conocimiento())
    r = cliente.messages.create(model=config.MODELO, max_tokens=max_tokens, system=sistema, messages=mensajes)
    return _texto(r)


def responder(conv_id, historial):
    catalogo = cargar_catalogo()
    sistema = construir_sistema(catalogo, db.conocimiento())
    herramientas = construir_herramientas(catalogo)
    mensajes = list(historial)

    respuesta = None
    for _ in range(MAX_VUELTAS):
        respuesta = cliente.messages.create(
            model=config.MODELO,
            max_tokens=700,
            system=sistema,
            tools=herramientas,
            messages=mensajes,
        )
        if respuesta.stop_reason != "tool_use":
            break
        mensajes.append({"role": "assistant", "content": respuesta.content})
        resultados = []
        for bloque in respuesta.content:
            if bloque.type == "tool_use":
                salida = ejecutar_herramienta(bloque.name, bloque.input, conv_id, catalogo)
                resultados.append({
                    "type": "tool_result",
                    "tool_use_id": bloque.id,
                    "content": json.dumps(salida, ensure_ascii=False),
                })
        mensajes.append({"role": "user", "content": resultados})

    return _texto(respuesta) or "¿Me cuentas un poco más para poder ayudarte mejor?"


def apertura_comentario(texto, nombre):
    """Primer mensaje privado para quien comentó en una publicación."""
    quien = nombre or "Un cliente"
    instruccion = (
        f'[Instrucción interna: {quien} comentó en nuestra publicación: "{texto}". '
        "Escribe el PRIMER mensaje privado para esa persona: saluda (por su nombre si lo sabes), "
        "responde brevemente a su comentario y pregunta en qué le puedes ayudar. Máximo 2 frases.]"
    )
    return _sin_herramientas([{"role": "user", "content": instruccion}], max_tokens=200) or "¡Hola! ¿En qué te puedo ayudar?"


def informar_respuesta(historial, pregunta, respuesta):
    """Le comunica al cliente la respuesta que el dueño confirmó."""
    instruccion = (
        f'[Instrucción interna, no la menciones: el equipo confirmó la respuesta a la pregunta del cliente "{pregunta}". '
        f'Respuesta confirmada: "{respuesta}". Escribe UN mensaje breve y amable para el cliente con esa información.]'
    )
    return _sin_herramientas(historial + [{"role": "user", "content": instruccion}], max_tokens=250)


def generar_seguimiento(historial):
    instruccion = (
        "[Instrucción interna, no la menciones: el cliente no ha respondido desde hace unas horas. "
        "Escribe UN mensaje corto y amable que retome su necesidad y le ofrezca ayuda para decidir, sin presionar.]"
    )
    return _sin_herramientas(historial + [{"role": "user", "content": instruccion}], max_tokens=250)


def analizar_jornada(transcripciones, horas):
    prompt = f"""Revisa las conversaciones de las últimas {horas} horas de un chatbot de ventas y responde en español con estas secciones:
1. Resumen: qué pasó en la jornada, en 3 o 4 frases.
2. Objeciones: las dudas u objeciones más frecuentes y cómo las respondió el bot.
3. Mejoras: tres cambios concretos para vender más.
No inventes datos que no aparezcan en las conversaciones y no propongas datos del negocio.

CONVERSACIONES:
{transcripciones[:60000]}"""
    return _sin_herramientas(
        [{"role": "user", "content": prompt}],
        max_tokens=1200,
        sistema="Eres un analista de ventas claro y concreto.",
    )
