from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from album.models import AlbumConfig, Guest, GuestQuotaReservation, Photo, Table
from album.services.images import save_photo
from album.services.quota import ReservationExpired, reserve_guest_quota, with_reserved_quota
from album.tests.base import BaseAlbumTestCase, make_image_bytes


class GuestAdminAdjustmentTests(BaseAlbumTestCase):
    def setUp(self):
        super().setUp()
        self.operator = get_user_model().objects.create_superuser(username="operador")
        self.admin = Client()
        self.admin.force_login(self.operator)

    def test_reset_at_limit_allows_five_more_and_keeps_old_photos_in_admin(self):
        first = self.upload(self.table1, [self.jpeg_file(f"anterior-{i}.jpg") for i in range(5)]).json()
        self.assertEqual(first["saved_count"], 5)
        cookie = self.client.cookies[settings.GUEST_COOKIE_NAME].value
        guest = Guest.objects.get(pk=cookie)
        other_guest = Guest.objects.create(used_photos=3)
        blocked = self.upload(self.table2, [self.jpeg_file("sexta.jpg")])
        self.assertEqual(blocked.status_code, 409)

        Photo.objects.filter(pk=first["saved"][0]["id"]).update(status=Photo.Status.APPROVED)
        Photo.objects.filter(pk=first["saved"][1]["id"]).update(status=Photo.Status.REJECTED)
        old_photos = dict(guest.photos.values_list("pk", "status"))
        page = self.admin.get(reverse("admin:album_guest_changelist"))
        url = reverse("admin:album_guest_reset_quota", args=[guest.pk])
        self.assertContains(page, f'<a href="{url}">Reiniciar cupo</a>')
        preview = self.admin.get(url)
        self.assertContains(preview, "Disponible después de confirmar")
        self.assertEqual(preview.context["original"].used_photos, 5)
        self.assertEqual(preview.context["available_after_reset"], 5)
        guest.refresh_from_db()
        self.assertEqual(guest.used_photos, 5)
        self.assertFalse(LogEntry.objects.exists())

        snapshot = preview.context["form"]["snapshot"].value()
        self.assertEqual(self.admin.post(url, {"snapshot": snapshot, "reason": "Pedido de los novios"}).status_code, 302)
        guest.refresh_from_db()
        other_guest.refresh_from_db()
        self.assertEqual((guest.used_photos, other_guest.used_photos), (0, 3))
        self.assertEqual(dict(guest.photos.values_list("pk", "status")), old_photos)

        second = self.upload(self.table2, [self.jpeg_file(f"nueva-{i}.jpg") for i in range(5)]).json()
        self.assertEqual((second["saved_count"], second["used_photos"], second["remaining"]), (5, 5, 0))
        self.assertEqual(self.client.cookies[settings.GUEST_COOKIE_NAME].value, cookie)
        self.assertEqual(guest.photos.count(), 10)
        self.assertEqual(self.admin.post(url, {"snapshot": snapshot}).status_code, 409)

        guest_detail = self.admin.get(reverse("admin:album_guest_change", args=[guest.pk]))
        self.assertContains(guest_detail, "Ver fotos del invitado")
        photos = self.admin.get(guest_detail.context["photos_url"])
        for i in range(5):
            self.assertContains(photos, f"anterior-{i}.jpg")
        self.assertEqual(dict(guest.photos.filter(pk__in=old_photos).values_list("pk", "status")), old_photos)

        entry = LogEntry.objects.get()
        self.assertEqual((entry.object_id, entry.user), (str(guest.pk), self.operator))
        self.assertLessEqual(entry.action_time, timezone.now())
        self.assertIn("cupo usado: 5 → 0", entry.get_change_message())
        self.assertIn("Pedido de los novios", entry.get_change_message())
        history = self.admin.get(reverse("admin:album_guest_history", args=[guest.pk]))
        self.assertContains(history, "operador")
        self.assertContains(history, "cupo usado: 5 → 0")

    def test_refund_returns_only_selected_amount_and_cannot_refund_live_reservations(self):
        guest = Guest.objects.create(used_photos=3)
        batch_id = uuid4()
        self.assertTrue(reserve_guest_quota(guest.pk, batch_id, 2, 5))
        url = reverse("admin:album_guest_refund_quota", args=[guest.pk])
        snapshot = self.admin.get(url).context["form"]["snapshot"].value()
        for amount in ("0", "-1", "1.5", "4"):
            self.assertEqual(self.admin.post(url, {"snapshot": snapshot, "amount": amount}).status_code, 200)
            guest.refresh_from_db()
            self.assertEqual(guest.used_photos, 3)
        self.assertFalse(LogEntry.objects.exists())

        data = {"snapshot": snapshot, "amount": 2, "reason": "Descuento sin foto guardada"}
        self.assertEqual(self.admin.post(url, data).status_code, 302)
        self.assertEqual(self.admin.post(url, data).status_code, 409)
        guest = with_reserved_quota().get(pk=guest.pk)
        self.assertEqual((guest.used_photos, guest.reserved_photos), (1, 2))
        self.assertIn("cupo usado: 3 → 1", LogEntry.objects.get().get_change_message())

    def test_requires_change_permission_and_post_with_csrf_and_confirmation(self):
        guest = Guest.objects.create(used_photos=5)
        url = reverse("admin:album_guest_reset_quota", args=[guest.pk])
        viewer = get_user_model().objects.create_user(username="lector", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(content_type__app_label="album", codename="view_guest"))
        client = Client(enforce_csrf_checks=True)
        client.force_login(viewer)
        self.assertNotContains(client.get(reverse("admin:album_guest_changelist")), "Reiniciar cupo")
        self.assertEqual(client.get(url).status_code, 403)
        csrf = client.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(client.post(url, HTTP_X_CSRFTOKEN=csrf).status_code, 403)

        viewer.user_permissions.add(Permission.objects.get(content_type__app_label="album", codename="change_guest"))
        preview = client.get(url)
        data = {"snapshot": preview.context["form"]["snapshot"].value()}
        self.assertEqual(client.post(url, data).status_code, 403)
        self.assertEqual(client.post(url, {"snapshot": "invalid"}, HTTP_X_CSRFTOKEN=csrf).status_code, 409)
        detail_url = reverse("admin:album_guest_change", args=[guest.pk])
        self.assertEqual(client.post(detail_url, {"used_photos": 0}, HTTP_X_CSRFTOKEN=csrf).status_code, 403)
        guest.refresh_from_db()
        self.assertEqual(guest.used_photos, 5)
        self.assertEqual(client.post(url, data, HTTP_X_CSRFTOKEN=csrf).status_code, 302)
        self.assertEqual(LogEntry.objects.get().user, viewer)

    def test_abandoned_reservation_expires_and_late_commit_cannot_charge_or_save(self):
        guest = Guest.objects.create(used_photos=2)
        batch_id = uuid4()
        self.assertTrue(reserve_guest_quota(guest.pk, batch_id, 3, 5))
        GuestQuotaReservation.objects.filter(pk=batch_id).update(expires_at=timezone.now() - timedelta(seconds=1))

        url = reverse("admin:album_guest_reset_quota", args=[guest.pk])
        preview = self.admin.get(url)
        self.assertContains(preview, "Lugares de reservas vencidas")
        self.assertEqual(preview.context["original"].expired_slots, 3)
        self.assertEqual(preview.context["available"], 3)
        with self.assertRaises(ReservationExpired):
            save_photo(self.table1, self.jpeg_file("tardia.jpg"), batch_id, guest=guest)
        self.assertFalse(Photo.objects.exists())
        self.assertFalse(any(path.is_file() for path in Path(settings.PRIVATE_MEDIA_ROOT).rglob("*")))

        self.client.cookies[settings.GUEST_COOKIE_NAME] = str(guest.pk)
        upload = self.upload(self.table1, [self.jpeg_file(f"ok-{i}.jpg") for i in range(3)]).json()
        self.assertEqual((upload["saved_count"], upload["used_photos"]), (3, 5))

    def test_photo_insert_failure_rolls_back_charge_and_releases_slots(self):
        with patch.object(Photo, "save", side_effect=RuntimeError("insert failed")), self.assertLogs("album.views", "ERROR"):
            payload = self.upload(self.table1, [self.jpeg_file("falla.jpg")]).json()
        self.assertEqual((payload["saved_count"], payload["used_photos"], payload["remaining"]), (0, 0, 5))
        self.assertFalse(GuestQuotaReservation.objects.exists())


class ConcurrentGuestAdjustmentTests(TransactionTestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="guest-quota-")
        self.addCleanup(temp.cleanup)
        self.enterContext(override_settings(PRIVATE_MEDIA_ROOT=temp.name))
        self.table = Table.objects.create(number=1, mission="Una misión")
        AlbumConfig.load()
        self.guest = Guest.objects.create()
        self.admin = Client()
        self.admin.force_login(get_user_model().objects.create_superuser(username="admin"))

    def upload(self, names):
        client = Client()
        client.cookies[settings.GUEST_COOKIE_NAME] = str(self.guest.pk)
        files = [SimpleUploadedFile(name, make_image_bytes(), content_type="image/jpeg") for name in names]
        return client.post(
            reverse("album:upload_photos", args=[self.table.token]), {"photos": files},
            HTTP_ACCEPT="application/json",
        ).json()

    def test_in_flight_batch_charges_success_and_never_refunds_another_batch_after_reset(self):
        self.assertEqual(self.upload([f"anterior-{i}.jpg" for i in range(3)])["saved_count"], 3)
        reserved, resume = Event(), Event()

        def pause_storage(table, uploaded_file, batch_id, **kwargs):
            if uploaded_file.name == "en-curso.jpg":
                reserved.set()
                if not resume.wait(10):
                    raise RuntimeError("waiting for quota reset timed out")
            if uploaded_file.name == "fallida.jpg":
                raise OSError("storage unavailable")
            return save_photo(table, uploaded_file, batch_id, **kwargs)

        def in_flight_upload():
            try:
                return self.upload(["en-curso.jpg", "fallida.jpg"])
            finally:
                connections.close_all()

        with self.assertLogs("album.views", "ERROR"), patch("album.views.save_photo", side_effect=pause_storage):
            with ThreadPoolExecutor(max_workers=1) as pool:
                in_flight = pool.submit(in_flight_upload)
                try:
                    self.assertTrue(reserved.wait(10), "upload never reached storage")
                    url = reverse("admin:album_guest_reset_quota", args=[self.guest.pk])
                    preview = self.admin.get(url)
                    self.assertEqual(preview.context["original"].used_photos, 3)
                    self.assertEqual(preview.context["original"].reserved_photos, 2)
                    self.assertEqual(preview.context["available_after_reset"], 3)
                    snapshot = preview.context["form"]["snapshot"].value()
                    self.assertEqual(self.admin.post(url, {"snapshot": snapshot}).status_code, 302)

                    blocked = self.upload([f"exceso-{i}.jpg" for i in range(4)])
                    self.assertEqual(blocked["code"], "quota_exceeded")
                    newer = self.upload([f"nueva-{i}.jpg" for i in range(3)])
                    self.assertEqual((newer["saved_count"], newer["remaining"]), (3, 0))
                finally:
                    resume.set()
                older = in_flight.result(timeout=15)

        self.assertEqual((older["saved_count"], older["failed_count"], older["used_photos"], older["remaining"]), (1, 1, 4, 1))
        self.assertEqual(self.guest.photos.count(), 7)
        self.assertFalse(GuestQuotaReservation.objects.exists())

    def test_confirmation_reloads_if_an_upload_finishes_first(self):
        url = reverse("admin:album_guest_reset_quota", args=[self.guest.pk])
        preview = self.admin.get(url)
        self.assertEqual(self.upload(["guardada.jpg"])["saved_count"], 1)
        changed = self.admin.post(url, {"snapshot": preview.context["form"]["snapshot"].value()})
        self.assertEqual(changed.status_code, 409)
        self.assertContains(changed, "El estado del cupo cambió", status_code=409)
        self.assertEqual(changed.context["original"].used_photos, 1)
        self.assertFalse(LogEntry.objects.exists())

    def test_partial_refund_does_not_change_a_batch_in_storage(self):
        Guest.objects.filter(pk=self.guest.pk).update(used_photos=4)
        url = reverse("admin:album_guest_refund_quota", args=[self.guest.pk])

        def refund_during_storage(table, uploaded_file, batch_id, **kwargs):
            preview = self.admin.get(url)
            self.assertEqual(preview.context["original"].reserved_photos, 1)
            snapshot = preview.context["form"]["snapshot"].value()
            self.assertEqual(self.admin.post(url, {"snapshot": snapshot, "amount": 2}).status_code, 302)
            return save_photo(table, uploaded_file, batch_id, **kwargs)

        with patch("album.views.save_photo", side_effect=refund_during_storage):
            upload = self.upload(["en-curso.jpg"])
        self.assertEqual((upload["saved_count"], upload["used_photos"], upload["remaining"]), (1, 3, 2))
