from django.urls import reverse

from album.models import Photo
from album.tests.base import BaseAlbumTestCase


class GuestNavigationTests(BaseAlbumTestCase):
    def nav_link(self, url, label):
        return f'<a class="guest-nav-link" href="{url}">{label}</a>'

    def table_url(self, table):
        return reverse("album:table_detail", args=[table.token])

    def gallery_url(self, table):
        return reverse("album:gallery", args=[table.token])

    def test_second_table_header_keeps_home_and_album_with_uploads_closed(self):
        self.publish()
        self.close_uploads()

        response = self.client.get(self.table_url(self.table2))

        self.assertContains(response, self.nav_link(self.table_url(self.table2), "Inicio"))
        self.assertContains(response, self.nav_link(self.gallery_url(self.table2), "Álbum"))
        self.assertNotContains(response, 'id="upload-form"')
        self.assertNotContains(
            response,
            self.nav_link(self.table_url(self.table1), "Inicio"),
        )

    def test_second_table_gallery_returns_home_to_its_own_table(self):
        self.publish()

        response = self.client.get(self.gallery_url(self.table2))

        self.assertContains(response, self.nav_link(self.table_url(self.table2), "Inicio"))
        self.assertContains(response, self.nav_link(self.gallery_url(self.table2), "Álbum"))
        self.assertNotContains(
            response,
            self.nav_link(self.table_url(self.table1), "Inicio"),
        )

    def test_album_link_is_hidden_while_the_gallery_is_closed(self):
        response = self.client.get(self.table_url(self.table2))

        self.assertContains(response, self.nav_link(self.table_url(self.table2), "Inicio"))
        self.assertNotContains(
            response,
            self.nav_link(self.gallery_url(self.table2), "Álbum"),
        )

    def test_closed_gallery_screen_still_has_the_home_link(self):
        response = self.client.get(self.gallery_url(self.table2))

        self.assertContains(response, "Todavía no está abierta")
        self.assertContains(response, self.nav_link(self.table_url(self.table2), "Inicio"))
        self.assertNotContains(
            response,
            self.nav_link(self.gallery_url(self.table2), "Álbum"),
        )

    def test_result_screen_from_second_table_returns_home_and_offers_more(self):
        self.publish()
        self.config.max_photos_per_submission = 2
        self.config.save()

        response = self.upload(
            self.table2,
            [self.jpeg_file("mesa-2.jpg")],
            json_response=False,
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Resultado del envío")
        self.assertContains(response, "mesa-2.jpg")
        self.assertContains(response, "Subir más fotos")
        self.assertNotContains(response, "Volver al inicio")
        self.assertContains(response, self.nav_link(self.table_url(self.table2), "Inicio"))
        self.assertContains(response, self.nav_link(self.gallery_url(self.table2), "Álbum"))

    def test_result_screen_offers_home_when_quota_is_exhausted(self):
        self.config.max_photos_per_submission = 1
        self.config.save()

        response = self.upload(
            self.table2,
            [self.jpeg_file("unica.jpg")],
            json_response=False,
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Resultado del envío")
        self.assertContains(
            response,
            f'<a class="button button-small" href="{self.table_url(self.table2)}">'
            "Volver al inicio</a>",
        )
        self.assertNotContains(response, "Subir más fotos")
        self.assertContains(response, self.nav_link(self.table_url(self.table2), "Inicio"))

    def test_result_screen_keeps_album_link_if_uploads_close_after_sending(self):
        self.publish()
        self.config.max_photos_per_submission = 2
        self.config.save()

        response = self.upload(
            self.table2,
            [self.jpeg_file("mesa-2.jpg")],
            json_response=False,
        )
        self.assertEqual(response.status_code, 303)

        # Simulate the admin closing uploads while the guest follows the
        # redirect to the result page.
        self.close_uploads()
        result = self.client.get(self.table_url(self.table2))

        self.assertContains(result, "Resultado del envío")
        self.assertContains(result, self.nav_link(self.table_url(self.table2), "Inicio"))
        self.assertContains(result, self.nav_link(self.gallery_url(self.table2), "Álbum"))
        self.assertContains(result, "Volver al inicio")
        self.assertNotContains(result, "Subir más fotos")

    def test_non_json_upload_uses_redirect_get_and_does_not_repeat(self):
        self.config.max_photos_per_submission = 2
        self.config.save()
        table_url = self.table_url(self.table1)
        initial_page = self.client.get(table_url)
        self.assertContains(
            initial_page, '<button id="upload-button" type="submit">Subir fotos</button>', html=True
        )

        response = self.upload(
            self.table1,
            [self.jpeg_file("prg.jpg")],
            json_response=False,
        )

        self.assertEqual(response.status_code, 303)
        self.assertTrue(response["Location"].endswith(table_url + "#upload-results"))
        self.assertEqual(Photo.objects.count(), 1)

        result = self.client.get(table_url)
        self.assertEqual(result.status_code, 200)
        self.assertContains(result, "Resultado del envío")
        self.assertContains(result, "prg.jpg")
        self.assertContains(result, 'class="js-remaining">1</strong>')

        # A reload/home GET is a fresh page: it must not submit again and it
        # must show the quota left by the previous upload.
        reloaded = self.client.get(table_url)
        self.assertEqual(reloaded.status_code, 200)
        self.assertNotContains(reloaded, "Resultado del envío")
        self.assertContains(reloaded, 'class="js-remaining">1</strong>')
        self.assertEqual(Photo.objects.count(), 1)

    def test_non_json_errors_also_return_to_the_table_with_get(self):
        self.close_uploads()

        response = self.upload(
            self.table1,
            [self.jpeg_file("cerrada.jpg")],
            json_response=False,
        )

        self.assertEqual(response.status_code, 303)
        result = self.client.get(self.table_url(self.table1))
        self.assertContains(result, "Las subidas están cerradas")
        self.assertEqual(Photo.objects.count(), 0)
