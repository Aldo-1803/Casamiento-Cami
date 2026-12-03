from django.contrib.auth import get_user_model
from django.urls import reverse

from album.models import AlbumConfig, Photo
from album.tests.base import BaseAlbumTestCase


class AdminReviewTests(BaseAlbumTestCase):
    def setUp(self):
        super().setUp()
        self.admin_user = get_user_model().objects.create_superuser(
            username="admin",
            email="admin@example.com",
            password="clave-segura",
        )
        self.client.force_login(self.admin_user)
        response = self.upload(self.table1, [self.jpeg_file("para-revisar.jpg")])
        self.photo = Photo.objects.get(pk=response.json()["saved"][0]["id"])

    def run_photo_action(self, action):
        return self.client.post(
            reverse("admin:album_photo_changelist"),
            {"action": action, "_selected_action": [str(self.photo.pk)]},
            follow=True,
        )

    def run_config_action(self, action):
        return self.client.post(
            reverse("admin:album_albumconfig_changelist"),
            {"action": action, "_selected_action": [str(self.config.pk)]},
            follow=True,
        )

    def test_approving_does_not_publish(self):
        self.run_photo_action("approve_photos")
        self.photo.refresh_from_db()
        self.assertEqual(self.photo.status, Photo.Status.APPROVED)
        self.assertEqual(self.photo.reviewed_by, self.admin_user)
        self.assertIsNotNone(self.photo.reviewed_at)
        self.assertFalse(AlbumConfig.load().is_published)

    def test_rejecting_photo(self):
        self.run_photo_action("reject_photos")
        self.photo.refresh_from_db()
        self.assertEqual(self.photo.status, Photo.Status.REJECTED)
        self.assertEqual(self.photo.reviewed_by, self.admin_user)

    def test_photo_add_is_disabled_in_admin(self):
        response = self.client.get(reverse("admin:album_photo_add"))
        self.assertEqual(response.status_code, 403)

    def test_approving_from_change_form_clears_previous_rejection_reason(self):
        self.photo.status = Photo.Status.REJECTED
        self.photo.rejection_reason = "Motivo anterior"
        self.photo.save(update_fields=["status", "rejection_reason"])

        response = self.client.post(
            reverse("admin:album_photo_change", args=[self.photo.pk]),
            {"status": Photo.Status.APPROVED, "rejection_reason": "Motivo anterior"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.photo.refresh_from_db()
        self.assertEqual(self.photo.status, Photo.Status.APPROVED)
        self.assertEqual(self.photo.rejection_reason, "")
        self.assertEqual(self.photo.reviewed_by, self.admin_user)

    def test_publishing_does_not_approve_pending_photos(self):
        self.run_config_action("publicar_album")
        self.photo.refresh_from_db()
        self.assertEqual(self.photo.status, Photo.Status.PENDING)
        self.assertTrue(AlbumConfig.load().is_published)

    def test_publish_unpublish_and_uploads_actions_are_independent(self):
        self.run_config_action("publicar_album")
        self.assertTrue(AlbumConfig.load().is_published)
        self.assertTrue(AlbumConfig.load().uploads_enabled)

        self.run_config_action("cerrar_subidas")
        config = AlbumConfig.load()
        self.assertTrue(config.is_published)
        self.assertFalse(config.uploads_enabled)

        self.run_config_action("despublicar_album")
        config = AlbumConfig.load()
        self.assertFalse(config.is_published)
        self.assertFalse(config.uploads_enabled)

        self.run_config_action("abrir_subidas")
        config = AlbumConfig.load()
        self.assertFalse(config.is_published)
        self.assertTrue(config.uploads_enabled)

    def test_max_photos_is_editable_from_admin(self):
        response = self.client.post(
            reverse("admin:album_albumconfig_change", args=[self.config.pk]),
            {
                "title": "Álbum de prueba",
                "max_photos_per_submission": "3",
                "uploads_enabled": "on",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(AlbumConfig.load().max_photos_per_submission, 3)

    def test_guest_admin_lists_quota_usage_read_only(self):
        response = self.client.get(reverse("admin:album_guest_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Fotos guardadas")
        self.assertContains(response, "1")

    def test_admin_labels_maximum_as_total_per_guest(self):
        response = self.client.get(
            reverse("admin:album_albumconfig_change", args=[self.config.pk])
        )
        self.assertContains(response, "Máximo total de fotos por invitado")
        self.assertNotContains(response, "Máximo de fotos por envío")

    def test_admin_can_lower_maximum_below_photos_already_uploaded(self):
        self.upload(self.table1, [self.jpeg_file("segunda.jpg")])
        self.assertEqual(Photo.objects.count(), 2)

        response = self.client.post(
            reverse("admin:album_albumconfig_change", args=[self.config.pk]),
            {
                "title": "Álbum de prueba",
                "max_photos_per_submission": "1",
                "uploads_enabled": "on",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(AlbumConfig.load().max_photos_per_submission, 1)
        self.assertEqual(Photo.objects.count(), 2)

        blocked = self.upload(self.table1, [self.jpeg_file("nueva.jpg")])
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()["code"], "quota_exceeded")

    def test_admin_change_page_does_not_link_original_file(self):
        response = self.client.get(
            reverse("admin:album_photo_change", args=[self.photo.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Vista previa")
        self.assertNotContains(response, self.photo.original.name)
