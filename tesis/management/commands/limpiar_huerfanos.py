import os
import stat
from pathlib import Path
from time import time

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import FileField

from tesis.almacenamiento import AlmacenamientoPrivado


def referencias_privadas():
    nombres = set()
    for modelo in apps.get_models():
        for campo in modelo._meta.concrete_fields:
            if isinstance(campo, FileField) and isinstance(
                campo.storage, AlmacenamientoPrivado
            ):
                valores = modelo._base_manager.values_list(campo.name, flat=True)
                nombres.update(os.path.normpath(n) for n in valores.iterator() if n)
    return nombres


class Command(BaseCommand):
    help = "Cuenta los archivos privados sin referencia. Solo elimina con --confirmar"

    def add_arguments(self, parser):
        parser.add_argument("--confirmar", action="store_true")

    def handle(self, *args, **opciones):
        raiz = Path(settings.PRIVATE_MEDIA_ROOT)
        if raiz.is_symlink():
            raise CommandError("La raíz privada es un enlace simbólico")
        corte = time() - 3600
        referencias = referencias_privadas()
        cantidad = tamano = 0
        for carpeta, _, archivos in os.walk(raiz, followlinks=False):
            for nombre in archivos:
                ruta = Path(carpeta, nombre)
                info = ruta.lstat()
                if not stat.S_ISREG(info.st_mode):
                    continue
                if not referencias:
                    raise CommandError(
                        "Hay archivos pero ninguna referencia. Verifica la base de datos."
                    )
                if info.st_mtime > corte or str(ruta.relative_to(raiz)) in referencias:
                    continue
                if opciones["confirmar"]:
                    ruta.unlink()
                cantidad += 1
                tamano += info.st_size
        accion = "Eliminados" if opciones["confirmar"] else "Huérfanos"
        self.stdout.write(f"{accion}: {cantidad} archivos, {tamano} bytes")
