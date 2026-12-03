import logging
import uuid

from django.conf import settings
from django.core.paginator import Paginator
from django.db import connection
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from album.models import AlbumConfig, Guest, Photo, Table
from album.services.images import PhotoValidationError, process_upload, save_photo
from album.services.quota import release_guest_quota, reserve_guest_quota

logger = logging.getLogger(__name__)

GALLERY_PAGE_SIZE = 24
UPLOAD_FLASH_SESSION_KEY = "album_upload_flash"


def _is_json_request(request) -> bool:
    return (
        request.headers.get("x-requested-with") == "XMLHttpRequest"
        or "application/json" in request.headers.get("accept", "")
    )


def _table_or_404(token):
    return get_object_or_404(Table, token=token, is_active=True)


def _approved_photos():
    return (
        Photo.objects.filter(status=Photo.Status.APPROVED, table__is_active=True)
        .select_related("table")
        .order_by("-created_at")
    )


def _remaining_photos(config, guest) -> int:
    return max(0, config.max_photos_per_submission - guest.used_photos)


def _guest_from_request(request):
    """Return the guest identified by the persistent cookie, creating one if needed."""
    raw = request.COOKIES.get(settings.GUEST_COOKIE_NAME)
    if raw:
        try:
            guest_id = uuid.UUID(raw)
        except (AttributeError, TypeError, ValueError):
            guest_id = None
        if guest_id:
            guest = Guest.objects.filter(pk=guest_id).first()
            if guest is not None:
                return guest, False
    return Guest.objects.create(), True


def _attach_guest_cookie(response, guest, created):
    if created:
        response.set_cookie(
            settings.GUEST_COOKIE_NAME,
            str(guest.pk),
            max_age=settings.GUEST_COOKIE_MAX_AGE,
            httponly=True,
            samesite="Lax",
            secure=not settings.DEBUG,
            path="/",
        )
    return response


def _store_upload_flash(request, token, *, results=None, error=None, code=None):
    flashes = request.session.get(UPLOAD_FLASH_SESSION_KEY, {})
    flashes[str(token)] = {"results": results, "error": error, "code": code}
    request.session[UPLOAD_FLASH_SESSION_KEY] = flashes


def _pop_upload_flash(request, token):
    flashes = request.session.get(UPLOAD_FLASH_SESSION_KEY, {})
    payload = flashes.pop(str(token), None)
    if flashes:
        request.session[UPLOAD_FLASH_SESSION_KEY] = flashes
    else:
        request.session.pop(UPLOAD_FLASH_SESSION_KEY, None)
    return payload


def _redirect_to_table(request, token, guest, guest_created, *, results=None, error=None, code=None):
    """Post/Redirect/Get for the no-JavaScript form.

    The result is shown once from the session, so reloading or going back to the
    table page cannot submit the same photos again.
    """
    _store_upload_flash(request, token, results=results, error=error, code=code)
    target = reverse("album:table_detail", args=[token]) + "#upload-results"
    response = redirect(target)
    response.status_code = 303
    response["Cache-Control"] = "private, no-store"
    return _attach_guest_cookie(response, guest, guest_created)


def _quota_error_message(config, guest, *, selected):
    remaining = _remaining_photos(config, guest)
    maximum = config.max_photos_per_submission
    max_unit = "foto" if maximum == 1 else "fotos"
    remaining_unit = "foto" if remaining == 1 else "fotos"
    if guest.used_photos >= maximum:
        if guest.used_photos > maximum:
            return (
                f"El máximo total se ajustó a {maximum} {max_unit} y ya usaste "
                f"{guest.used_photos}. No podés subir más. Tus fotos anteriores se conservan."
            )
        return (
            f"Ya usaste todo tu cupo de {maximum} {max_unit}. No podés subir más. "
            "Tus fotos anteriores se conservan."
        )
    return (
        f"Te quedan {remaining} {remaining_unit} de tu cupo total de {maximum}. "
        f"Seleccionaste {selected}. Ajustá la cantidad y volvé a enviar. "
        "No se guardó ninguna foto."
    )


def _page_context(
    table,
    config,
    request,
    guest,
    *,
    upload_results=None,
    upload_error=None,
    upload_error_code=None,
):
    photos_page = None
    if config.is_published:
        paginator = Paginator(_approved_photos(), GALLERY_PAGE_SIZE)
        photos_page = paginator.get_page(request.GET.get("page"))
    return {
        "table": table,
        "config": config,
        "guest": guest,
        "remaining": _remaining_photos(config, guest),
        "photos": photos_page,
        "gallery_base_url": reverse("album:table_detail", args=[table.token]),
        "upload_results": upload_results,
        "upload_error": upload_error,
        "upload_error_code": upload_error_code,
    }


def _json_error(message, config, guest, *, status, code, selected=None):
    payload = {
        "ok": False,
        "error": message,
        "code": code,
        "max_photos": config.max_photos_per_submission,
        "used_photos": guest.used_photos,
        "remaining": _remaining_photos(config, guest),
        "saved_count": 0,
        "uploads_enabled": config.uploads_enabled,
    }
    if selected is not None:
        payload["selected"] = selected
    return JsonResponse(payload, status=status)


@require_GET
def health(request):
    """Lightweight liveness/readiness probe for Render and uptime checks."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        logger.exception("Health check: la base de datos no responde")
        response = JsonResponse(
            {"status": "error", "database": "unavailable"},
            status=503,
        )
    else:
        response = JsonResponse(
            {
                "status": "ok",
                "database": "ok",
                "production": not settings.DEBUG,
            }
        )
    response["Cache-Control"] = "no-store"
    return response


def home(request):
    config = AlbumConfig.load()
    # The root page is a local convenience. Do not publish bearer tokens in
    # production; guests should arrive through their table QR.
    tables = Table.objects.filter(is_active=True).order_by("number") if settings.DEBUG else Table.objects.none()
    return render(
        request,
        "album/home.html",
        {"config": config, "tables": tables, "show_table_links": settings.DEBUG},
    )


@require_GET
def table_detail(request, token):
    table = _table_or_404(token)
    config = AlbumConfig.load()
    guest, guest_created = _guest_from_request(request)
    flash = _pop_upload_flash(request, table.token)
    response = render(
        request,
        "album/table_detail.html",
        _page_context(
            table,
            config,
            request,
            guest,
            upload_results=flash.get("results") if flash else None,
            upload_error=flash.get("error") if flash else None,
            upload_error_code=flash.get("code") if flash else None,
        ),
    )
    # The quota changes after every upload. Avoid showing a stale page when the
    # guest comes back from the gallery or from a result screen.
    response["Cache-Control"] = "private, no-store"
    return _attach_guest_cookie(response, guest, guest_created)


@require_GET
def gallery(request, token):
    table = _table_or_404(token)
    config = AlbumConfig.load()
    guest, guest_created = _guest_from_request(request)
    if not config.is_published:
        response = render(
            request,
            "album/gallery_closed.html",
            {"table": table, "config": config},
        )
        return _attach_guest_cookie(response, guest, guest_created)
    paginator = Paginator(_approved_photos(), GALLERY_PAGE_SIZE)
    photos_page = paginator.get_page(request.GET.get("page"))
    response = render(
        request,
        "album/gallery.html",
        {
            "table": table,
            "config": config,
            "photos": photos_page,
            "gallery_base_url": reverse("album:gallery", args=[table.token]),
        },
    )
    return _attach_guest_cookie(response, guest, guest_created)


@require_POST
def upload_photos(request, token):
    table = _table_or_404(token)
    config = AlbumConfig.load()
    guest, guest_created = _guest_from_request(request)
    wants_json = _is_json_request(request)

    def error_response(message, status, code, *, selected=None):
        if wants_json:
            response = _json_error(
                message,
                config,
                guest,
                status=status,
                code=code,
                selected=selected,
            )
            return _attach_guest_cookie(response, guest, guest_created)
        return _redirect_to_table(
            request,
            token,
            guest,
            guest_created,
            error=message,
            code=code,
        )

    # Check the state before touching request.FILES: Django parses and spools
    # multipart bodies before the view sees them.
    if not config.uploads_enabled:
        return error_response(
            "Las subidas están cerradas. No se puede enviar fotos en este momento.",
            403,
            "uploads_closed",
        )

    files = request.FILES.getlist("photos")
    if not files:
        return error_response("Seleccioná al menos una foto.", 400, "no_files")

    batch_size = sum(getattr(uploaded_file, "size", 0) or 0 for uploaded_file in files)
    if batch_size > settings.PHOTO_MAX_BATCH_SIZE:
        limit_mb = settings.PHOTO_MAX_BATCH_SIZE / (1024 * 1024)
        return error_response(
            f"El lote supera el máximo de {limit_mb:.0f} MB. Enviá menos fotos "
            "o elegí archivos más livianos.",
            413,
            "batch_too_large",
            selected=len(files),
        )

    remaining = _remaining_photos(config, guest)
    if remaining <= 0 or len(files) > remaining:
        return error_response(
            _quota_error_message(config, guest, selected=len(files)),
            409,
            "quota_exceeded",
            selected=len(files),
        )

    batch_id = uuid.uuid4()
    prepared = []
    failed = []

    # Validate and transform images before reserving quota. Invalid files never
    # consume quota, and a later storage failure releases only its own slot.
    for index, uploaded_file in enumerate(files):
        display_name = (uploaded_file.name or "archivo").rsplit("/", 1)[-1][:255]
        try:
            processed = process_upload(uploaded_file)
            prepared.append((index, uploaded_file, processed, display_name))
        except PhotoValidationError as exc:
            failed.append({"index": index, "name": display_name, "error": str(exc)})
        except Exception:
            logger.exception(
                "Error inesperado procesando una foto de la mesa %s",
                table.number,
            )
            failed.append(
                {
                    "index": index,
                    "name": display_name,
                    "error": "No se pudo guardar la foto. Intentá de nuevo.",
                }
            )

    # Re-read the configuration: the admin may have changed the maximum while
    # the images were being processed.
    config = AlbumConfig.load()
    if not prepared:
        guest.refresh_from_db()
        results = {"saved": [], "failed": failed}
        if wants_json:
            response = JsonResponse(
                {
                    "ok": False,
                    "saved": [],
                    "failed": failed,
                    "saved_count": 0,
                    "failed_count": len(failed),
                    "max_photos": config.max_photos_per_submission,
                    "used_photos": guest.used_photos,
                    "remaining": _remaining_photos(config, guest),
                    "uploads_enabled": config.uploads_enabled,
                }
            )
            return _attach_guest_cookie(response, guest, guest_created)
        return _redirect_to_table(
            request,
            token,
            guest,
            guest_created,
            results=results,
        )

    reserved_count = len(prepared)
    if not reserve_guest_quota(
        guest.pk,
        reserved_count,
        config.max_photos_per_submission,
    ):
        # Another request from this guest consumed the remaining quota first.
        guest.refresh_from_db()
        return error_response(
            _quota_error_message(config, guest, selected=len(files)),
            409,
            "quota_exceeded",
            selected=len(files),
        )

    saved = []
    saved_count = 0
    try:
        for index, uploaded_file, processed, display_name in prepared:
            try:
                photo = save_photo(
                    table,
                    uploaded_file,
                    batch_id,
                    guest=guest,
                    processed=processed,
                )
                saved.append({"index": index, "name": display_name, "id": str(photo.pk)})
                saved_count += 1
            except Exception:
                logger.exception(
                    "Error inesperado guardando una foto de la mesa %s",
                    table.number,
                )
                failed.append(
                    {
                        "index": index,
                        "name": display_name,
                        "error": "No se pudo guardar la foto. Intentá de nuevo.",
                    }
                )
    except Exception:
        release_guest_quota(guest.pk, reserved_count - saved_count)
        raise

    # Failed saves do not consume quota.
    if saved_count < reserved_count:
        release_guest_quota(guest.pk, reserved_count - saved_count)

    guest.refresh_from_db()
    config = AlbumConfig.load()
    results = {"saved": saved, "failed": failed}
    if wants_json:
        response = JsonResponse(
            {
                "ok": not failed,
                "saved": saved,
                "failed": failed,
                "saved_count": len(saved),
                "failed_count": len(failed),
                "max_photos": config.max_photos_per_submission,
                "used_photos": guest.used_photos,
                "remaining": _remaining_photos(config, guest),
                "uploads_enabled": config.uploads_enabled,
            }
        )
        return _attach_guest_cookie(response, guest, guest_created)
    return _redirect_to_table(
        request,
        token,
        guest,
        guest_created,
        results=results,
    )


def _serve_photo(request, pk, field_name):
    photo = get_object_or_404(Photo.objects.select_related("table"), pk=pk)
    config = AlbumConfig.load()
    is_staff = request.user.is_authenticated and request.user.is_staff
    is_public = (
        config.is_published
        and photo.status == Photo.Status.APPROVED
        and photo.table.is_active
    )
    if not is_staff and not is_public:
        raise Http404

    field = getattr(photo, field_name)
    if not field or not field.name:
        raise Http404
    try:
        file_handle = field.open("rb")
    except (FileNotFoundError, OSError, ValueError):
        raise Http404 from None

    response = FileResponse(file_handle, content_type="image/jpeg")
    response["Content-Disposition"] = f'inline; filename="foto-{photo.pk}.jpg"'
    # No-store makes unpublishing/rejecting effective immediately in the browser.
    response["Cache-Control"] = "private, no-store"
    return response


@require_GET
def photo_display(request, pk):
    return _serve_photo(request, pk, "display")


@require_GET
def photo_thumb(request, pk):
    return _serve_photo(request, pk, "thumbnail")
