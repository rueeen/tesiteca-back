from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from tesis.models import Tesis
from tesis.optimizacion import optimizar_pdf


def guardar_resultado(tesis, datos, reemplazar):
    archivo = tesis.pdf_original
    anterior = archivo.name
    try:
        if reemplazar:
            archivo.save("original.pdf", ContentFile(datos), save=False)
        with transaction.atomic():
            # Evitar sobrescribir un reemplazo concurrente mientras se optimizaba.
            actualizadas = Tesis.objects.filter(
                pk=tesis.pk, pdf_original=anterior, pdf_optimizado=False
            ).update(
                pdf_original=archivo.name, tamano_bytes=len(datos), pdf_optimizado=True
            )
            if not actualizadas:
                raise ValueError("La tesis cambió durante la optimización")
            if archivo.name != anterior:
                transaction.on_commit(
                    lambda: archivo.storage.delete(anterior), robust=True
                )
    except Exception:
        if archivo.name and archivo.name != anterior:
            archivo.storage.delete(archivo.name)
        raise


class Command(BaseCommand):
    help = "Optimiza por lotes los PDF pendientes sin límite de tiempo"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--id", type=int)
        parser.add_argument("--limite", type=int)

    def handle(self, *args, **opciones):
        pendientes = Tesis.objects.filter(pdf_optimizado=False).order_by("pk")
        if opciones["id"] is not None:
            pendientes = pendientes.filter(pk=opciones["id"])
        limite = opciones["limite"]
        if limite is not None and limite < 1:
            raise CommandError("El límite debe ser positivo")
        pendientes = pendientes.select_related("carrera").defer("texto_extraido")[
            :limite
        ]
        total = pendientes.count()
        ahorro = errores = 0
        if opciones["dry_run"]:
            self.stdout.write("Simulación sin escritura")
        for i, tesis in enumerate(pendientes.iterator(chunk_size=1), 1):
            prefijo = f"[{i}/{total}] Tesis {tesis.pk}"
            try:
                with tesis.pdf_original.open("rb") as archivo:
                    original = archivo.read()
                datos, completa = optimizar_pdf(original, sin_limite=True)
                if not completa:
                    raise ValueError("Optimización incompleta")
                if not opciones["dry_run"]:
                    guardar_resultado(tesis, datos, len(datos) < len(original))
                ahorro += len(original) - len(datos)
                self.stdout.write(f"{prefijo}: {len(original)} → {len(datos)} bytes")
            except Exception as exc:
                errores += 1
                self.stderr.write(f"{prefijo}: {exc}")
        self.stdout.write(f"Ahorro total: {ahorro} bytes. Errores: {errores}")
