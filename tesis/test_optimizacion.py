from io import BytesIO
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    DecodedStreamObject,
    IndirectObject,
    NameObject,
    NumberObject,
    TextStringObject,
)
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from .optimizacion import optimizar_pdf


def pdf_foto(modo="RGB", formato="JPEG", filtro_simple=False, tamano=(2400, 1200)):
    imagen = Image.effect_noise(tamano, 55).convert(modo)
    archivo = BytesIO()
    imagen.save(archivo, formato, quality=96)
    salida = BytesIO()
    pdf = canvas.Canvas(salida, pagesize=(600, 800))
    pdf.setTitle("Memoria")
    recurso = ImageReader(BytesIO(archivo.getvalue()))
    for i in range(2):
        pdf.drawString(20, 720, "Texto conservado")
        pdf.drawImage(recurso, 0, 0, 600, 300, mask="auto")
        pdf.showPage()
    pdf.save()
    escritor = PdfWriter(clone_from=BytesIO(salida.getvalue()))
    escritor.pages[1].rotate(90)
    escritor.pages[0].cropbox.lower_left = (3, 4)
    escritor.add_outline_item("Inicio", 0)
    if filtro_simple:
        foto = escritor.pages[0].images[0]
        foto.replace(foto.image, quality=96)
    return serializar(escritor)


def serializar(escritor):
    salida = BytesIO()
    escritor.write(salida)
    return salida.getvalue()


def objeto(pagina):
    return pagina["/Resources"]["/XObject"][pagina.images.keys()[0]]


class OptimizacionTests(SimpleTestCase):
    def test_jpeg_compartido_filtro_simple_y_lista(self):
        for simple in (True, False):
            with self.subTest(simple=simple):
                datos = pdf_foto(filtro_simple=simple)
                filtro = objeto(PdfReader(BytesIO(datos)).pages[0])["/Filter"]
                self.assertEqual(isinstance(filtro, list), not simple)
                resultado, completa = optimizar_pdf(datos)
                self.assertTrue(completa)
                self.assertLess(len(resultado), len(datos))
                lector = PdfReader(BytesIO(resultado))
                self.assertEqual(len(lector.pages), 2)
                self.assertEqual(lector.metadata.title, "Memoria")
                self.assertEqual(lector.outline[0].title, "Inicio")
                self.assertEqual(lector.pages[1].rotation, 90)
                self.assertEqual(tuple(lector.pages[0].cropbox), (3, 4, 600, 800))
                for pagina in lector.pages:
                    self.assertEqual(tuple(pagina.mediabox), (0, 0, 600, 800))
                    self.assertIn("Texto conservado", pagina.extract_text())
                    self.assertEqual(pagina.images[0].image.size, (1600, 800))

    def test_no_recomprime_cmyk_png_transparencia_ni_imagen_enorme(self):
        for modo, formato, atributo in [
            ("CMYK", "JPEG", None),
            ("RGB", "PNG", None),
            ("RGBA", "PNG", None),
            ("RGB", "JPEG", "/Mask"),
            ("RGB", "JPEG", "/SMask"),
            ("RGB", "JPEG", "/Width"),
        ]:
            with self.subTest(modo=modo, atributo=atributo):
                escritor = PdfWriter(
                    clone_from=BytesIO(pdf_foto(modo, formato, tamano=(100, 100)))
                )
                foto = objeto(escritor.pages[0])
                if atributo:
                    foto[NameObject(atributo)] = NumberObject(500000)
                datos = serializar(escritor)
                with patch("tesis.optimizacion.Image.open", side_effect=AssertionError):
                    resultado, completa = optimizar_pdf(datos)
                self.assertTrue(completa)
                nueva = objeto(PdfReader(BytesIO(resultado)).pages[0])
                self.assertEqual(nueva.get_data(), foto.get_data())

    def test_firma_intacta(self):
        escritor = PdfWriter(clone_from=BytesIO(pdf_foto(tamano=(200, 100))))
        firma = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Sig"),
                NameObject("/ByteRange"): ArrayObject(
                    [NumberObject(i) for i in (0, 100, 200, 300)]
                ),
            }
        )
        campo = DictionaryObject(
            {
                NameObject("/FT"): NameObject("/Sig"),
                NameObject("/T"): TextStringObject("Firma"),
                NameObject("/V"): firma,
            }
        )
        escritor.root_object[NameObject("/AcroForm")] = DictionaryObject(
            {NameObject("/Fields"): ArrayObject([campo])}
        )
        datos = serializar(escritor)
        self.assertEqual(optimizar_pdf(datos), (datos, True))

    def test_tiempo_agotado_conserva_version_sin_perdida(self):
        datos = pdf_foto()
        with override_settings(PDF_OPTIMIZAR_IMAGENES=False):
            base, completa = optimizar_pdf(datos)
        self.assertTrue(completa)
        with override_settings(PDF_OPTIMIZAR_SEGUNDOS=0):
            self.assertEqual(optimizar_pdf(datos), (base, False))
            self.assertLess(len(optimizar_pdf(datos, sin_limite=True)[0]), len(base))

    def test_grises_con_decode_o_decodeparms_no_se_recomprimen(self):
        for clave, valor in (
            ("/Decode", ArrayObject([NumberObject(1), NumberObject(0)])),
            ("/DecodeParms", DictionaryObject()),
        ):
            with self.subTest(clave=clave):
                escritor = PdfWriter(
                    clone_from=BytesIO(pdf_foto("L", tamano=(400, 200)))
                )
                foto = objeto(escritor.pages[0])
                foto[NameObject(clave)] = valor
                jpeg = foto.get_data()
                resultado, completa = optimizar_pdf(serializar(escritor))
                self.assertTrue(completa)
                nueva = objeto(PdfReader(BytesIO(resultado)).pages[0])
                self.assertEqual(nueva.get_data(), jpeg)
                self.assertEqual(nueva[clave], valor)

    def test_icc_conserva_perfil_y_solo_reduce_canales_compatibles(self):
        for modo, canales, reducir in (
            ("RGB", 3, True),
            ("L", 1, True),
            ("CMYK", 4, False),
            ("RGB", 1, False),
            ("L", 3, False),
            ("RGB", 4, False),
        ):
            with self.subTest(modo=modo, canales=canales):
                escritor = PdfWriter(
                    clone_from=BytesIO(pdf_foto(modo, tamano=(400, 200)))
                )
                foto = objeto(escritor.pages[0])
                jpeg = foto.get_data()
                perfil = DecodedStreamObject()
                perfil.set_data(b"perfil de prueba")
                perfil[NameObject("/N")] = NumberObject(canales)
                espacio = ArrayObject(
                    [NameObject("/ICCBased"), escritor._add_object(perfil)]
                )
                foto[NameObject("/ColorSpace")] = escritor._add_object(espacio)
                resultado, completa = optimizar_pdf(serializar(escritor))
                self.assertTrue(completa)
                nueva = objeto(PdfReader(BytesIO(resultado)).pages[0])
                self.assertIsInstance(nueva.raw_get("/ColorSpace"), IndirectObject)
                color = nueva["/ColorSpace"]
                self.assertEqual(color[0], "/ICCBased")
                self.assertEqual(color[1].get_object()["/N"], canales)
                self.assertEqual(color[1].get_object().get_data(), perfil.get_data())
                if reducir:
                    self.assertLessEqual(len(nueva.get_data()), len(jpeg) * 0.9)
                    self.assertEqual(Image.open(BytesIO(nueva.get_data())).mode, modo)
                else:
                    self.assertEqual(nueva.get_data(), jpeg)

    def test_redondeo_a4_de_libreoffice_permite_optimizar(self):
        escritor = PdfWriter(clone_from=BytesIO(pdf_foto()))
        # Reservar el mismo ancho en bytes para mantener intacta la tabla xref.
        escritor.pages[1].mediabox.upper_right = (1111111111111111, 2222222222222222)
        marcador = b"/MediaBox [ 0 0 1111111111111111 2222222222222222 ]"
        caja = b"/MediaBox [ 0 0 595.303937007874 841.889763779528 ]"
        self.assertEqual(len(marcador), len(caja))
        datos = serializar(escritor).replace(marcador, caja, 1)
        self.assertIn(caja, datos)
        pagina = PdfReader(BytesIO(datos)).pages[1]
        self.assertEqual(
            tuple(map(float, pagina.mediabox)),
            (0, 0, 595.303937007874, 841.889763779528),
        )
        resultado, completa = optimizar_pdf(datos)
        self.assertTrue(completa)
        self.assertLess(len(resultado), len(datos))

    def test_rechaza_cambios_de_caja_rotacion_o_numero_de_paginas(self):
        # El relleno garantiza que la salida sea menor y se valide su geometría.
        datos = pdf_foto(tamano=(100, 100)) + b" " * 4096
        escribir = PdfWriter.write
        for cambio in ("mediabox", "cropbox", "rotacion", "paginas"):
            with self.subTest(cambio=cambio):

                def alterar(escritor, salida, cambio=cambio):
                    pagina = escritor.pages[0]
                    if cambio == "paginas":
                        del escritor.pages[-1]
                    elif cambio == "rotacion":
                        pagina.rotate(90)
                    else:
                        caja = getattr(pagina, cambio)
                        caja.left = float(caja.left) + 1
                    return escribir(escritor, salida)

                with (
                    patch.object(PdfWriter, "write", alterar),
                    self.assertLogs("tesis.optimizacion", "WARNING") as registro,
                ):
                    self.assertEqual(optimizar_pdf(datos), (datos, False))
                self.assertIn("Cambió la geometría del PDF", registro.output[0])
