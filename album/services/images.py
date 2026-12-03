import hashlib
import io
import os
import warnings
from dataclasses import dataclass

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from PIL import Image, ImageOps, UnidentifiedImageError

from album.models import Photo

ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "HEIF", "HEIC"}


class PhotoValidationError(Exception):
    """A user-facing validation error for one uploaded file."""


@dataclass
class ProcessedImage:
    original_format: str
    width: int
    height: int
    display_bytes: bytes
    thumbnail_bytes: bytes
    sha256: str


def _format_mb(size: int) -> str:
    return f"{size / (1024 * 1024):.0f} MB"


def _check_size(uploaded_file):
    size = getattr(uploaded_file, "size", 0) or 0
    if size <= 0:
        raise PhotoValidationError("El archivo está vacío.")
    if size > settings.PHOTO_MAX_FILE_SIZE:
        raise PhotoValidationError(
            f"El archivo supera el tamaño máximo de {_format_mb(settings.PHOTO_MAX_FILE_SIZE)}."
        )


def _hash_file(uploaded_file) -> str:
    uploaded_file.seek(0)
    digest = hashlib.sha256()
    for chunk in iter(lambda: uploaded_file.read(1024 * 1024), b""):
        digest.update(chunk)
    uploaded_file.seek(0)
    return digest.hexdigest()


def _read_image(uploaded_file):
    uploaded_file.seek(0)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(uploaded_file) as probe:
                fmt = (probe.format or "").upper()
                width, height = probe.size
                if fmt not in ALLOWED_FORMATS:
                    raise PhotoValidationError(
                        "El formato no es compatible. Usá JPEG, PNG, WebP, HEIC o HEIF."
                    )
                if width <= 0 or height <= 0:
                    raise PhotoValidationError("La imagen tiene dimensiones inválidas.")
                if width > settings.PHOTO_MAX_DIMENSION or height > settings.PHOTO_MAX_DIMENSION:
                    raise PhotoValidationError(
                        f"La imagen supera el máximo de {settings.PHOTO_MAX_DIMENSION} px por lado."
                    )
                if width * height > settings.PHOTO_MAX_PIXELS:
                    megapixels = settings.PHOTO_MAX_PIXELS / 1_000_000
                    raise PhotoValidationError(
                        f"La imagen supera el máximo de {megapixels:.0f} megapíxeles."
                    )
                probe.verify()

        uploaded_file.seek(0)
        with Image.open(uploaded_file) as image:
            image = ImageOps.exif_transpose(image)
            image.load()
            return fmt, image.copy()
    except PhotoValidationError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning, OSError, ValueError):
        raise PhotoValidationError("La imagen está dañada o no se pudo leer.") from None


def _to_rgb(image: Image.Image) -> Image.Image:
    if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def _jpeg_bytes(image: Image.Image, max_size: int) -> bytes:
    resized = image.copy()
    resized.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
    # A fresh canvas guarantees that EXIF/GPS metadata is not carried over.
    clean = Image.new("RGB", resized.size, (255, 255, 255))
    clean.paste(resized)
    output = io.BytesIO()
    clean.save(
        output,
        format="JPEG",
        quality=settings.PHOTO_JPEG_QUALITY,
        optimize=True,
        progressive=True,
    )
    return output.getvalue()


def process_upload(uploaded_file) -> ProcessedImage:
    _check_size(uploaded_file)
    sha256 = _hash_file(uploaded_file)
    original_format, image = _read_image(uploaded_file)
    rgb = _to_rgb(image)
    return ProcessedImage(
        original_format=original_format,
        width=rgb.width,
        height=rgb.height,
        display_bytes=_jpeg_bytes(rgb, settings.PHOTO_DISPLAY_MAX_SIZE),
        thumbnail_bytes=_jpeg_bytes(rgb, settings.PHOTO_THUMBNAIL_MAX_SIZE),
        sha256=sha256,
    )


def save_photo(table, uploaded_file, batch_id, *, guest=None, processed=None) -> Photo:
    if processed is None:
        processed = process_upload(uploaded_file)
    filename = os.path.basename(uploaded_file.name or "foto")[:255]
    photo = Photo(
        table=table,
        guest=guest,
        batch_id=batch_id,
        original_filename=filename,
        declared_content_type=(uploaded_file.content_type or "")[:100],
        size_bytes=uploaded_file.size,
        width=processed.width,
        height=processed.height,
        original_format=processed.original_format,
        sha256=processed.sha256,
    )

    try:
        with transaction.atomic():
            uploaded_file.seek(0)
            photo.original.save(filename, uploaded_file, save=False)
            photo.display.save(
                "display.jpg",
                ContentFile(processed.display_bytes),
                save=False,
            )
            photo.thumbnail.save(
                "thumb.jpg",
                ContentFile(processed.thumbnail_bytes),
                save=False,
            )
            photo.save()
    except Exception:
        # Storage is not transactional: remove any file already written.
        for field in (photo.original, photo.display, photo.thumbnail):
            if field and field.name:
                try:
                    field.delete(save=False)
                except Exception:
                    pass
        raise

    return photo
