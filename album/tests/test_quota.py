from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from album.models import Guest, Photo
from album.services.quota import release_guest_quota, reserve_guest_quota, with_reserved_quota
from album.tests.base import BaseAlbumTestCase


class GuestQuotaTests(BaseAlbumTestCase):
    def set_max(self, value):
        self.config.max_photos_per_submission = value
        self.config.save()

    def test_quota_is_shared_by_all_tables_in_the_same_browser(self):
        self.set_max(2)
        response = self.client.get(reverse("album:table_detail", args=[self.table1.token]))
        cookie = response.cookies[settings.GUEST_COOKIE_NAME]
        self.assertEqual(cookie["path"], "/")
        self.assertEqual(int(cookie["max-age"]), settings.GUEST_COOKIE_MAX_AGE)
        guest_cookie = cookie.value

        first = self.upload(self.table1, [self.jpeg_file("primera.jpg")]).json()
        self.assertEqual(first["saved_count"], 1)
        self.assertEqual(first["used_photos"], 1)
        self.assertEqual(first["remaining"], 1)
        photo = Photo.objects.get()
        self.assertEqual(str(photo.guest_id), guest_cookie)

        # Reload and open another table's QR in the same browser.
        reload = self.client.get(reverse("album:table_detail", args=[self.table1.token]))
        self.assertContains(reload, 'data-remaining="1"')
        other_table = self.client.get(reverse("album:table_detail", args=[self.table2.token]))
        self.assertContains(other_table, 'data-remaining="1"')
        self.assertEqual(
            self.client.cookies[settings.GUEST_COOKIE_NAME].value,
            guest_cookie,
        )

        second = self.upload(self.table2, [self.jpeg_file("segunda.jpg")]).json()
        self.assertEqual(second["saved_count"], 1)
        self.assertEqual(second["used_photos"], 2)
        self.assertEqual(second["remaining"], 0)
        self.assertEqual(Photo.objects.count(), 2)

        third = self.upload(self.table1, [self.jpeg_file("tercera.jpg")])
        self.assertEqual(third.status_code, 409)
        self.assertEqual(third.json()["code"], "quota_exceeded")
        self.assertEqual(third.json()["saved_count"], 0)
        self.assertIn("cupo", third.json()["error"].lower())
        self.assertEqual(Photo.objects.count(), 2)
        self.assertEqual(Guest.objects.get().used_photos, 2)

    def test_another_browser_starts_with_its_own_quota(self):
        self.set_max(2)
        self.client.get(reverse("album:table_detail", args=[self.table1.token]))
        first = self.upload(self.table1, [self.jpeg_file("navegador-a-1.jpg")])
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["used_photos"], 1)

        other_browser = Client()
        other_browser.get(reverse("album:table_detail", args=[self.table2.token]))
        second = self.upload(
            self.table2,
            [self.jpeg_file("navegador-b-1.jpg")],
            client=other_browser,
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["used_photos"], 1)
        self.assertEqual(second.json()["remaining"], 1)
        self.assertEqual(Guest.objects.count(), 2)
        self.assertEqual(Photo.objects.count(), 2)

    def test_failed_files_do_not_consume_quota(self):
        self.set_max(2)
        broken = SimpleUploadedFile("rota.jpg", b"no es una imagen", content_type="image/jpeg")

        first = self.upload(
            self.table1,
            [self.jpeg_file("valida.jpg"), broken],
        ).json()
        self.assertEqual(first["saved_count"], 1)
        self.assertEqual(first["failed_count"], 1)
        self.assertEqual(first["used_photos"], 1)
        self.assertEqual(first["remaining"], 1)

        second = self.upload(
            self.table1,
            [SimpleUploadedFile("otra-rota.jpg", b"tampoco", content_type="image/jpeg")],
        ).json()
        self.assertEqual(second["saved_count"], 0)
        self.assertEqual(second["failed_count"], 1)
        self.assertEqual(second["used_photos"], 1)
        self.assertEqual(second["remaining"], 1)

        third = self.upload(self.table1, [self.jpeg_file("completa.jpg")]).json()
        self.assertEqual(third["saved_count"], 1)
        self.assertEqual(third["used_photos"], 2)
        self.assertEqual(third["remaining"], 0)

        rejected = self.upload(self.table1, [self.jpeg_file("extra.jpg")])
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(Photo.objects.count(), 2)

    def test_storage_failure_releases_the_reserved_quota(self):
        self.set_max(2)
        with (
            patch("album.views.save_photo", side_effect=OSError("storage unavailable")),
            self.assertLogs("album.views", level="ERROR"),
        ):
            response = self.upload(self.table1, [self.jpeg_file("falla.jpg")])

        payload = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload["saved_count"], 0)
        self.assertEqual(payload["failed_count"], 1)
        self.assertEqual(payload["used_photos"], 0)
        self.assertEqual(payload["remaining"], 2)
        self.assertEqual(Guest.objects.get().used_photos, 0)

        allowed = self.upload(
            self.table1,
            [self.jpeg_file("ok-1.jpg"), self.jpeg_file("ok-2.jpg")],
        ).json()
        self.assertEqual(allowed["saved_count"], 2)
        self.assertEqual(allowed["used_photos"], 2)

    def test_moderation_does_not_return_quota(self):
        self.set_max(2)
        uploaded = self.upload(
            self.table1,
            [self.jpeg_file("una.jpg"), self.jpeg_file("dos.jpg")],
        ).json()
        self.assertEqual(uploaded["used_photos"], 2)

        Photo.objects.update(status=Photo.Status.REJECTED)
        guest = Guest.objects.get()
        guest.refresh_from_db()
        self.assertEqual(guest.used_photos, 2)

        page = self.client.get(reverse("album:table_detail", args=[self.table1.token]))
        self.assertContains(page, 'class="js-remaining">0</strong>')
        self.assertNotContains(page, 'id="upload-form"')
        response = self.upload(self.table1, [self.jpeg_file("tres.jpg")])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "quota_exceeded")

    def test_admin_can_lower_max_below_used_without_deleting_photos(self):
        self.set_max(3)
        uploaded = self.upload(
            self.table1,
            [self.jpeg_file(f"foto-{i}.jpg") for i in range(3)],
        ).json()
        self.assertEqual(uploaded["used_photos"], 3)
        self.assertEqual(Photo.objects.count(), 3)

        self.set_max(1)
        self.assertEqual(Photo.objects.count(), 3)
        page = self.client.get(reverse("album:table_detail", args=[self.table1.token]))
        self.assertContains(page, "El máximo total se ajustó a 1")
        self.assertNotContains(page, 'id="upload-form"')

        blocked = self.upload(self.table1, [self.jpeg_file("nueva.jpg")])
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()["code"], "quota_exceeded")
        self.assertIn("3", blocked.json()["error"])
        self.assertEqual(Photo.objects.count(), 3)

        self.set_max(5)
        page = self.client.get(reverse("album:table_detail", args=[self.table1.token]))
        self.assertContains(page, 'data-remaining="2"')
        allowed = self.upload(
            self.table1,
            [self.jpeg_file("cuarta.jpg"), self.jpeg_file("quinta.jpg")],
        ).json()
        self.assertEqual(allowed["saved_count"], 2)
        self.assertEqual(allowed["used_photos"], 5)
        self.assertEqual(allowed["remaining"], 0)
        self.assertEqual(Photo.objects.count(), 5)

    def test_non_json_last_upload_still_shows_the_saved_result(self):
        self.set_max(1)
        response = self.upload(
            self.table1,
            [self.jpeg_file("unica.jpg")],
            json_response=False,
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "guardada y pendiente de revisión")
        self.assertContains(response, "unica.jpg")
        self.assertContains(response, "Ya no te quedan fotos disponibles")
        self.assertContains(response, "Volver al inicio")
        self.assertNotContains(response, 'id="upload-form"')
        self.assertEqual(Photo.objects.count(), 1)

    def test_quota_reservation_is_atomic_and_releases_failed_slots(self):
        guest = Guest.objects.create()
        first, second, third = uuid4(), uuid4(), uuid4()
        self.assertTrue(reserve_guest_quota(guest.pk, first, 1, 2))
        self.assertTrue(reserve_guest_quota(guest.pk, second, 1, 2))
        self.assertFalse(reserve_guest_quota(guest.pk, third, 1, 2))

        snapshot = with_reserved_quota().get(pk=guest.pk)
        self.assertEqual((snapshot.used_photos, snapshot.reserved_photos), (0, 2))
        release_guest_quota(guest.pk, first)
        release_guest_quota(guest.pk, first)  # Cannot release another batch's slot.
        snapshot = with_reserved_quota().get(pk=guest.pk)
        self.assertEqual((snapshot.used_photos, snapshot.reserved_photos), (0, 1))
        self.assertTrue(reserve_guest_quota(guest.pk, third, 1, 2))

    def test_reserving_more_than_the_maximum_does_not_change_the_counter(self):
        guest = Guest.objects.create()
        self.assertFalse(reserve_guest_quota(guest.pk, uuid4(), 3, 2))
        snapshot = with_reserved_quota().get(pk=guest.pk)
        self.assertEqual((snapshot.used_photos, snapshot.reserved_photos), (0, 0))
