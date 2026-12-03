from django.db.models import F

from album.models import Guest


def reserve_guest_quota(guest_id, count: int, max_photos: int) -> bool:
    """Atomically reserve quota for ``count`` photos.

    The conditional UPDATE is the concurrency guard: two simultaneous requests
    cannot both reserve the same remaining slots, because the database applies
    the filter and the increment in a single statement. This works with SQLite
    and PostgreSQL and does not rely on ``select_for_update``.
    """
    if count <= 0:
        return True
    updated = Guest.objects.filter(
        pk=guest_id,
        used_photos__lte=max_photos - count,
    ).update(used_photos=F("used_photos") + count)
    return updated == 1


def release_guest_quota(guest_id, count: int) -> None:
    """Return reserved slots that were not turned into saved photos."""
    if count <= 0:
        return
    Guest.objects.filter(pk=guest_id, used_photos__gte=count).update(
        used_photos=F("used_photos") - count
    )
