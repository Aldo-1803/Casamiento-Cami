from unittest.mock import patch

from django.core.files.storage import storages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from album.models import AlbumConfig, Photo
from album.tests.base import BaseAlbumTestCase


class DefaultConfigTests(TestCase):
    def test_default_limit_is_five_without_overriding_it(self):
        self.assertEqual(AlbumConfig.load().max_photos_per_submission, 5)


class UploadQuotaTests(BaseAlbumTestCase):
    def test_initial_quota_is_five_and_accepts_five_pending_photos(self):
        self.assertEqual(self.config.max_photos_per_submission, 5)
        response = self.upload(self.table1, [self.jpeg_file(f"foto-{i}.jpg") for i in range(5)])
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["saved_count"], 5)
        self.assertEqual(Photo.objects.filter(table=self.table1).count(), 5)
        self.assertTrue(
            Photo.objects.filter(table=self.table1, status=Photo.Status.PENDING).count() == 5
        )
        for photo in Photo.objects.filter(table=self.table1):
            self.assert_private_files_exist(photo)

    def test_six_photos_are_rejected_as_a_whole(self):
        response = self.upload(self.table1, [self.jpeg_file(f"foto-{i}.jpg") for i in range(6)])
        self.assertEqual(response.status_code, 409)
        payload = response.json()
        self.assertEqual(payload["code"], "quota_exceeded")
        self.assertIn("5", payload["error"])
        self.assertIn("6", payload["error"])
        self.assertEqual(Photo.objects.count(), 0)

    def test_changing_limit_to_three_is_enforced_by_server(self):
        self.config.max_photos_per_submission = 3
        self.config.save()

        response = self.upload(self.table1, [self.jpeg_file(f"foto-{i}.jpg") for i in range(4)])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(Photo.objects.count(), 0)

        response = self.upload(self.table1, [self.jpeg_file(f"ok-{i}.jpg") for i in range(3)])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["saved_count"], 3)
        self.assertEqual(Photo.objects.count(), 3)

    def test_form_shows_remaining_and_total_quota(self):
        self.config.max_photos_per_submission = 3
        self.config.save()
        response = self.client.get(reverse("album:table_detail", args=[self.table1.token]))
        self.assertContains(response, 'data-remaining="3"')
        self.assertContains(response, 'data-max="3"')
        self.assertContains(response, 'class="js-remaining">3</strong>')
        self.assertContains(response, 'class="js-max">3</strong>')

    def test_form_keeps_a_native_gallery_picker_and_a_separate_camera_input(self):
        response = self.client.get(reverse("album:table_detail", args=[self.table1.token]))
        self.assertContains(response, 'enctype="multipart/form-data"')
        self.assertContains(response, '<input type="file" id="photos" name="photos" accept="image/*" multiple>', html=True)
        self.assertContains(response, '<input type="file" id="camera-photo" accept="image/*" capture="environment" hidden>', html=True)

    def test_multiple_batches_are_allowed_while_quota_remains(self):
        self.config.max_photos_per_submission = 10
        self.config.save()
        for batch in range(2):
            response = self.upload(
                self.table1,
                [self.jpeg_file(f"lote-{batch}-{i}.jpg") for i in range(5)],
            )
            self.assertEqual(response.status_code, 200)
        self.assertEqual(Photo.objects.count(), 10)


class MixedBatchTests(BaseAlbumTestCase):
    def test_valid_files_are_saved_and_invalid_files_are_reported(self):
        files = [
            self.jpeg_file("valida.jpg"),
            SimpleUploadedFile("rota.jpg", b"esto no es una imagen", content_type="image/jpeg"),
            self.png_file("valida.png"),
        ]
        response = self.upload(self.table1, files)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["saved_count"], 2)
        self.assertEqual(payload["failed_count"], 1)
        self.assertEqual([item["index"] for item in payload["saved"]], [0, 2])
        self.assertEqual(payload["failed"][0]["index"], 1)
        self.assertEqual(Photo.objects.count(), 2)
        self.assertIn("rota.jpg", payload["failed"][0]["name"])
        self.assertTrue(payload["failed"][0]["error"])

    def test_non_json_response_renders_per_file_results(self):
        files = [
            self.jpeg_file("valida.jpg"),
            SimpleUploadedFile("rota.jpg", b"no es imagen", content_type="image/jpeg"),
        ]
        response = self.upload(self.table1, files, json_response=False, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Resultado del envío")
        self.assertContains(response, "valida.jpg")
        self.assertContains(response, "rota.jpg")
        self.assertContains(response, "no se pudo guardar")
        self.assertContains(response, "elegilas de nuevo desde el selector")
        self.assertEqual(Photo.objects.count(), 1)


class UploadStateTests(BaseAlbumTestCase):
    def test_uploads_can_be_closed_independently_of_gallery(self):
        self.close_uploads()
        response = self.client.get(reverse("album:table_detail", args=[self.table1.token]))
        self.assertNotContains(response, 'id="upload-form"')
        self.assertContains(response, "Las subidas están cerradas")

        response = self.upload(self.table1, [self.jpeg_file()])
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "uploads_closed")
        self.assertEqual(Photo.objects.count(), 0)

    def test_closed_uploads_with_published_gallery_still_shows_gallery(self):
        photo = self.upload(self.table1, [self.jpeg_file()]).json()["saved"][0]
        photo_obj = Photo.objects.get(pk=photo["id"])
        self.approve(photo_obj)
        self.publish()
        self.close_uploads()

        response = self.client.get(reverse("album:table_detail", args=[self.table1.token]))
        self.assertContains(response, "Galería compartida")
        self.assertContains(response, reverse("album:photo_thumb", args=[photo_obj.pk]))
        self.assertNotContains(response, 'id="upload-form"')

    def test_empty_submission_is_rejected(self):
        response = self.upload(self.table1, [])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "no_files")
        self.assertEqual(Photo.objects.count(), 0)

    def test_csrf_is_required_for_upload(self):
        client = Client(enforce_csrf_checks=True)
        response = client.post(
            reverse("album:upload_photos", args=[self.table1.token]),
            {"photos": [self.jpeg_file()]},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Photo.objects.count(), 0)

    def test_private_storage_does_not_generate_public_urls(self):
        with self.assertRaises(ValueError):
            storages["private"].url("originals/mesa-1/lote/foto.jpg")

    def test_media_url_is_not_routed(self):
        self.assertEqual(self.client.get("/media/originals/x.jpg").status_code, 404)

    @override_settings(DEBUG=False)
    def test_home_does_not_publish_table_tokens_in_production(self):
        response = self.client.get(reverse("album:home"))
        self.assertNotContains(response, str(self.table1.token))
        self.assertNotContains(response, str(self.table2.token))
        self.assertContains(response, "QR de tu mesa")


class GalleryAccessTests(BaseAlbumTestCase):
    def setUp(self):
        super().setUp()
        response = self.upload(self.table1, [self.jpeg_file("aprobada.jpg")])
        self.photo = Photo.objects.get(pk=response.json()["saved"][0]["id"])
        self.approve(self.photo)

    def test_approved_photo_is_404_while_gallery_is_closed(self):
        self.assertEqual(self.client.get(reverse("album:photo_display", args=[self.photo.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("album:photo_thumb", args=[self.photo.pk])).status_code, 404)

        response = self.client.get(reverse("album:table_detail", args=[self.table1.token]))
        self.assertContains(response, "La galería está cerrada")
        self.assertNotContains(response, reverse("album:photo_thumb", args=[self.photo.pk]))

    def test_approved_photo_is_visible_after_publish(self):
        self.publish()
        display = self.client.get(reverse("album:photo_display", args=[self.photo.pk]))
        thumb = self.client.get(reverse("album:photo_thumb", args=[self.photo.pk]))
        self.assertEqual(display.status_code, 200)
        self.assertEqual(display["Content-Type"], "image/jpeg")
        self.assertEqual(display["Cache-Control"], "private, no-store")
        self.assertEqual(thumb.status_code, 200)
        self.assertEqual(thumb["Content-Type"], "image/jpeg")

    def test_inactive_table_photos_are_hidden_from_gallery_and_direct_urls(self):
        second = self.upload(self.table2, [self.jpeg_file("mesa-2.jpg")])
        second_photo = Photo.objects.get(pk=second.json()["saved"][0]["id"])
        self.approve(second_photo)
        self.publish()
        self.table2.is_active = False
        self.table2.save(update_fields=["is_active"])

        response = self.client.get(reverse("album:gallery", args=[self.table1.token]))
        self.assertNotContains(response, reverse("album:photo_thumb", args=[second_photo.pk]))
        self.assertEqual(
            self.client.get(reverse("album:photo_display", args=[second_photo.pk])).status_code,
            404,
        )
        public = self.client.get(reverse("album:public_gallery"))
        self.assertNotContains(public, reverse("album:photo_thumb", args=[second_photo.pk]))

    def test_pending_and_rejected_photos_stay_404_when_published(self):
        pending = self.upload(self.table1, [self.jpeg_file("pendiente.jpg")])
        pending_photo = Photo.objects.get(pk=pending.json()["saved"][0]["id"])
        rejected = self.upload(self.table1, [self.jpeg_file("rechazada.jpg")])
        rejected_photo = Photo.objects.get(pk=rejected.json()["saved"][0]["id"])
        rejected_photo.status = Photo.Status.REJECTED
        rejected_photo.save(update_fields=["status"])

        self.publish()
        public = self.client.get(reverse("album:public_gallery"))
        for photo in (pending_photo, rejected_photo):
            self.assertNotContains(public, reverse("album:photo_thumb", args=[photo.pk]))
            self.assertEqual(
                self.client.get(reverse("album:photo_display", args=[photo.pk])).status_code,
                404,
            )
            self.assertEqual(
                self.client.get(reverse("album:photo_thumb", args=[photo.pk])).status_code,
                404,
            )

    def test_unpublishing_hides_approved_photos_again(self):
        self.publish()
        self.assertEqual(
            self.client.get(reverse("album:photo_display", args=[self.photo.pk])).status_code,
            200,
        )
        self.config.is_published = False
        self.config.save()
        self.assertEqual(
            self.client.get(reverse("album:photo_display", args=[self.photo.pk])).status_code,
            404,
        )

    def test_gallery_is_shared_between_tables(self):
        second = self.upload(self.table2, [self.jpeg_file("mesa-2.jpg")])
        second_photo = Photo.objects.get(pk=second.json()["saved"][0]["id"])
        self.approve(second_photo)
        self.publish()

        response = self.client.get(reverse("album:gallery", args=[self.table1.token]))
        self.assertContains(response, reverse("album:photo_thumb", args=[self.photo.pk]))
        self.assertContains(response, reverse("album:photo_thumb", args=[second_photo.pk]))
        self.assertContains(response, "Mesa 1")
        self.assertContains(response, "Mesa 2")

    def test_gallery_closed_page_does_not_list_photos(self):
        response = self.client.get(reverse("album:gallery", args=[self.table1.token]))
        self.assertContains(response, "Todavía no está abierta")
        self.assertNotContains(response, reverse("album:photo_thumb", args=[self.photo.pk]))

    def test_gallery_from_portada_respects_publication_without_requiring_a_qr(self):
        gallery_url = reverse("album:public_gallery")
        thumb_url = reverse("album:photo_thumb", args=[self.photo.pk])
        visitor = Client()

        for published in (False, True, False):
            with self.subTest(published=published):
                self.config.is_published = published
                self.config.save()
                response = visitor.get(gallery_url)
                self.assertContains(response, thumb_url, count=int(published))
                self.assertContains(
                    response,
                    "El álbum estará disponible después del casamiento.",
                    count=int(not published),
                )
                self.assertContains(response, f'href="{reverse("album:home")}">Volver a la portada</a>')
                self.assertNotContains(response, str(self.table1.token))
                self.assertIn("no-store", response["Cache-Control"])

    @patch("album.views.GALLERY_PAGE_SIZE", 1)
    def test_public_gallery_pagination_stays_on_the_public_route(self):
        upload = self.upload(self.table2, [self.jpeg_file("mesa-2.jpg")])
        second_photo = self.approve(Photo.objects.get(pk=upload.json()["saved"][0]["id"]))
        self.publish()
        gallery_url = reverse("album:public_gallery")

        first_page = self.client.get(gallery_url)
        self.assertContains(first_page, f'href="{gallery_url}?page=2"')
        self.assertContains(first_page, reverse("album:photo_thumb", args=[second_photo.pk]))
        second_page = self.client.get(gallery_url, {"page": 2})
        self.assertContains(second_page, f'href="{gallery_url}?page=1"')
        self.assertContains(second_page, reverse("album:photo_thumb", args=[self.photo.pk]))

    def test_staff_can_preview_pending_photo(self):
        pending = self.upload(self.table1, [self.jpeg_file("pendiente-staff.jpg")])
        pending_photo = Photo.objects.get(pk=pending.json()["saved"][0]["id"])
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.create_user(
            username="staff", password="clave-segura", is_staff=True
        )
        self.client.force_login(user)
        response = self.client.get(reverse("album:photo_display", args=[pending_photo.pk]))
        self.assertEqual(response.status_code, 200)

    def test_original_is_not_exposed_by_a_url(self):
        # There is deliberately no original-serving route.
        self.assertEqual(
            self.client.get(f"/foto/{self.photo.pk}/original/").status_code,
            404,
        )
        self.assert_private_files_exist(self.photo)
