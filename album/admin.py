import logging
from io import BytesIO

import qrcode
from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html

from album.models import AlbumConfig, ExportBatch, Guest, Photo, Table
from album.services.exports import ExportError, approved_photos_queryset, generate_export
from album.services.quota import lock_guest_quota, with_reserved_quota, write_used_quota

logger = logging.getLogger(__name__)


@admin.register(AlbumConfig)
class AlbumConfigAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "max_photos_per_submission",
        "uploads_enabled",
        "is_published",
        "published_at",
        "updated_at",
    )
    fields = (
        "title",
        "wedding_date",
        "max_photos_per_submission",
        "max_table_number",
        "uploads_enabled",
        "is_published",
        "published_at",
        "updated_at",
    )
    readonly_fields = ("published_at", "updated_at")
    actions = ("publicar_album", "despublicar_album", "abrir_subidas", "cerrar_subidas")

    def has_add_permission(self, request):
        return not AlbumConfig.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def _set_state(self, request, queryset, *, published=None, uploads=None, description=""):
        count = 0
        for config in queryset:
            if published is not None:
                config.is_published = published
            if uploads is not None:
                config.uploads_enabled = uploads
            config.save()
            self.log_change(request, config, description)
            count += 1
        self.message_user(request, f"{count} configuración(es) actualizada(s).", messages.SUCCESS)

    @admin.action(description="Publicar galería")
    def publicar_album(self, request, queryset):
        self._set_state(request, queryset, published=True, description="Galería publicada")

    @admin.action(description="Despublicar galería")
    def despublicar_album(self, request, queryset):
        self._set_state(request, queryset, published=False, description="Galería despublicada")

    @admin.action(description="Abrir subidas")
    def abrir_subidas(self, request, queryset):
        self._set_state(request, queryset, uploads=True, description="Subidas abiertas")

    @admin.action(description="Cerrar subidas")
    def cerrar_subidas(self, request, queryset):
        self._set_state(request, queryset, uploads=False, description="Subidas cerradas")


class QuotaConfirmationForm(forms.Form):
    snapshot = forms.CharField(widget=forms.HiddenInput)
    reason = forms.CharField(label="Motivo (opcional)", max_length=250, required=False)


class QuotaRefundForm(QuotaConfirmationForm):
    amount = forms.IntegerField(label="Lugares a devolver", min_value=1)
    field_order = ("amount", "reason")


@admin.register(Guest)
class GuestAdmin(admin.ModelAdmin):
    change_form_template = "admin/album/guest/change_form.html"
    list_display = ("short_id", "used_photos", "reserved_photos", "photo_count", "created_at", "updated_at")
    fields = readonly_fields = ("id", "used_photos", "reserved_photos", "photo_count", "created_at", "updated_at")
    search_fields = ("id",)

    def get_queryset(self, request):
        return with_reserved_quota(super().get_queryset(request))

    def get_list_display(self, request):
        fields = super().get_list_display(request)
        return (*fields, "quota_actions") if self.can_adjust_quota(request) else fields

    @admin.display(description="Invitado")
    def short_id(self, obj):
        return str(obj.pk)[:8]

    @admin.display(description="Fotos guardadas")
    def photo_count(self, obj):
        return obj.photos.count()

    @admin.display(description="Lugares reservados en curso", ordering="reserved_photos")
    def reserved_photos(self, obj):
        return obj.reserved_photos

    @admin.display(description="Ajustar cupo")
    def quota_actions(self, obj):
        return format_html(
            '<a href="{}">Reiniciar cupo</a> · <a href="{}">Devolver lugares</a>',
            reverse("admin:album_guest_reset_quota", args=[obj.pk]),
            reverse("admin:album_guest_refund_quota", args=[obj.pk]),
        )

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        if obj is not None:
            if self.can_adjust_quota(request):
                context["quota_actions"] = self.quota_actions(obj)
            if self.admin_site.get_model_admin(Photo).has_view_or_change_permission(request):
                context["photos_url"] = reverse("admin:album_photo_changelist", query={"guest__id__exact": obj.pk})
        return super().render_change_form(request, context, add, change, form_url, obj)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        # Do not let the standard change form save a stale Guest instance.
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def can_adjust_quota(self, request):
        return request.user.has_perm("album.change_guest")

    def get_urls(self):
        view = self.admin_site.admin_view(self.adjust_quota)
        return [
            path("<uuid:guest_id>/reiniciar-cupo/", view, {"reset": True}, name="album_guest_reset_quota"),
            path("<uuid:guest_id>/devolver-cupo/", view, {"reset": False}, name="album_guest_refund_quota"),
        ] + super().get_urls()

    @staticmethod
    def quota_snapshot(guest, maximum, reset):
        return [str(guest.pk), guest.quota_revision, guest.used_photos, guest.reserved_photos, maximum, reset]

    def adjust_quota(self, request, guest_id, reset):
        if not self.can_adjust_quota(request):
            raise PermissionDenied
        if request.method not in {"GET", "POST"}:
            return HttpResponseNotAllowed(["GET", "POST"])

        guest = get_object_or_404(with_reserved_quota(include_expired=True), pk=guest_id)
        maximum = AlbumConfig.load().max_photos_per_submission
        form_class = QuotaConfirmationForm if reset else QuotaRefundForm
        title = "Reiniciar cupo" if reset else "Devolver lugares"
        salt = "album.guest.quota"
        status = 200
        initial = {}
        form = form_class(request.POST) if request.method == "POST" else None
        if form is not None and form.is_valid():
            try:
                confirmed = signing.loads(form.cleaned_data["snapshot"], salt=salt, max_age=900)
            except signing.BadSignature:
                confirmed = None

            with transaction.atomic():
                guest = lock_guest_quota(guest_id, include_expired=True)
                maximum = AlbumConfig.load().max_photos_per_submission
                amount = guest.used_photos if reset else form.cleaned_data["amount"]
                if confirmed != self.quota_snapshot(guest, maximum, reset):
                    self.message_user(
                        request, "El estado del cupo cambió o la confirmación venció. Revisalo y volvé a confirmar.",
                        messages.WARNING,
                    )
                    initial = form.cleaned_data.copy()
                    form = None
                    status = 409
                elif amount > guest.used_photos:
                    form.add_error("amount", "No podés devolver más lugares que los usados.")
                else:
                    after = guest.used_photos - amount
                    write_used_quota(guest.pk, after)
                    description = f"{title}: {amount} lugares devueltos; cupo usado: {guest.used_photos} → {after}."
                    if form.cleaned_data["reason"]:
                        description += f" Motivo: {form.cleaned_data['reason']}"
                    self.log_change(request, guest, description)
                    available = max(0, maximum - after - guest.reserved_photos)
                    self.message_user(request, f"Cupo ajustado. Lugares disponibles: {available}.", messages.SUCCESS)
                    return redirect("admin:album_guest_change", guest.pk)

        if form is None:
            initial["snapshot"] = signing.dumps(self.quota_snapshot(guest, maximum, reset), salt=salt)
            form = form_class(initial=initial)
        request.current_app = self.admin_site.name
        return TemplateResponse(
            request,
            "admin/album/guest/adjust_quota.html",
            {
                **self.admin_site.each_context(request),
                "title": title,
                "opts": self.model._meta,
                "original": guest,
                "form": form,
                "reset": reset,
                "maximum": maximum,
                "available": max(0, maximum - guest.used_photos - guest.reserved_photos),
                "available_after_reset": max(0, maximum - guest.reserved_photos),
                "photo_count": guest.photos.count(),
            },
            status=status,
        )


class TableAdminForm(forms.ModelForm):
    def clean_number(self):
        number = self.cleaned_data["number"]
        if not self.instance._state.adding and number == self.instance.number:
            return number

        limit = AlbumConfig.load().max_table_number
        if limit is not None and number > limit:
            raise ValidationError(
                "El número máximo de mesa configurado es %(limit)s.",
                code="max_table_number",
                params={"limit": limit},
            )
        return number


@admin.register(Table)
class TableAdmin(admin.ModelAdmin):
    form = TableAdminForm
    change_form_template = "admin/album/table/change_form.html"
    list_filter = ("is_active",)
    search_fields = ("number", "mission")
    readonly_fields = ("created_at",)
    fields = ("number", "mission", "is_active", "created_at")
    view_on_site = False

    class Media:
        css = {"all": ("album/admin/table_links.css",)}
        js = ("album/admin/table_links.js",)

    @staticmethod
    def _guest_url(request, obj):
        guest_path = obj.get_absolute_url()
        if settings.GUEST_SITE_ORIGIN:
            return settings.GUEST_SITE_ORIGIN + guest_path
        return request.build_absolute_uri(guest_path)

    def _guest_link_context(self, request, obj):
        return {
            "guest_url": self._guest_url(request, obj),
            "qr_url": reverse("admin:album_table_download_qr", args=[obj.pk]),
        }

    def get_list_display(self, request):
        @admin.display(description="Enlace de invitados")
        def guest_link(obj):
            return render_to_string(
                "admin/album/table/guest_link.html", self._guest_link_context(request, obj)
            )

        return ("number", "mission_short", guest_link, "is_active", "photo_count")

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        if not add and obj is not None:
            context.update(self._guest_link_context(request, obj))
        return super().render_change_form(request, context, add, change, form_url, obj)

    def get_urls(self):
        return [
            path(
                "<int:object_id>/qr/",
                self.admin_site.admin_view(self.download_qr),
                name="album_table_download_qr",
            ),
        ] + super().get_urls()

    def download_qr(self, request, object_id):
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        obj = get_object_or_404(self.get_queryset(request), pk=object_id)
        if not self.has_view_or_change_permission(request, obj):
            raise PermissionDenied

        qr = qrcode.QRCode(box_size=12, border=4)
        qr.add_data(self._guest_url(request, obj))
        image = qr.make_image(fill_color="black", back_color="white")
        png = BytesIO()
        image.save(png, format="PNG")
        png.seek(0)
        return FileResponse(
            png, content_type="image/png", as_attachment=True, filename=f"mesa-{obj.number:02d}.png"
        )

    @admin.display(description="Misión")
    def mission_short(self, obj):
        text = obj.mission.strip().replace("\n", " ")
        return text[:70] + ("…" if len(text) > 70 else "")

    @admin.display(description="Fotos")
    def photo_count(self, obj):
        return obj.photos.count()


@admin.register(Photo)
class PhotoAdmin(admin.ModelAdmin):
    list_display = (
        "preview",
        "table",
        "status",
        "created_at",
        "original_filename",
        "size_display",
        "batch_id",
    )
    list_filter = ("status", "table", "created_at")
    search_fields = ("original_filename", "table__number")
    date_hierarchy = "created_at"
    list_per_page = 50
    actions = ("approve_photos", "reject_photos")
    fields = (
        "preview_large",
        "table",
        "status",
        "rejection_reason",
        "original_filename",
        "original_format",
        "declared_content_type",
        "size_bytes",
        "width",
        "height",
        "sha256",
        "batch_id",
        "created_at",
        "reviewed_at",
        "reviewed_by",
    )
    readonly_fields = (
        "preview_large",
        "table",
        "original_filename",
        "original_format",
        "declared_content_type",
        "size_bytes",
        "width",
        "height",
        "sha256",
        "batch_id",
        "created_at",
        "reviewed_at",
        "reviewed_by",
    )

    @admin.display(description="Vista previa")
    def preview(self, obj):
        if not obj.thumbnail:
            return "—"
        return format_html(
            '<img src="{}" alt="Vista previa" style="height:64px;width:64px;object-fit:cover;border-radius:6px;">',
            reverse("album:photo_thumb", args=[obj.pk]),
        )

    @admin.display(description="Vista previa")
    def preview_large(self, obj):
        if not obj.display:
            return "—"
        return format_html(
            '<a href="{}" target="_blank" rel="noopener">'
            '<img src="{}" alt="Vista previa" style="max-height:420px;max-width:100%;border-radius:8px;">'
            "</a>",
            reverse("album:photo_display", args=[obj.pk]),
            reverse("album:photo_display", args=[obj.pk]),
        )

    @admin.display(description="Tamaño")
    def size_display(self, obj):
        return f"{obj.size_mb:.1f} MB"

    def has_add_permission(self, request):
        # Photos are created only through the guest upload flow.
        return False

    def _set_review(self, request, queryset, status):
        now = timezone.now()
        for photo in queryset:
            photo.status = status
            photo.reviewed_at = now
            photo.reviewed_by = request.user
            if status == Photo.Status.APPROVED:
                photo.rejection_reason = ""
            photo.save(update_fields=["status", "reviewed_at", "reviewed_by", "rejection_reason"])
            self.log_change(request, photo, f"Foto marcada como {photo.get_status_display()}")
        self.message_user(
            request,
            f"{queryset.count()} foto(s) marcada(s) como {Photo.Status(status).label.lower()}.",
            messages.SUCCESS,
        )

    @admin.action(description="Aprobar fotos seleccionadas")
    def approve_photos(self, request, queryset):
        self._set_review(request, queryset, Photo.Status.APPROVED)

    @admin.action(description="Rechazar fotos seleccionadas")
    def reject_photos(self, request, queryset):
        self._set_review(request, queryset, Photo.Status.REJECTED)

    def save_model(self, request, obj, form, change):
        if "status" in form.changed_data:
            if obj.status in {Photo.Status.APPROVED, Photo.Status.REJECTED}:
                obj.reviewed_at = timezone.now()
                obj.reviewed_by = request.user
            else:
                obj.reviewed_at = None
                obj.reviewed_by = None
        if obj.status == Photo.Status.APPROVED:
            obj.rejection_reason = ""
        super().save_model(request, obj, form, change)


@admin.register(ExportBatch)
class ExportBatchAdmin(admin.ModelAdmin):
    change_list_template = "admin/album/exportbatch/change_list.html"
    list_display = (
        "created_at",
        "status",
        "is_current",
        "approved_count",
        "archive_size_display",
        "generated_by",
        "download_link",
    )
    list_filter = ("status", "is_current")
    list_per_page = 20
    readonly_fields = (
        "id",
        "status",
        "is_current",
        "download_link",
        "archive_sha256",
        "archive_size",
        "selection_hash",
        "approved_count",
        "total_bytes",
        "failure_reason",
        "generated_by",
        "created_at",
        "generated_at",
        "superseded_at",
    )
    fields = readonly_fields
    ordering = ("-created_at",)

    def has_module_permission(self, request):
        return self.has_export_permission(request)

    def has_view_permission(self, request, obj=None):
        return self.has_export_permission(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_export_permission(self, request):
        return self.admin_site.has_permission(request) and request.user.has_perm("album.export_originals")

    def get_urls(self):
        custom_urls = [
            path(
                "generate/",
                self.admin_site.admin_view(self.generate_view),
                name="album_exportbatch_generate",
            ),
            path(
                "<uuid:pk>/download/",
                self.admin_site.admin_view(self.download_view),
                name="album_exportbatch_download",
            ),
        ]
        return custom_urls + super().get_urls()

    def changelist_view(self, request, extra_context=None):
        if not self.has_export_permission(request):
            raise PermissionDenied
        current = ExportBatch.objects.filter(is_current=True).first()
        extra_context = {
            **(extra_context or {}),
            "approved_count": approved_photos_queryset().count(),
            "current_batch": current,
            "current_is_stale": current is not None and current.is_stale,
        }
        return super().changelist_view(request, extra_context=extra_context)

    def generate_view(self, request):
        if not self.has_export_permission(request):
            raise PermissionDenied
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])

        try:
            batch = generate_export(request.user)
        except ExportError as exc:
            self.message_user(request, str(exc), messages.ERROR)
        else:
            self.message_user(
                request,
                f"ZIP generado con {batch.approved_count} original(es) aprobado(s).",
                messages.SUCCESS,
            )
            logger.info(
                "ZIP de originales generado por %s: %s fotos, %s bytes",
                request.user,
                batch.approved_count,
                batch.archive_size,
            )
        return redirect("admin:album_exportbatch_changelist")

    def download_view(self, request, pk):
        if not self.has_export_permission(request):
            raise PermissionDenied
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        batch = get_object_or_404(ExportBatch, pk=pk)
        if not batch.can_download:
            raise Http404
        try:
            file_handle = batch.archive.storage.open_download(batch.archive.name)
        except FileNotFoundError:
            raise Http404 from None

        response = FileResponse(
            file_handle,
            content_type="application/zip",
            as_attachment=True,
            filename=batch.download_filename,
        )
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Length"] = str(batch.archive_size)
        logger.info("Descarga del ZIP %s iniciada por el usuario %s", batch.pk, request.user.pk)
        return response

    @admin.display(description="Tamaño ZIP")
    def archive_size_display(self, obj):
        if not obj.archive_size:
            return "—"
        return f"{obj.archive_size / (1024 * 1024):.1f} MB"

    @admin.display(description="Descargar")
    def download_link(self, obj):
        if not obj.can_download:
            return "—"
        return format_html(
            '<a class="button" href="{}">Descargar ZIP</a>',
            reverse("admin:album_exportbatch_download", args=[obj.pk]),
        )
