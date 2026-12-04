from contextlib import closing
from io import BytesIO
from urllib.parse import urlsplit
from uuid import UUID

import qrcode
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image, ImageOps

from album.models import AlbumConfig, Photo, Table
from album.tests.base import BaseAlbumTestCase


@override_settings(GUEST_SITE_ORIGIN="https://casamiento-cami.onrender.com")
class AdminTableLinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin_user = get_user_model().objects.create_superuser(username="admin")
        cls.table = Table.objects.create(
            number=1,
            mission="Misión original",
            token=UUID("92db7397-8bbe-4ce9-8061-7cd13eb0813a"),
        )
        cls.other_table = Table.objects.create(number=2, mission="Otra misión")

    def setUp(self):
        self.client.force_login(self.admin_user)

    def change_url(self, table):
        return reverse("admin:album_table_change", args=[table.pk])

    def qr_url(self, table):
        return reverse("admin:album_table_download_qr", args=[table.pk])

    def guest_url(self, table):
        return f"https://casamiento-cami.onrender.com/m/{table.token}/"

    def assert_guest_actions(self, response, table):
        self.assertContains(response, f'<div class="table-guest-url">{self.guest_url(table)}</div>')
        self.assertContains(response, f'href="{self.guest_url(table)}"')
        self.assertContains(response, f'<a href="{self.qr_url(table)}">Descargar QR</a>')
        self.assertContains(response, ">Abrir</a>")
        self.assertContains(response, ">Copiar enlace</button>")

    def test_list_and_edit_show_guest_urls_and_actions(self):
        listing = self.client.get(reverse("admin:album_table_changelist"))
        self.assertContains(listing, "Enlace de invitados")
        self.assertNotContains(listing, ">Token<")
        for table in (self.table, self.other_table):
            self.assert_guest_actions(listing, table)
            self.assert_guest_actions(self.client.get(self.change_url(table)), table)

    @override_settings(GUEST_SITE_ORIGIN="", ALLOWED_HOSTS=["localhost"])
    def test_local_link_uses_current_origin(self):
        response = self.client.get(self.change_url(self.table), HTTP_HOST="localhost:8000")
        self.assertContains(response, f"http://localhost:8000/m/{self.table.token}/")

    def test_new_table_gets_guest_actions_only_after_saving(self):
        add_url = reverse("admin:album_table_add")
        response = self.client.get(add_url)
        self.assertContains(response, "Guardá la mesa para obtener su enlace y QR")
        self.assertNotContains(response, "Copiar enlace")
        self.assertNotContains(response, "Descargar QR")

        response = self.client.post(
            add_url,
            {"number": 9, "mission": "Nueva misión", "is_active": "on", "_continue": "1"},
            follow=True,
        )
        self.assert_guest_actions(response, Table.objects.get(number=9))

    def test_editing_number_and_mission_keeps_existing_url(self):
        token = self.table.token
        response = self.client.post(
            self.change_url(self.table),
            {
                "number": 12,
                "mission": "Misión editada",
                "is_active": "on",
                "token": self.other_table.token,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.table.refresh_from_db()
        self.assertEqual(self.table.token, token)
        self.assertEqual(self.table.number, 12)
        self.assertContains(Client().get(self.table.get_absolute_url()), "Misión editada")
        self.assert_guest_actions(self.client.get(self.change_url(self.table)), self.table)
        with closing(self.client.get(self.qr_url(self.table))) as response:
            self.assertEqual(response["Content-Disposition"], 'attachment; filename="mesa-12.png"')

    def test_configured_maximum_applies_to_new_numbers_and_can_be_cleared(self):
        config_url = reverse("admin:album_albumconfig_change", args=[AlbumConfig.load().pk])
        config_data = {"title": "Álbum de prueba", "max_photos_per_submission": 5}
        self.assertContains(self.client.get(config_url), "Número máximo de mesa")
        self.assertEqual(self.client.post(config_url, {**config_data, "max_table_number": 12}).status_code, 302)

        add_url = reverse("admin:album_table_add")
        data = {"number": 13, "mission": "Nueva misión", "is_active": "on"}
        for url in (add_url, self.change_url(self.table)):
            response = self.client.post(url, data)
            self.assertContains(response, "El número máximo de mesa configurado es 12.")
        self.assertFalse(Table.objects.filter(number=13).exists())
        self.assertEqual(self.client.post(add_url, {**data, "number": 12}).status_code, 302)

        self.assertEqual(self.client.post(config_url, {**config_data, "max_table_number": ""}).status_code, 302)
        self.assertEqual(self.client.post(add_url, data).status_code, 302)
        self.assertTrue(Table.objects.filter(number=13).exists())

    def test_lower_maximum_keeps_existing_tables_editable_with_same_qr(self):
        config = AlbumConfig.load()
        config.max_table_number = 1
        config.save(update_fields=["max_table_number"])

        table = self.other_table
        token = table.token
        response = self.client.post(
            self.change_url(table), {"number": 2, "mission": "Misión actualizada", "is_active": "on"}
        )
        self.assertEqual(response.status_code, 302)
        table.refresh_from_db()
        self.assertEqual(table.token, token)
        self.assertEqual(table.number, 2)
        self.assertContains(Client().get(table.get_absolute_url()), "Misión actualizada")
        with closing(self.client.get(self.qr_url(table))) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Disposition"], 'attachment; filename="mesa-02.png"')

    def test_png_uses_each_existing_tables_guest_url_with_white_margin(self):
        for table in (self.table, self.other_table):
            with self.subTest(table=table.number):
                with closing(self.client.get(self.qr_url(table))) as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response["Content-Type"], "image/png")
                    self.assertEqual(
                        response["Content-Disposition"], f'attachment; filename="mesa-{table.number:02d}.png"'
                    )
                    self.assertIn("no-store", response["Cache-Control"])
                    png = BytesIO(b"".join(response.streaming_content))

                with Image.open(png) as image:
                    self.assertEqual(image.format, "PNG")
                    actual = image.convert("L")
                    expected = qrcode.make(self.guest_url(table), box_size=12, border=4).get_image().convert("L")
                    self.assertEqual(actual.size, expected.size)
                    self.assertEqual(actual.tobytes(), expected.tobytes())
                    self.assertEqual(
                        ImageOps.invert(actual).getbbox(), (48, 48, image.width - 48, image.height - 48)
                    )
                self.assertContains(Client().get(urlsplit(self.guest_url(table)).path), table.mission)

    def test_qr_download_requires_table_permission(self):
        url = self.qr_url(self.table)
        guest_client = Client()
        self.assertEqual(guest_client.get(url).status_code, 302)
        staff = get_user_model().objects.create_user(username="staff", is_staff=True)
        guest_client.force_login(staff)
        self.assertEqual(guest_client.get(url).status_code, 403)
        staff.user_permissions.add(
            Permission.objects.get(content_type__app_label="album", codename="view_table")
        )
        with closing(guest_client.get(url)) as response:
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:album_table_download_qr", args=[999])).status_code, 404)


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
