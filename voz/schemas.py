"""Práctica 5.3 · Contrato de la propuesta de IA y su validación (independiente del modelo).

La IA solo PROPONE; esta capa decide si la propuesta es aceptable:
- JSON estricto (Pydantic): valido (bool), transcripcion (str), pasos (lista de {codigo, duracion_ms}), sin campos extra.
- Secuencias: una frase puede traer varias órdenes consecutivas («avanza y luego gira a la derecha»), máx. MAX_PASOS,
  que se ejecutan en orden tras UNA sola confirmación.
- Cada código debe existir y estar activo en el catálogo REAL de la unidad (no se aceptan inventados ni DEMO).
- Movimientos: duración simulada obligatoria entre 500 y 1000 ms. Interruptores (LUCES/MUSICA) y DETENER: sin duración.
- Se rechazan, aunque el modelo diga valido=true: silencio, órdenes negadas, más de MAX_PASOS órdenes.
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
MAX_PASOS = 5                             # órdenes consecutivas por frase
EXCLUIDOS = {"DEMO_AUTO"}                 # la DEMO no se ordena por voz
INTERRUPTORES = {"LUCES", "MUSICA"}       # alternan encendido/apagado: no llevan duración
DETENER = "DETENER"

NEGACION = re.compile(r"\b(no|nunca|jamas|ni)\b")


class FormatoInvalido(ValueError):
    """La IA devolvió algo que no cumple el contrato JSON (tipos, campos extra, no es JSON)."""


class PasoIA(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    codigo: str = Field(max_length=40)
    duracion_ms: Optional[int] = None


class PropuestaIA(BaseModel):
    """Lo que debe devolver el proveedor de IA (JSON estricto)."""
    model_config = ConfigDict(extra="forbid", strict=True)
    valido: bool
    transcripcion: str = Field(max_length=300)
    pasos: list[PasoIA] = Field(default_factory=list, max_length=20)


class Paso(BaseModel):
    codigo: str
    id_comando: Optional[int] = None
    tipo: str                             # movimiento | interruptor | detener
    duracion_ms: Optional[int] = None


class Propuesta(BaseModel):
    """Lo que responde POST /voice/interpret (ya validado contra el catálogo real).
    `pasos` es la secuencia completa, en orden; codigo/id_comando/tipo/duracion_ms repiten el PRIMER paso."""
    valido: bool
    transcripcion: str
    codigo: Optional[str] = None
    id_comando: Optional[int] = None
    tipo: Optional[str] = None            # movimiento | interruptor | detener
    duracion_ms: Optional[int] = None
    pasos: list[Paso] = Field(default_factory=list)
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
    if not p.valido or not p.pasos:
        return rechazo("La IA no reconoció ninguna orden válida del catálogo.", transcripcion)
    if len(p.pasos) > MAX_PASOS:
        return rechazo(f"Demasiadas órdenes en una frase (máximo {MAX_PASOS}).", transcripcion)

    permitidos = comandos_permitidos(catalogo)
    pasos: list[Paso] = []
    for n, paso in enumerate(p.pasos, start=1):
        codigo = paso.codigo.strip().upper()
        comando = permitidos.get(codigo)
        if comando is None:
            return rechazo(f"«{paso.codigo}» no está en el catálogo de la unidad.", transcripcion)
        tipo = tipo_de(codigo)
        duracion = paso.duracion_ms
        if tipo == "movimiento":
            if duracion is None or not (DURACION_MIN_MS <= duracion <= DURACION_MAX_MS):
                return rechazo(f"Paso {n}: duración fuera de rango ({DURACION_MIN_MS}–{DURACION_MAX_MS} ms).", transcripcion)
        else:
            duracion = None
        pasos.append(Paso(codigo=codigo, id_comando=comando.get("id_comando"), tipo=tipo, duracion_ms=duracion))

    if any(x.codigo != DETENER for x in pasos) and NEGACION.search(sin_acentos(transcripcion)):
        return rechazo("La frase trae una orden negada; no se envía nada.", transcripcion)

    primero = pasos[0]
    motivo = ("Propuesta válida: confírmala para enviarla." if len(pasos) == 1
              else f"Secuencia de {len(pasos)} órdenes: confírmala para ejecutarlas en orden.")
    return Propuesta(
        valido=True, transcripcion=transcripcion, codigo=primero.codigo, id_comando=primero.id_comando,
        tipo=primero.tipo, duracion_ms=primero.duracion_ms, pasos=pasos, motivo=motivo,
        proveedor=proveedor, latencia_ms=latencia_ms,
    )
