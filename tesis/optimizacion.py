"""Optimización conservadora del PDF privado. La huella se calcula antes de entrar."""

import logging
from io import BytesIO
from time import monotonic

from django.conf import settings
from PIL import Image
from pypdf import PdfReader, PdfWriter

logger = logging.getLogger(__name__)


def _geometria(lector):
    return [(tuple(p.mediabox), tuple(p.cropbox), p.rotation) for p in lector.pages]


def _serializar(escritor, geometria, anterior):
    salida = BytesIO()
    escritor.write(salida)
    if salida.tell() >= len(anterior):
        return anterior
    salida.seek(0)
    if _geometria(PdfReader(salida)) != geometria:
        raise ValueError("Cambió la geometría del PDF")
    return salida.getvalue()


def _reducir_foto(pagina, clave, objeto):
    filtros = objeto.get("/Filter")
    if not filtros:
        return False
    filtros = filtros.get_object()
    ultimo = filtros[-1] if isinstance(filtros, list) else filtros
    if ultimo != "/DCTDecode" or "/Mask" in objeto or "/SMask" in objeto:
        return False
    if objeto.get("/ColorSpace") not in ("/DeviceRGB", "/DeviceGray"):
        return False
    if objeto["/Width"] * objeto["/Height"] > 40_000_000:
        return False

    # get_data elimina envolturas como ASCII85 y conserva el JPEG codificado.
    jpeg = objeto.get_data()
    with Image.open(BytesIO(jpeg)) as foto:
        if foto.mode not in ("RGB", "L") or foto.width * foto.height > 40_000_000:
            return False
        maximo = settings.PDF_IMAGEN_MAX_PX
        if max(foto.size) > maximo:
            foto.thumbnail((maximo, maximo), Image.Resampling.LANCZOS)
        calidad = settings.PDF_IMAGEN_CALIDAD
        prueba = BytesIO()
        foto.save(prueba, "JPEG", quality=calidad)
        if prueba.tell() * 10 > len(jpeg) * 9:
            return False
        pagina.images[clave].replace(foto, quality=calidad)
        return True


def _imagenes(escritor, limite):
    vistas = set()
    cambios = False
    for pagina in escritor.pages:
        for clave in pagina.images.keys():
            if monotonic() >= limite:
                return False, False
            # Las rutas de formularios son listas y las inline no son XObjects.
            if not isinstance(clave, str) or not clave.startswith("/"):
                continue
            objeto = pagina["/Resources"]["/XObject"][clave]
            referencia = objeto.indirect_reference
            if referencia is None or referencia.idnum in vistas:
                continue
            vistas.add(referencia.idnum)
            cambios |= _reducir_foto(pagina, clave, objeto)
    return cambios, monotonic() < limite


def optimizar_pdf(datos, *, sin_limite=False):
    """Devuelve (bytes, completa). Nunca persiste una recompresión parcial."""
    try:
        lector = PdfReader(BytesIO(datos))
        if b"/ByteRange" in datos or any(
            campo.get("/FT") == "/Sig" for campo in (lector.get_fields() or {}).values()
        ):
            return datos, True
        geometria = _geometria(lector)
        escritor = PdfWriter(clone_from=lector)
        for pagina in escritor.pages:
            pagina.compress_content_streams()
        escritor.compress_identical_objects(
            remove_duplicates=True, remove_unreferenced=True
        )
        base = _serializar(escritor, geometria, datos)
        if not settings.PDF_OPTIMIZAR_IMAGENES:
            return base, True
        limite = (
            float("inf")
            if sin_limite
            else monotonic() + settings.PDF_OPTIMIZAR_SEGUNDOS
        )
        cambios, completa = _imagenes(escritor, limite)
        if not completa or not cambios:
            return base, completa
        resultado = _serializar(escritor, geometria, base)
        if monotonic() >= limite:
            return base, False
        return resultado, True
    except Exception:
        logger.warning(
            "No se pudo optimizar el PDF, se conserva el recibido", exc_info=True
        )
        return datos, False
