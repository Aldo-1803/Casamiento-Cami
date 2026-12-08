from datetime import timedelta

from django.db import transaction
from django.db.models import F, OuterRef, Subquery, Sum
from django.db.models.functions import Coalesce, Now
from django.shortcuts import get_object_or_404

from album.models import Guest, GuestQuotaReservation


RESERVATION_LEASE = timedelta(minutes=15)


class ReservationExpired(Exception):
    """An upload no longer owns the slot needed to save a photo."""


def with_reserved_quota(queryset=None, *, include_expired=False):
    if queryset is None:
        queryset = Guest.objects.all()
    reservations = GuestQuotaReservation.objects.filter(guest_id=OuterRef("pk"))

    def pending_total(qs):
        totals = qs.values("guest_id").annotate(total=Sum("pending")).values("total")
        return Coalesce(Subquery(totals), 0)

    queryset = queryset.annotate(reserved_photos=pending_total(reservations.filter(expires_at__gt=Now())))
    if include_expired:
        queryset = queryset.annotate(expired_slots=pending_total(reservations.filter(expires_at__lte=Now())))
    return queryset


def lock_guest_quota(guest_id, *, include_expired=False):
    """First query in a quota write transaction; serialize writers for this guest.

    UPDATE takes a row lock in PostgreSQL and a write lock in SQLite. Unlike a
    read followed by an UPDATE, it doesn't try to upgrade a SQLite read lock.
    Never hold this lock across image processing or private storage I/O.
    """
    Guest.objects.filter(pk=guest_id).update(quota_revision=F("quota_revision"))
    return get_object_or_404(with_reserved_quota(include_expired=include_expired), pk=guest_id)


@transaction.atomic
def reserve_guest_quota(guest_id, batch_id, count: int, max_photos: int) -> bool:
    """Reserve the entire valid batch or reject it without saving photos."""
    guest = lock_guest_quota(guest_id)
    if guest.used_photos + guest.reserved_photos + count > max_photos:
        return False
    GuestQuotaReservation.objects.create(
        pk=batch_id, guest_id=guest_id, pending=count, expires_at=Now() + RESERVATION_LEASE
    )
    return True


def write_used_quota(guest_id, used_photos):
    """Write while holding the guest quota lock."""
    Guest.objects.filter(pk=guest_id).update(
        used_photos=used_photos, quota_revision=F("quota_revision") + 1, updated_at=Now()
    )


@transaction.atomic
def commit_reserved_photo(photo):
    """Turn one pending slot into a photo and a charge, in the same transaction."""
    guest = lock_guest_quota(photo.guest_id)
    updated = GuestQuotaReservation.objects.filter(
        pk=photo.batch_id, guest_id=photo.guest_id, pending__gt=0, expires_at__gt=Now(),
    ).update(pending=F("pending") - 1, expires_at=Now() + RESERVATION_LEASE)
    if not updated:
        raise ReservationExpired
    photo.save()
    write_used_quota(guest.pk, guest.used_photos + 1)


@transaction.atomic
def release_guest_quota(guest_id, batch_id):
    """Close this batch only; failed slots never became charges."""
    lock_guest_quota(guest_id)
    GuestQuotaReservation.objects.filter(pk=batch_id, guest_id=guest_id).delete()
