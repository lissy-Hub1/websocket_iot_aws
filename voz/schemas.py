"""Práctica 5.3 · Contrato de la propuesta de IA y su validación (independiente del modelo).

La IA solo PROPONE un movimiento; esta capa decide si la propuesta es aceptable:
- JSON estricto (Pydantic): valido (bool), transcripcion (str), codigo (str|null), duracion_ms (int|null), sin campos extra.
- El código debe existir y estar activo en el catálogo REAL de la unidad (no se aceptan inventados ni DEMO).
- Movimientos: duración simulada obligatoria entre 500 y 1000 ms. Interruptores (LUCES/MUSICA) y DETENER: sin duración.
- Se rechazan, aunque el modelo diga valido=true: silencio, órdenes negadas, varias órdenes a la vez.
Nada de lo que devuelve la IA se usa como ruta, SQL ni código: solo se compara contra listas permitidas.
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

DURACION_MIN_MS = 500
DURACION_MAX_MS = 1000
EXCLUIDOS = {"DEMO_AUTO"}                 # la DEMO no se ordena por voz
INTERRUPTORES = {"LUCES", "MUSICA"}       # alternan encendido/apagado: no llevan duración
DETENER = "DETENER"

# Palabras clave por comando (para detectar varias órdenes en una sola frase). Sin acentos, en minúsculas.
SINONIMOS: dict[str, tuple[str, ...]] = {
    "AVANZAR": ("avanza", "adelante", "sigue", "camina", "muevete hacia adelante", "ve hacia adelante"),
    "RETROCEDER": ("retrocede", "atras", "reversa", "regresa"),
    "GIRAR_IZQUIERDA": ("gira a la izquierda", "vuelta a la izquierda", "dobla a la izquierda"),
    "GIRAR_DERECHA": ("gira a la derecha", "vuelta a la derecha", "dobla a la derecha"),
    "TORRETA_IZQUIERDA": ("torreta a la izquierda", "cabina a la izquierda", "torreta izquierda", "cabina izquierda"),
    "TORRETA_DERECHA": ("torreta a la derecha", "cabina a la derecha", "torreta derecha", "cabina derecha"),
    "EXCAVAR": ("excava", "baja el brazo", "baja la pala", "cava", "cierra la pala"),
    "DESCARGAR": ("descarga", "sube el brazo", "sube la pala", "levanta", "abre la pala", "vacia"),
    "LUCES": ("luz", "luces"),
    "MUSICA": ("musica", "cancion", "claxon"),
    "DETENER": ("detente", "deten", "detener", "alto", "parate", "frena", "stop", "quieto"),
}
NEGACION = re.compile(r"\b(no|nunca|jamas|ni)\b")


class FormatoInvalido(ValueError):
    """La IA devolvió algo que no cumple el contrato JSON (tipos, campos extra, no es JSON)."""


class PropuestaIA(BaseModel):
    """Lo que debe devolver el proveedor de IA (JSON estricto)."""
    model_config = ConfigDict(extra="forbid", strict=True)
    valido: bool
    transcripcion: str = Field(max_length=300)
    codigo: Optional[str] = Field(default=None, max_length=40)
    duracion_ms: Optional[int] = None


class Propuesta(BaseModel):
    """Lo que responde POST /voice/interpret (ya validado contra el catálogo real)."""
    valido: bool
    transcripcion: str
    codigo: Optional[str] = None
    id_comando: Optional[int] = None
    tipo: Optional[str] = None            # movimiento | interruptor | detener
    duracion_ms: Optional[int] = None
    motivo: str = ""
    proveedor: str
    latencia_ms: int


def sin_acentos(texto: str) -> str:
    t = unicodedata.normalize("NFD", texto or "").encode("ascii", "ignore").decode("ascii").lower()
    t = re.sub(r"[^a-z0-9]+", " ", t)                        # sin signos de puntuación
    return re.sub(r"\s+", " ", t).strip()


def comandos_permitidos(catalogo: list[dict]) -> dict[str, dict]:
    """Catálogo real → {NOMBRE: comando} solo activos y sin DEMO."""
    return {
        str(c["nombre"]).upper(): c
        for c in catalogo
        if c.get("activo", True) and str(c.get("nombre", "")).upper() not in EXCLUIDOS
    }


def tipo_de(nombre: str) -> str:
    if nombre == DETENER:
        return "detener"
    return "interruptor" if nombre in INTERRUPTORES else "movimiento"


def ordenes_mencionadas(transcripcion: str, permitidos: dict[str, dict]) -> set[str]:
    texto = f" {sin_acentos(transcripcion)} "
    return {
        nombre for nombre, palabras in SINONIMOS.items()
        if nombre in permitidos and any(f" {p} " in texto for p in palabras)
    }


def leer_json(texto: str) -> dict:
    """El proveedor a veces envuelve el JSON en ```json … ```: se limpia antes de parsear."""
    limpio = (texto or "").strip()
    if limpio.startswith("```"):
        limpio = re.sub(r"^```(?:json)?\s*|\s*```$", "", limpio, flags=re.S)
    try:
        datos = json.loads(limpio)
    except json.JSONDecodeError as e:
        raise FormatoInvalido("La IA no devolvió JSON válido.") from e
    if not isinstance(datos, dict):
        raise FormatoInvalido("La IA no devolvió un objeto JSON.")
    return datos


def validar(datos: dict, catalogo: list[dict], *, proveedor: str, latencia_ms: int,
            transcripcion_externa: Optional[str] = None) -> Propuesta:
    """Valida la propuesta contra el contrato y el catálogo real.
    Lanza FormatoInvalido si el JSON no cumple el contrato; si lo cumple, un rechazo vuelve con valido=False."""
    def rechazo(motivo: str, transcripcion: str = "") -> Propuesta:
        return Propuesta(valido=False, transcripcion=transcripcion, motivo=motivo, proveedor=proveedor, latencia_ms=latencia_ms)

    try:
        p = PropuestaIA.model_validate(datos)
    except ValidationError as e:
        raise FormatoInvalido("La IA devolvió un JSON que no cumple el contrato.") from e

    transcripcion = (transcripcion_externa if transcripcion_externa is not None else p.transcripcion).strip()[:300]
    if len(sin_acentos(transcripcion)) < 2:
        return rechazo("No se escuchó ninguna instrucción (silencio o audio incompleto).", transcripcion)
    if not p.valido or p.codigo is None:
        return rechazo("La IA no reconoció una orden única y válida del catálogo.", transcripcion)

    permitidos = comandos_permitidos(catalogo)
    codigo = p.codigo.strip().upper()
    comando = permitidos.get(codigo)
    if comando is None:
        return rechazo(f"«{p.codigo}» no está en el catálogo de la unidad.", transcripcion)

    mencionadas = ordenes_mencionadas(transcripcion, permitidos)
    if len(mencionadas) > 1:
        return rechazo("Se detectaron varias órdenes en una sola frase: di solo una.", transcripcion)
    if codigo != DETENER and NEGACION.search(sin_acentos(transcripcion)):
        return rechazo("La orden está negada; no se envía nada.", transcripcion)

    tipo = tipo_de(codigo)
    duracion = p.duracion_ms
    if tipo == "movimiento":
        if duracion is None or not (DURACION_MIN_MS <= duracion <= DURACION_MAX_MS):
            return rechazo(f"Duración fuera de rango ({DURACION_MIN_MS}–{DURACION_MAX_MS} ms).", transcripcion)
    else:
        duracion = None

    return Propuesta(
        valido=True, transcripcion=transcripcion, codigo=codigo, id_comando=comando.get("id_comando"),
        tipo=tipo, duracion_ms=duracion, motivo="Propuesta válida: confírmala para enviarla.",
        proveedor=proveedor, latencia_ms=latencia_ms,
    )
