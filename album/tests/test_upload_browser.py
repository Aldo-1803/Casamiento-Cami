import os
from contextlib import contextmanager
from hashlib import sha256
from tempfile import TemporaryDirectory
from unittest import skipUnless

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse

from album.models import AlbumConfig, Photo, Table
from album.tests.base import make_image_bytes


@skipUnless(os.environ.get("RUN_BROWSER_TESTS") == "1", "Pruebas de navegador optativas")
class GuestPickerBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory(prefix="album-browser-"))
        self.enterContext(override_settings(PRIVATE_MEDIA_ROOT=temp))
        AlbumConfig.load()
        self.table = Table.objects.create(number=1, mission="Fotos de la fiesta")
        self.url = self.live_server_url + self.table.get_absolute_url()
        self.upload_url = self.live_server_url + reverse("album:upload_photos", args=[self.table.token])
        self.jpeg = make_image_bytes()

    def file(self, name, *, data=None):
        return {"name": name, "mimeType": "image/jpeg", "buffer": self.jpeg if data is None else data}

    @contextmanager
    def page(self, *, javascript_enabled=True):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel=os.environ.get("ALBUM_BROWSER_CHANNEL"))
            try:
                page = browser.new_page(java_script_enabled=javascript_enabled, viewport={"width": 390, "height": 844})
                page.goto(self.url)
                yield page
            finally:
                browser.close()

    def choose(self, page, button, files, *, multiple):
        with page.expect_file_chooser() as event:
            page.get_by_role("button", name=button, exact=True).click()
        chooser = event.value
        self.assertEqual(chooser.is_multiple(), multiple)
        chooser.set_files(files)

    def upload_selected(self, page, label, *, selector="#upload-button"):
        from playwright.sync_api import expect

        button = page.locator(selector)
        expect(button).to_have_text(label)
        with page.expect_response(self.upload_url) as event:
            button.click()
        self.assertEqual(event.value.status, 200)
        return event.value.json()

    def test_retake_cancel_and_switch_upload_only_the_previewed_files(self):
        from playwright.sync_api import expect

        retake = make_image_bytes(color=(50, 90, 170))
        with self.page() as page:
            requests = []
            page.on("request", lambda request: requests.append(request) if request.url == self.upload_url else None)
            previews = page.locator("#photo-previews li")
            gallery = "Elegir de la galería"
            self.choose(page, gallery, [self.file("vieja-1.jpg"), self.file("vieja-2.jpg")], multiple=True)
            expect(previews).to_have_text(["vieja-1.jpg", "vieja-2.jpg"])
            page.locator("#camera-photo").dispatch_event("cancel")
            expect(previews).to_have_text(["vieja-1.jpg", "vieja-2.jpg"])

            self.choose(page, "Sacar foto", self.file("captura.jpg"), multiple=False)
            expect(previews).to_have_text(["captura.jpg"])
            original_src = previews.locator("img").get_attribute("src")
            self.choose(page, "Volver a sacar", self.file("captura.jpg", data=retake), multiple=False)
            expect(previews).to_have_text(["captura.jpg"])
            self.assertNotEqual(previews.locator("img").get_attribute("src"), original_src)
            page.wait_for_function("document.querySelector('#photo-previews img')?.naturalWidth > 0")
            page.locator("#camera-photo").dispatch_event("cancel")
            page.locator("#photos").dispatch_event("cancel")
            page.locator("#photos").dispatch_event("change")  # Browsers may report an empty change.
            expect(previews).to_have_text(["captura.jpg"])
            self.assertFalse(requests)

            camera = self.upload_selected(page, "Subir foto")
            self.assertEqual([photo["name"] for photo in camera["saved"]], ["captura.jpg"])
            self.assertEqual(camera["remaining"], 4)
            expect(previews).to_have_count(0)

            self.choose(page, "Sacar foto", self.file("descartada.jpg"), multiple=False)
            self.choose(page, gallery, [self.file("nueva-1.jpg"), self.file("nueva-2.jpg")], multiple=True)
            expect(previews).to_have_text(["nueva-1.jpg", "nueva-2.jpg"])
            uploaded = self.upload_selected(page, "Subir fotos")
            self.assertEqual([photo["name"] for photo in uploaded["saved"]], ["nueva-1.jpg", "nueva-2.jpg"])
            self.assertEqual(uploaded["remaining"], 2)
        self.assertCountEqual(
            Photo.objects.values_list("original_filename", flat=True), ["captura.jpg", "nueva-1.jpg", "nueva-2.jpg"]
        )
        self.assertEqual(Photo.objects.get(original_filename="captura.jpg").sha256, sha256(retake).hexdigest())

    def test_retry_keeps_only_failed_files_previewed(self):
        from playwright.sync_api import expect

        broken = {"name": "rota.jpg", "mimeType": "image/jpeg", "buffer": b"not a photo"}
        with self.page() as page:
            self.choose(page, "Elegir de la galería", [self.file("ok.jpg"), broken], multiple=True)
            reply = self.upload_selected(page, "Subir fotos")
            self.assertEqual([photo["name"] for photo in reply["saved"]], ["ok.jpg"])
            expect(page.locator("#photo-previews li")).to_have_count(1)
            expect(page.locator("#photo-previews li")).to_contain_text("rota.jpg")
            retry = self.upload_selected(page, "Reenviar fallidas", selector="[data-retry-failed]")
            self.assertEqual([photo["name"] for photo in retry["failed"]], ["rota.jpg"])
        self.assertEqual(Photo.objects.count(), 1)

    def test_gallery_upload_is_native_without_javascript(self):
        from playwright.sync_api import expect

        with self.page(javascript_enabled=False) as page:
            expect(page.get_by_role("button", name="Sacar foto")).to_have_count(0)
            page.locator("#photos").set_input_files([self.file("nativa-1.jpg"), self.file("nativa-2.jpg")])
            page.get_by_role("button", name="Subir fotos", exact=True).click()
            expect(page.get_by_text("Resultado del envío")).to_be_visible()
        self.assertCountEqual(Photo.objects.values_list("original_filename", flat=True), ["nativa-1.jpg", "nativa-2.jpg"])
