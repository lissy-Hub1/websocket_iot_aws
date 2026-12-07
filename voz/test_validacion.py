"""Pruebas de la validación de propuestas de IA con JSON SINTÉTICO (sin llamar a ningún proveedor).
Ejecutar desde la raíz del repo:  python -m unittest voz.test_validacion -v
Ninguna propuesta inválida debe producir un comando."""
import struct
import unittest

from voz.schemas import FormatoInvalido, leer_json, validar

CATALOGO = [
    {"id_comando": i + 1, "nombre": n, "codigo": c, "descripcion": "", "activo": True}
    for i, (n, c) in enumerate([
        ("AVANZAR", 1), ("RETROCEDER", 2), ("GIRAR_IZQUIERDA", 3), ("GIRAR_DERECHA", 4), ("TORRETA_IZQUIERDA", 5),
        ("TORRETA_DERECHA", 6), ("EXCAVAR", 7), ("LUCES", 8), ("MUSICA", 9), ("DEMO_AUTO", 10), ("DESCARGAR", 11), ("DETENER", 0),
    ])
]


def v(datos, **extra):
    return validar(datos, CATALOGO, proveedor="prueba", latencia_ms=1, **extra)


def j(valido=True, transcripcion="avanza", codigo="AVANZAR", duracion_ms=700, pasos=None):
    if pasos is None:
        pasos = [] if codigo is None else [{"codigo": codigo, "duracion_ms": duracion_ms}]
    return {"valido": valido, "transcripcion": transcripcion, "pasos": pasos}


class Validacion(unittest.TestCase):
    def test_propuesta_valida(self):
        p = v(j(transcripcion="levanta el brazo", codigo="DESCARGAR", duracion_ms=800))
        self.assertTrue(p.valido)
        self.assertEqual((p.codigo, p.id_comando, p.tipo, p.duracion_ms), ("DESCARGAR", 11, "movimiento", 800))

    def test_codigo_desconocido_o_demo(self):
        self.assertFalse(v(j(codigo="SUBIR_PALA")).valido)          # inventado
        self.assertFalse(v(j(codigo="DEMO_AUTO", duracion_ms=None)).valido)  # excluido

    def test_duracion_negativa_excesiva_o_faltante(self):
        for d in (-100, 0, 499, 1001, 5000, None):
            self.assertFalse(v(j(duracion_ms=d)).valido, d)

    def test_tipos_erroneos_y_campos_extra_son_formato_invalido(self):
        for datos in (j(valido="true"), j(duracion_ms="700"), j(codigo=7), {**j(), "ruta": "/admin"}, {"valido": True},
                      j(pasos=[{"codigo": "AVANZAR", "duracion_ms": 700, "url": "/x"}]), j(pasos="AVANZAR")):
            with self.assertRaises(FormatoInvalido):
                v(datos)

    def test_no_json(self):
        with self.assertRaises(FormatoInvalido):
            leer_json("claro, voy a avanzar")
        with self.assertRaises(FormatoInvalido):
            leer_json("[1, 2]")
        self.assertEqual(leer_json('```json\n{"valido": false}\n```'), {"valido": False})

    def test_negacion_ambigua_multiple_y_silencio(self):
        self.assertFalse(v(j(transcripcion="no avances")).valido)
        self.assertFalse(v(j(transcripcion="")).valido)
        self.assertFalse(v(j(valido=False, codigo=None, duracion_ms=None, transcripcion="hola como estas")).valido)

    def test_detener_e_interruptores_sin_duracion(self):
        p = v(j(transcripcion="no te muevas, alto", codigo="DETENER", duracion_ms=None))
        self.assertTrue(p.valido)                     # la negación se permite para DETENER
        self.assertIsNone(p.duracion_ms)
        p = v(j(transcripcion="enciende las luces", codigo="LUCES", duracion_ms=900))
        self.assertTrue(p.valido)
        self.assertEqual((p.tipo, p.duracion_ms), ("interruptor", None))

    def test_secuencia_en_orden(self):
        p = v(j(transcripcion="avanza y luego gira a la derecha y enciende las luces", pasos=[
            {"codigo": "AVANZAR", "duracion_ms": 700}, {"codigo": "GIRAR_DERECHA", "duracion_ms": 1000},
            {"codigo": "LUCES", "duracion_ms": 800}]))
        self.assertTrue(p.valido)
        self.assertEqual([(x.codigo, x.tipo, x.duracion_ms) for x in p.pasos],
                         [("AVANZAR", "movimiento", 700), ("GIRAR_DERECHA", "movimiento", 1000), ("LUCES", "interruptor", None)])
        self.assertEqual((p.codigo, p.duracion_ms), ("AVANZAR", 700))      # el primer paso se repite arriba

    def test_secuencia_invalida_rechaza_todo(self):
        bien = {"codigo": "AVANZAR", "duracion_ms": 700}
        self.assertFalse(v(j(pasos=[bien] * 6)).valido)                                   # más de 5
        self.assertFalse(v(j(pasos=[bien, {"codigo": "SUBIR_PALA", "duracion_ms": 700}])).valido)  # uno inventado
        self.assertFalse(v(j(pasos=[bien, {"codigo": "DEMO_AUTO", "duracion_ms": None}])).valido)
        self.assertFalse(v(j(pasos=[bien, {"codigo": "RETROCEDER", "duracion_ms": 3000}])).valido)  # duración
        self.assertFalse(v(j(transcripcion="avanza y no gires", pasos=[bien])).valido)    # negada
        self.assertFalse(v(j(pasos=[])).valido)

    def test_transcripcion_de_whisper_prevalece(self):
        p = v(j(transcripcion="avanza"), transcripcion_externa="no avances")
        self.assertFalse(p.valido)


class Wav(unittest.TestCase):
    def test_duracion(self):
        from routers.voz import duracion_wav
        tasa, segundos = 16000, 2
        datos = b"\x00\x00" * tasa * segundos
        cabecera = b"RIFF" + struct.pack("<I", 36 + len(datos)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, tasa, tasa * 2, 2, 16)
        wav = cabecera + b"data" + struct.pack("<I", len(datos)) + datos
        self.assertAlmostEqual(duracion_wav(wav), 2.0)
        with self.assertRaises(ValueError):
            duracion_wav(b"no soy wav" * 10)


if __name__ == "__main__":
    unittest.main()
