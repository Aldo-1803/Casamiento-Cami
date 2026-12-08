import uuid
from pathlib import Path

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.urls import reverse
from django.utils import timezone

from album.storage import PrivateStorage


private_storage = PrivateStorage()


def _extension_for_format(original_format: str, filename: str) -> str:
    fmt = (original_format or "").upper()
    mapping = {
        "JPEG": ".jpg",
        "PNG": ".png",
        "WEBP": ".webp",
        "HEIC": ".heic",
        "HEIF": ".heic",
    }
    suffix = Path(filename).suffix.lower()
    if fmt == "HEIF" and suffix in {".heic", ".heif"}:
        return suffix
    if fmt in mapping:
        return mapping[fmt]
    if suffix in {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}:
        return suffix
    return ".bin"


def original_upload_to(instance, filename):
    extension = _extension_for_format(instance.original_format, filename)
    return f"originals/mesa-{instance.table.number}/{instance.batch_id}/{uuid.uuid4().hex}{extension}"


def display_upload_to(instance, filename):
    return f"display/mesa-{instance.table.number}/{instance.batch_id}/{uuid.uuid4().hex}.jpg"


def thumbnail_upload_to(instance, filename):
    return f"thumbs/mesa-{instance.table.number}/{instance.batch_id}/{uuid.uuid4().hex}.jpg"


def export_upload_to(instance, filename):
    return f"exports/{instance.pk}/{filename}"


class AlbumConfig(models.Model):
    """Single global configuration row (pk=1)."""

    title = models.CharField("Título", max_length=120, default="Álbum del casamiento")
    wedding_date = models.DateField(
        "Fecha del casamiento",
        blank=True,
        null=True,
        help_text="Se muestra en la portada cuando está cargada.",
    )
    # Kept under its original name to preserve existing data; semantically it
    # is now the total quota per guest, not a per-submission limit.
    max_photos_per_submission = models.PositiveSmallIntegerField(
        "Máximo total de fotos por invitado",
        default=5,
        validators=[MinValueValidator(1), MaxValueValidator(20)],
        help_text=(
            "Cupo acumulado por invitado durante todo el casamiento. "
            "Si lo bajás por debajo de lo ya subido, esas fotos se conservan "
            "y el invitado no puede subir más. Valor inicial: 5."
        ),
    )
    max_table_number = models.PositiveSmallIntegerField(
        "Número máximo de mesa",
        blank=True,
        null=True,
        validators=[MinValueValidator(1)],
        help_text=(
            "Dejalo vacío para no fijar un tope. Se aplica al crear o renumerar mesas desde el admin. "
            "Las mesas ya guardadas conservan su número y su QR."
        ),
    )
    uploads_enabled = models.BooleanField(
        "Subidas abiertas",
        default=True,
        help_text="Si se cierra, los invitados no pueden subir fotos nuevas.",
    )
    is_published = models.BooleanField(
        "Galería publicada",
        default=False,
        help_text="Si se publica, la galería compartida muestra solo las fotos aprobadas.",
    )
    published_at = models.DateTimeField("Publicado desde", null=True, blank=True, editable=False)
    updated_at = models.DateTimeField("Actualizado", auto_now=True)

    class Meta:
        verbose_name = "Configuración del álbum"
        verbose_name_plural = "Configuración del álbum"

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        self.pk = 1
        if self.is_published and self.published_at is None:
            self.published_at = timezone.now()
        if not self.is_published:
            self.published_at = None
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class Table(models.Model):
    number = models.PositiveSmallIntegerField(
        "Número de mesa",
        unique=True,
        validators=[MinValueValidator(1)],
    )
    token = models.UUIDField("Token", default=uuid.uuid4, unique=True, editable=False)
    mission = models.TextField("Misión")
    is_active = models.BooleanField("Activa", default=True)
    created_at = models.DateTimeField("Creada", auto_now_add=True)

    class Meta:
        ordering = ["number"]
        verbose_name = "Mesa"
        verbose_name_plural = "Mesas"

    def __str__(self):
        return f"Mesa {self.number}"

    def get_absolute_url(self):
        return reverse("album:table_detail", kwargs={"token": self.token})


class Guest(models.Model):
    """Persistent guest identity, shared by all table routes via a cookie."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    used_photos = models.PositiveIntegerField("Fotos usadas", default=0, editable=False)
    quota_revision = models.PositiveBigIntegerField(default=0, editable=False)
    created_at = models.DateTimeField("Creado", auto_now_add=True)
    updated_at = models.DateTimeField("Actualizado", auto_now=True)

    class Meta:
        verbose_name = "Invitado"
        verbose_name_plural = "Invitados"

    def __str__(self):
        return f"Invitado {str(self.pk)[:8]}"


class GuestQuotaReservation(models.Model):
    # The reservation ID is also the batch ID on its photos.
    id = models.UUIDField(primary_key=True, editable=False)
    guest = models.ForeignKey(Guest, on_delete=models.CASCADE, related_name="quota_reservations")
    pending = models.PositiveSmallIntegerField()
    expires_at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["guest", "expires_at"], name="quota_guest_expiry_idx")]


class Photo(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pendiente"
        APPROVED = "approved", "Aprobada"
        REJECTED = "rejected", "Rechazada"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    table = models.ForeignKey(Table, on_delete=models.CASCADE, related_name="photos")
    # Nullable so photos uploaded before this increment are preserved. Their
    # quota is not charged to any new guest.
    guest = models.ForeignKey(
        Guest,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="photos",
        editable=False,
        verbose_name="Invitado",
    )
    batch_id = models.UUIDField("Lote", default=uuid.uuid4, editable=False, db_index=True)

    # The original is kept untouched and private for the future ZIP export.
    original = models.FileField(
        "Original",
        upload_to=original_upload_to,
        storage=private_storage,
        max_length=255,
    )
    original_format = models.CharField("Formato original", max_length=10, blank=True, editable=False)
    display = models.ImageField(
        "Versión para galería",
        upload_to=display_upload_to,
        storage=private_storage,
        max_length=255,
    )
    thumbnail = models.ImageField(
        "Miniatura",
        upload_to=thumbnail_upload_to,
        storage=private_storage,
        max_length=255,
    )

    status = models.CharField(
        "Estado",
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    original_filename = models.CharField("Nombre original", max_length=255)
    declared_content_type = models.CharField("Tipo declarado", max_length=100, blank=True)
    size_bytes = models.PositiveBigIntegerField("Tamaño")
    width = models.PositiveIntegerField("Ancho")
    height = models.PositiveIntegerField("Alto")
    sha256 = models.CharField("SHA-256", max_length=64, blank=True, db_index=True)

    rejection_reason = models.TextField("Motivo de rechazo", blank=True)
    created_at = models.DateTimeField("Subida", auto_now_add=True, db_index=True)
    reviewed_at = models.DateTimeField("Revisada", null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_photos",
        verbose_name="Revisada por",
    )

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Foto"
        verbose_name_plural = "Fotos"
        indexes = [
            models.Index(fields=["status", "created_at"], name="photo_status_created_idx"),
            models.Index(fields=["table", "created_at"], name="photo_table_created_idx"),
        ]

    def __str__(self):
        return f"Foto de {self.table} ({self.get_status_display()})"

    @property
    def size_mb(self):
        return self.size_bytes / (1024 * 1024)


@receiver(post_delete, sender=Photo)
def delete_photo_files(sender, instance, **kwargs):
    """Remove private files when a photo row is deleted, including cascades."""
    for field in (instance.original, instance.display, instance.thumbnail):
        if field and field.name:
            try:
                field.storage.delete(field.name)
            except Exception:
                # Cleanup must not make deletion fail.
                pass


class ExportBatch(models.Model):
    """Persistent ZIP of approved originals, downloadable only from the admin."""

    class Status(models.TextChoices):
        PENDING = "pending", "Generando"
        READY = "ready", "Listo"
        FAILED = "failed", "Falló"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(
        "Estado",
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    is_current = models.BooleanField("Vigente", default=False, db_index=True)
    archive = models.FileField(
        "ZIP",
        upload_to=export_upload_to,
        storage=private_storage,
        max_length=255,
        blank=True,
    )
    archive_sha256 = models.CharField("SHA-256 del ZIP", max_length=64, blank=True)
    archive_size = models.PositiveBigIntegerField("Tamaño del ZIP", default=0)
    selection_hash = models.CharField("Huella de selección", max_length=64, blank=True)
    approved_count = models.PositiveIntegerField("Originales aprobados", default=0)
    total_bytes = models.PositiveBigIntegerField("Bytes de originales", default=0)
    failure_reason = models.TextField("Error", blank=True)
    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="generated_exports",
        verbose_name="Generado por",
    )
    created_at = models.DateTimeField("Creado", auto_now_add=True, db_index=True)
    generated_at = models.DateTimeField("Generado", null=True, blank=True)
    superseded_at = models.DateTimeField("Reemplazado", null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Exportación ZIP"
        verbose_name_plural = "Exportaciones ZIP"
        permissions = [
            (
                "export_originals",
                "Puede generar y descargar el ZIP de originales aprobados",
            )
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["is_current"],
                condition=models.Q(is_current=True),
                name="unique_current_export_batch",
            )
        ]

    def __str__(self):
        created = timezone.localtime(self.created_at).strftime("%Y-%m-%d %H:%M")
        return f"Exportación {created} ({self.get_status_display()})"

    @property
    def can_download(self):
        return self.status == self.Status.READY and bool(self.archive)

    @property
    def is_stale(self):
        if self.status != self.Status.READY or not self.selection_hash:
            return False
        from album.services.exports import selection_fingerprint

        return self.selection_hash != selection_fingerprint()

    @property
    def download_filename(self):
        timestamp = self.generated_at or self.created_at
        return f"originales-aprobados-{timezone.localtime(timestamp):%Y%m%d-%H%M}.zip"
