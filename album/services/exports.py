import hashlib
import json
import logging
import re
import tempfile
import zipfile
from datetime import timedelta
from pathlib import Path

from django.core.files import File
from django.db import transaction
from django.utils import timezone

from album.models import AlbumConfig, ExportBatch, Photo

logger = logging.getLogger(__name__)

ZIP_CHUNK_SIZE = 1024 * 1024


class ExportError(Exception):
    """A user-facing error while building the approved-originals ZIP."""


def approved_photos_queryset():
    return (
        Photo.objects.filter(status=Photo.Status.APPROVED)
        .select_related("table")
        .order_by("table__number", "created_at", "pk")
    )


def selection_fingerprint(photos=None) -> str:
    """Hash the exact approved selection without reading the image bytes."""
    if photos is None:
        photos = approved_photos_queryset()
    digest = hashlib.sha256()
    for photo in photos:
        digest.update(
            (
                f"{photo.pk}|{photo.table_id}|{photo.sha256}|"
                f"{photo.table.number}|{photo.size_bytes}|{photo.original.name}\n"
            ).encode("utf-8")
        )
    return digest.hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(ZIP_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_basename(photo) -> str:
    name = (photo.original_filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip(" .") or "foto"
    if len(name) > 120:
        suffix = Path(name).suffix[:12]
        name = name[: 120 - len(suffix)] + suffix
    return name


def _archive_name(photo) -> str:
    return f"mesa-{photo.table.number}/{photo.pk}_{_safe_basename(photo)}"


def _write_manifest(archive, manifest):
    archive.writestr(
        "manifest.json",
        json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
    )


def _write_readme(archive, manifest):
    lines = [
        "Álbum del casamiento — originales aprobados",
        "",
        f"Originales: {manifest['photo_count']}",
        f"Generado: {manifest['generated_at']}",
        f"Huella de selección: {manifest['selection_hash']}",
        "",
        "Este ZIP contiene los archivos originales sin recomprimir.",
        "Los nombres de archivo incluyen el ID de la foto para evitar duplicados.",
        "manifest.json incluye tamaño y SHA-256 de cada original.",
        "Los originales pueden conservar metadatos, incluida la ubicación.",
        "",
        "La copia de respaldo en Drive la guardan manualmente los novios.",
    ]
    archive.writestr("LEEME.txt", "\n".join(lines).encode("utf-8"))


def _write_zip(photos, *, selection_hash, generated_at, generated_by, temp_path):
    manifest_photos = []
    total_bytes = 0

    with zipfile.ZipFile(
        temp_path,
        mode="w",
        compression=zipfile.ZIP_STORED,
        allowZip64=True,
    ) as archive:
        for photo in photos:
            archived_as = _archive_name(photo)
            info = zipfile.ZipInfo(archived_as)
            info.compress_type = zipfile.ZIP_STORED
            info.date_time = timezone.localtime(generated_at).timetuple()[:6]

            try:
                with photo.original.open("rb") as source:
                    digest = hashlib.sha256()
                    actual_size = 0
                    with archive.open(info, "w", force_zip64=photo.size_bytes >= zipfile.ZIP64_LIMIT) as target:
                        while True:
                            chunk = source.read(ZIP_CHUNK_SIZE)
                            if not chunk:
                                break
                            target.write(chunk)
                            digest.update(chunk)
                            actual_size += len(chunk)
            except (FileNotFoundError, OSError, ValueError) as exc:
                raise ExportError(
                    f"No se pudo leer el original de {photo.original_filename or photo.pk}."
                ) from exc

            actual_sha256 = digest.hexdigest()
            if photo.sha256 and actual_sha256 != photo.sha256:
                raise ExportError(
                    f"El original de {photo.original_filename or photo.pk} "
                    "no coincide con el SHA-256 registrado."
                )
            if actual_size != photo.size_bytes:
                raise ExportError(
                    f"El tamaño del original de {photo.original_filename or photo.pk} "
                    "no coincide con el registrado."
                )

            total_bytes += actual_size
            manifest_photos.append(
                {
                    "id": str(photo.pk),
                    "table": photo.table.number,
                    "original_filename": photo.original_filename,
                    "archived_as": archived_as,
                    "size_bytes": actual_size,
                    "sha256": actual_sha256,
                    "format": photo.original_format,
                    "width": photo.width,
                    "height": photo.height,
                }
            )

        manifest = {
            "generated_at": generated_at.isoformat(),
            "generated_by": generated_by.get_username() if generated_by else None,
            "selection_hash": selection_hash,
            "photo_count": len(manifest_photos),
            "total_bytes": total_bytes,
            "photos": manifest_photos,
        }
        _write_manifest(archive, manifest)
        _write_readme(archive, manifest)

    # Verify the central directory and every entry before storing it.
    with zipfile.ZipFile(temp_path, mode="r") as archive:
        bad_entry = archive.testzip()
        if bad_entry is not None:
            raise ExportError(f"El ZIP generado está dañado en {bad_entry}.")

    archive_sha256 = _sha256_file(temp_path)
    archive_size = temp_path.stat().st_size
    return archive_sha256, archive_size, total_bytes


def _store_archive(batch, temp_path: Path, *, generated_at):
    filename = f"originales-aprobados-{timezone.localtime(generated_at):%Y%m%d-%H%M%S}.zip"
    with temp_path.open("rb") as source:
        batch.archive.save(filename, File(source), save=False)


def generate_export(user) -> ExportBatch:
    """Create a new ready ZIP. The previous current ZIP is untouched on failure."""
    photos = list(approved_photos_queryset())
    if not photos and not ExportBatch.objects.filter(is_current=True).exists():
        raise ExportError("No hay fotos aprobadas para exportar.")

    fingerprint = selection_fingerprint(photos)
    total_original_bytes = sum(photo.size_bytes for photo in photos)
    generated_at = timezone.now()
    batch = ExportBatch.objects.create(
        status=ExportBatch.Status.PENDING,
        selection_hash=fingerprint,
        approved_count=len(photos),
        total_bytes=total_original_bytes,
        generated_by=user,
    )

    try:
        AlbumConfig.load()
        with tempfile.TemporaryDirectory(prefix="album-export-") as temp_dir:
            temp_path = Path(temp_dir) / "originales-aprobados.zip"
            archive_sha256, archive_size, total_bytes = _write_zip(
                photos,
                selection_hash=fingerprint,
                generated_at=generated_at,
                generated_by=user,
                temp_path=temp_path,
            )
            _store_archive(batch, temp_path, generated_at=generated_at)

        with transaction.atomic():
            # Lock a stable row, even when there is no previous ZIP yet.
            AlbumConfig.objects.select_for_update().get(pk=1)
            if fingerprint != selection_fingerprint():
                raise ExportError("La selección cambió durante la generación. Volvé a intentarlo.")
            published_at = timezone.now()
            ExportBatch.objects.filter(is_current=True).update(
                is_current=False, superseded_at=published_at
            )

            batch.status = ExportBatch.Status.READY
            batch.is_current = True
            batch.archive_sha256 = archive_sha256
            batch.archive_size = archive_size
            batch.total_bytes = total_bytes
            batch.generated_at = published_at
            batch.failure_reason = ""
            batch.save(
                update_fields=[
                    "status",
                    "is_current",
                    "archive",
                    "archive_sha256",
                    "archive_size",
                    "total_bytes",
                    "generated_at",
                    "failure_reason",
                ]
            )
    except Exception as exc:
        if not isinstance(exc, ExportError):
            logger.exception("No se pudo generar el ZIP de originales aprobados")
        try:
            if batch.archive and batch.archive.name:
                batch.archive.delete(save=False)
        except Exception:
            logger.exception("No se pudo borrar el ZIP parcial")
        batch.is_current = False
        batch.status = ExportBatch.Status.FAILED
        batch.generated_at = None
        batch.failure_reason = (
            str(exc)[:2000] if isinstance(exc, ExportError)
            else "Falló la generación. Revisá el registro del servidor."
        )
        batch.save(
            update_fields=[
                "archive",
                "is_current",
                "status",
                "generated_at",
                "failure_reason",
            ]
        )
        if isinstance(exc, ExportError):
            raise
        raise ExportError(
            "No se pudo generar el ZIP. El ZIP anterior, si existe, sigue disponible."
        ) from exc

    return batch


def cleanup_old_exports(*, days: int, dry_run: bool = False) -> int:
    """Delete non-current exports older than ``days``. Returns affected rows."""
    cutoff = timezone.now() - timedelta(days=days)
    queryset = (
        ExportBatch.objects.filter(created_at__lt=cutoff, is_current=False)
        .exclude(status=ExportBatch.Status.PENDING)
    )
    count = 0
    for batch in queryset.iterator():
        if dry_run:
            count += 1
            continue
        if batch.archive and batch.archive.name:
            try:
                batch.archive.delete(save=False)
            except Exception:
                logger.exception("No se pudo borrar el ZIP %s", batch.pk)
                continue
        batch.delete()
        count += 1
    return count
