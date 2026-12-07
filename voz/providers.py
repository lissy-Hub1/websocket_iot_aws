"""Práctica 5.3 · Adaptadores de proveedores de IA (intercambiables, mismo contrato).

- Gemini (google-genai): escucha el audio directamente y devuelve el JSON en una sola llamada.
- Groq (groq): Whisper transcribe el audio y después un modelo de chat interpreta el texto en modo JSON.
Las claves y los modelos se leen del .env del servidor; NUNCA llegan al navegador.
Planes gratuitos: cuotas limitadas, sin garantía de permanencia. Ante 429 se informa «cuota agotada»; no se paga.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Optional

TIMEOUT_S = 20
log = logging.getLogger("app_iot.voz")


class ErrorProveedor(Exception):
    """Falla del proveedor de IA. `status` sigue la convención HTTP (429 cuota, 504 tiempo, 502 otro)."""

    def __init__(self, mensaje: str, status: int = 502):
        super().__init__(mensaje)
        self.status = status


@dataclass
class Respuesta:
    texto_json: str                          # lo que devolvió el modelo (se valida en schemas.validar)
    transcripcion: Optional[str] = None      # Groq: lo que transcribió Whisper (prevalece sobre el JSON)


def instruccion(catalogo: list[dict]) -> str:
    """Instrucción común: una o varias órdenes del catálogo autorizado, en orden, JSON estricto."""
    lineas = "\n".join(
        f"- {c['nombre']}: {c.get('descripcion') or ''}".rstrip(": ")
        for c in catalogo
    )
    return f"""Eres el intérprete de voz de una excavadora IoT de juguete. Recibes una instrucción en español
(audio o texto) que puede traer UNA orden o VARIAS consecutivas, y devuelves SOLO un objeto JSON, sin texto adicional:
{{"valido": true|false, "transcripcion": "<lo que dijo la persona>", "pasos": [{{"codigo": "<CÓDIGO>", "duracion_ms": <entero>|null}}, ...]}}

Códigos permitidos (catálogo real de la unidad):
{lineas}

Reglas:
1. "pasos" lleva las órdenes EN EL ORDEN en que se dijeron («avanza y luego gira a la derecha» = AVANZAR, GIRAR_DERECHA).
   Máximo 5 pasos. «dos veces», «tres veces» repiten el paso. Cada "codigo" solo puede ser uno de los códigos
   permitidos, escrito exactamente igual. Nunca inventes códigos ni agregues pasos que no se pidieron.
2. Movimientos (todo lo que no sea LUCES, MUSICA ni DETENER): "duracion_ms" entre 500 y 1000 (700 si no se indica;
   «un segundo» = 1000, «medio segundo» = 500). LUCES, MUSICA y DETENER: "duracion_ms": null.
3. Sinónimos: «levanta/sube el brazo o la pala» = DESCARGAR; «baja el brazo/la pala, cava» = EXCAVAR;
   «cabina o torreta» = TORRETA_*; «gira/da vuelta» = GIRAR_*; «para, alto, detente, frena» = DETENER.
4. "valido": false y "pasos": [] si: hay silencio o ruido, alguna orden está negada («no avances»), es ambigua,
   pide más de 5 órdenes, o no tiene relación con el vehículo (conversación, preguntas, código, SQL).
5. "transcripcion": la frase tal como se escuchó, máximo 200 caracteres.
"""

def disponibles() -> dict[str, bool]:
    """Qué proveedores tienen clave configurada (sin revelar las claves)."""
    return {"gemini": bool(os.getenv("GEMINI_API_KEY")), "groq": bool(os.getenv("GROQ_API_KEY"))}


def _status_de(e: Exception) -> int:
    for atributo in ("status_code", "code", "status"):
        v = getattr(e, atributo, None)
        if isinstance(v, int):
            return v
    return 0


def _traducir(e: Exception, nombre: str) -> ErrorProveedor:
    status = _status_de(e)
    tipo = type(e).__name__.lower()
    # El detalle real queda en api.log (nunca incluye la clave: los SDK no la ponen en sus mensajes).
    log.warning("Falla de %s: %s (status=%s): %s", nombre, type(e).__name__, status, str(e)[:500])
    if isinstance(e, ImportError):
        libreria = "google-genai" if nombre == "Gemini" else "groq"
        return ErrorProveedor(f"Falta instalar {libreria} en el servidor (pip install -r requirements.txt).", 503)
    if status == 429 or "ratelimit" in tipo or "resource_exhausted" in str(e).lower():
        return ErrorProveedor(f"Cuota gratuita de {nombre} agotada. Espera o cambia de proveedor (no se activan pagos).", 429)
    if "timeout" in tipo:
        return ErrorProveedor(f"{nombre} tardó demasiado en responder.", 504)
    if status == 400 and "api key" in str(e).lower():
        return ErrorProveedor(f"La clave de {nombre} no es válida. Revisa el .env (sin espacios ni comillas).", 502)
    if status == 400:
        return ErrorProveedor(f"{nombre} rechazó la solicitud (400). Revisa el modelo configurado y api.log.", 502)
    if status in (401, 403):
        return ErrorProveedor(f"La clave de {nombre} no es válida o no tiene acceso a ese modelo.", 502)
    if status == 404:
        return ErrorProveedor(f"El modelo configurado para {nombre} no existe. Revisa el .env.", 502)
    return ErrorProveedor(f"Error del proveedor {nombre} ({type(e).__name__}). Detalle en api.log.", 502)


class ProveedorGemini:
    nombre = "gemini"

    def interpretar(self, catalogo: list[dict], *, audio: Optional[bytes], mime: str, texto: Optional[str]) -> Respuesta:
        clave = os.getenv("GEMINI_API_KEY")
        if not clave:
            raise ErrorProveedor("Gemini no está configurado en el servidor.", 503)
        try:
            from google import genai
            from google.genai import types

            cliente = genai.Client(api_key=clave, http_options=types.HttpOptions(timeout=TIMEOUT_S * 1000))
            partes: list = [instruccion(catalogo)]
            partes.append(types.Part.from_bytes(data=audio, mime_type=mime) if audio else f"Instrucción escrita: {texto}")
            r = cliente.models.generate_content(
                model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
                contents=partes,
                config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0),
            )
            return Respuesta(texto_json=r.text or "")
        except ErrorProveedor:
            raise
        except Exception as e:  # noqa: BLE001 — cualquier falla del SDK se traduce a un mensaje seguro
            raise _traducir(e, "Gemini") from e


class ProveedorGroq:
    nombre = "groq"

    def interpretar(self, catalogo: list[dict], *, audio: Optional[bytes], mime: str, texto: Optional[str]) -> Respuesta:
        clave = os.getenv("GROQ_API_KEY")
        if not clave:
            raise ErrorProveedor("Groq no está configurado en el servidor.", 503)
        try:
            from groq import Groq

            cliente = Groq(api_key=clave, timeout=TIMEOUT_S, max_retries=0)
            transcripcion = texto
            if audio:
                t = cliente.audio.transcriptions.create(
                    file=("voz.wav", audio),
                    model=os.getenv("GROQ_STT_MODEL", "whisper-large-v3-turbo"),
                    language="es", response_format="json", temperature=0,
                )
                transcripcion = (t.text or "").strip()
            if not transcripcion:
                return Respuesta(texto_json='{"valido": false, "transcripcion": "", "pasos": []}', transcripcion="")
            r = cliente.chat.completions.create(
                model=os.getenv("GROQ_CHAT_MODEL", "openai/gpt-oss-20b"),
                messages=[{"role": "system", "content": instruccion(catalogo)}, {"role": "user", "content": transcripcion}],
                response_format={"type": "json_object"}, temperature=0,
            )
            return Respuesta(texto_json=r.choices[0].message.content or "", transcripcion=transcripcion)
        except ErrorProveedor:
            raise
        except Exception as e:  # noqa: BLE001
            raise _traducir(e, "Groq") from e


PROVEEDORES = {"gemini": ProveedorGemini(), "groq": ProveedorGroq()}
