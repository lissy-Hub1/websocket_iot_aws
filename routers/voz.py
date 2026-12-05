"""Práctica 5.3 · Servicio auxiliar de IA para control por voz (ruta NUEVA, no pertenece a las 21 APIs).

POST /voice/interpret  → recibe audio WAV (≤ 2 MB, ≤ 8 s) o texto de prueba, consulta Gemini o Groq y devuelve una
                         PROPUESTA validada contra el catálogo real. **No ejecuta movimientos**: el navegador pide
                         confirmación y después usa POST /vehiculos/{id}/movimientos como siempre.
GET  /voice/estado     → qué proveedores tienen clave configurada (sin revelarlas).
Requiere sesión con permiso para operar la unidad. Límite: 12 interpretaciones por minuto por sesión.
El audio y la transcripción NO se guardan; solo viajan al proveedor elegido para interpretarlos.
"""
import asyncio
import logging
import struct
import time
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool

from autorizacion import Identidad, comprobar_unidad, identidad
from dependencies import Contenedor, get_contenedor
from services.plataforma_service import LimiteSolicitudes
from voz.providers import PROVEEDORES, TIMEOUT_S, ErrorProveedor, disponibles
from voz.schemas import FormatoInvalido, Propuesta, comandos_permitidos, leer_json, validar

router = APIRouter(prefix="/voice", tags=["Voz con IA (5.3)"])
log = logging.getLogger("app_iot.voz")

MAX_BYTES = 2 * 1024 * 1024
MAX_SEGUNDOS = 8.5                    # 8 s de grabación + margen
MIME_PERMITIDOS = {"audio/wav", "audio/x-wav", "audio/wave"}
limite = LimiteSolicitudes(maximo=12, ventana_s=60)


def duracion_wav(datos: bytes) -> float:
    """Duración en segundos de un WAV PCM leyendo su cabecera (sin dependencias). Lanza ValueError si no es WAV."""
    if len(datos) < 44 or datos[:4] != b"RIFF" or datos[8:12] != b"WAVE":
        raise ValueError("no es WAV")
    pos, byte_rate, data_len = 12, None, None
    while pos + 8 <= len(datos):
        nombre, tam = datos[pos:pos + 4], struct.unpack("<I", datos[pos + 4:pos + 8])[0]
        if nombre == b"fmt ":
            byte_rate = struct.unpack("<I", datos[pos + 16:pos + 20])[0]
        elif nombre == b"data":
            data_len = min(tam, len(datos) - pos - 8)
            break
        pos += 8 + tam + (tam % 2)
    if not byte_rate or data_len is None:
        raise ValueError("WAV incompleto")
    return data_len / byte_rate


@router.get("/estado", summary="Proveedores de IA configurados (sin revelar claves)")
async def estado(ident: Identidad = Depends(identidad)) -> dict:
    return {"proveedores": disponibles(), "max_segundos": 8, "max_bytes": MAX_BYTES}


@router.post(
    "/interpret", response_model=Propuesta,
    summary="Interpretar una instrucción de voz (propone, NO ejecuta)",
    responses={400: {"description": "Audio o datos inválidos"}, 413: {"description": "Audio mayor a 2 MB"},
               429: {"description": "Límite de la API o cuota gratuita del proveedor agotada"},
               502: {"description": "Error del proveedor o JSON de la IA inválido"}, 504: {"description": "Tiempo agotado"}},
)
async def interpretar(
    id_vehiculo: int = Form(..., ge=1),
    proveedor: str = Form("gemini"),
    audio: Optional[UploadFile] = File(None, description="WAV PCM mono, máx. 2 MB y 8 s"),
    texto: Optional[str] = Form(None, max_length=200, description="Entrada de texto de PRUEBA (sin micrófono)"),
    ident: Identidad = Depends(identidad),
    c: Contenedor = Depends(get_contenedor),
) -> Propuesta:
    await comprobar_unidad(c, ident, id_vehiculo, "operar")
    await limite.comprobar(f"voz:{ident.clave_control}")
    adaptador = PROVEEDORES.get(proveedor)
    if adaptador is None:
        raise HTTPException(status_code=400, detail="Proveedor de IA desconocido.")
    if (audio is None) == (not texto or not texto.strip()):
        raise HTTPException(status_code=400, detail="Envía audio o texto (solo uno).")

    datos_audio, mime = None, "audio/wav"
    if audio is not None:
        mime = (audio.content_type or "").split(";")[0].strip().lower()
        if mime not in MIME_PERMITIDOS:
            raise HTTPException(status_code=400, detail="Formato de audio no permitido (se espera WAV).")
        datos_audio = await audio.read(MAX_BYTES + 1)
        if len(datos_audio) > MAX_BYTES:
            raise HTTPException(status_code=413, detail="El audio supera 2 MB.")
        try:
            segundos = duracion_wav(datos_audio)
        except ValueError:
            raise HTTPException(status_code=400, detail="El archivo no es un WAV válido.") from None
        if segundos > MAX_SEGUNDOS:
            raise HTTPException(status_code=400, detail="El audio dura más de 8 s.")
        if segundos < 0.3:
            raise HTTPException(status_code=400, detail="Audio demasiado corto.")
        mime = "audio/wav"

    vehiculo = await run_in_threadpool(c.vehiculos.detalle, id_vehiculo)
    catalogo = list(comandos_permitidos(vehiculo.get("comandos", [])).values())

    inicio = time.perf_counter()
    try:
        respuesta = await asyncio.wait_for(
            run_in_threadpool(adaptador.interpretar, catalogo, audio=datos_audio, mime=mime, texto=(texto or "").strip() or None),
            timeout=TIMEOUT_S + 5,
        )
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="La IA tardó demasiado en responder.") from None
    except ErrorProveedor as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None
    latencia = round((time.perf_counter() - inicio) * 1000)

    try:
        return validar(leer_json(respuesta.texto_json), catalogo, proveedor=adaptador.nombre, latencia_ms=latencia,
                       transcripcion_externa=respuesta.transcripcion)
    except FormatoInvalido as e:
        log.warning("Respuesta de %s fuera de contrato: %s", adaptador.nombre, (respuesta.texto_json or "")[:300])
        raise HTTPException(status_code=502, detail=str(e)) from None
