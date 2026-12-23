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
                pk=tesis.pk, pdf_original=anterior, pdf_optimizado=tesis.pdf_optimizado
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
        parser.add_argument(
            "--desde-id", type=int, help="Procesar solo IDs mayores que N", metavar="N"
        )
        parser.add_argument(
            "--incluir-optimizadas",
            action="store_true",
            help="Revisar también los PDF ya optimizados",
        )

    def handle(self, *args, **opciones):
        limite = opciones["limite"]
        if limite is not None and limite < 1:
            raise CommandError("El límite debe ser positivo")
        pendientes = Tesis.objects.filter(pdf_optimizado=False)
        candidatas = (
            Tesis.objects.all() if opciones["incluir_optimizadas"] else pendientes
        )
        identificador = opciones["id"]
        if identificador is not None:
            try:
                optimizada = Tesis.objects.values_list("pdf_optimizado", flat=True).get(
                    pk=identificador
                )
            except Tesis.DoesNotExist as exc:
                raise CommandError(f"No existe la tesis {identificador}") from exc
            if optimizada and not opciones["incluir_optimizadas"]:
                self.stdout.write(
                    f"Tesis {identificador} ya optimizada. Usa --incluir-optimizadas para revisarla."
                )
            candidatas = candidatas.filter(pk=identificador)
        if opciones["desde_id"] is not None:
            candidatas = candidatas.filter(pk__gt=opciones["desde_id"])
        lote = (
            candidatas.order_by("pk")
            .select_related("carrera")
            .defer("texto_extraido")[:limite]
        )
        total = lote.count()
        ahorro = errores = 0
        ultimo = None
        if opciones["dry_run"]:
            self.stdout.write("Simulación sin escritura")
        for i, tesis in enumerate(lote.iterator(chunk_size=1), 1):
            ultimo = tesis.pk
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
        restantes = (
            candidatas.filter(pk__gt=ultimo).count() if ultimo is not None else 0
        )
        self.stdout.write(
            f"Último ID procesado: {ultimo if ultimo is not None else 'ninguno'}. Restantes: {restantes}"
        )
        self.stdout.write(f"Total de pendientes en la base: {pendientes.count()}")
