from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from album.models import AlbumConfig


class HomeTests(TestCase):
    def test_title_and_panel_link_in_footer(self):
        response = self.client.get(reverse("album:home"))

        self.assertContains(response, "<title>Cami &amp; Lucas</title>")
        self.assertContains(response, "<h1>Cami &amp; Lucas</h1>")
        self.assertContains(response, "Panel de los novios", count=1)
        footer = response.content.decode().partition("<footer")[2].partition("</footer>")[0]
        self.assertRegex(footer, r'<a\b[^>]*href="/admin/">Panel de los novios</a>')
        self.assertNotContains(response, "Ir al admin de Django")

    def test_date_is_hidden_until_configured_in_the_panel(self):
        home_url = reverse("album:home")
        self.assertNotContains(self.client.get(home_url), "<time")

        config = AlbumConfig.load()
        admin_client = Client()
        admin_client.force_login(get_user_model().objects.create_superuser(username="novios"))
        response = admin_client.post(
            reverse("admin:album_albumconfig_change", args=[config.pk]),
            {
                "title": config.title,
                "wedding_date": "2027-04-17",
                "max_photos_per_submission": config.max_photos_per_submission,
                "uploads_enabled": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertContains(
            self.client.get(home_url),
            '<time datetime="2027-04-17">17 de abril de 2027</time>',
            html=True,
        )

    def test_guest_messages_follow_album_and_upload_states_independently(self):
        config = AlbumConfig.load()
        for published, uploads, qr_instruction in (
            (False, False, None),
            (False, True, "ver tu misión y compartir tus fotos"),
            (True, False, "ver las fotos"),
            (True, True, "ver las fotos y compartir las tuyas"),
        ):
            with self.subTest(published=published, uploads=uploads):
                config.is_published = published
                config.uploads_enabled = uploads
                config.save()
                response = self.client.get(reverse("album:home"))

                self.assertContains(response, "El álbum ya está disponible.", count=int(published))
                self.assertContains(
                    response,
                    "El álbum estará disponible después del casamiento.",
                    count=int(not published),
                )
                self.assertContains(response, "Ya no se pueden subir fotos.", count=int(not uploads))
                if qr_instruction:
                    self.assertContains(
                        response,
                        f'<p class="muted">Escaneá el QR de tu mesa para {qr_instruction}.</p>',
                        html=True,
                    )
                else:
                    self.assertNotContains(response, "QR de tu mesa")
