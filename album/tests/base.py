import io
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from album.models import AlbumConfig, Photo, Table


def make_image_bytes(*, size=(800, 600), color=(180, 90, 70), fmt="JPEG", orientation=None):
    image = Image.new("RGB", size, color)
    buffer = io.BytesIO()
    kwargs = {}
    if orientation is not None:
        exif = Image.Exif()
        exif[274] = orientation
        kwargs["exif"] = exif
    image.save(buffer, format=fmt, **kwargs)
    return buffer.getvalue()


def make_heic_bytes(*, size=(320, 240), color=(90, 140, 110)):
    import pillow_heif

    pillow_heif.register_heif_opener()
    image = Image.new("RGB", size, color)
    buffer = io.BytesIO()
    image.save(buffer, format="HEIF")
    return buffer.getvalue()


class BaseAlbumTestCase(TestCase):
    def setUp(self):
        self._tempdir = tempfile.mkdtemp(prefix="album-test-")
        self._settings_override = override_settings(PRIVATE_MEDIA_ROOT=self._tempdir)
        self._settings_override.enable()

        self.config = AlbumConfig.load()
        self.config.title = "Álbum de prueba"
        self.config.max_photos_per_submission = 5
        self.config.uploads_enabled = True
        self.config.is_published = False
        self.config.save()

        self.table1 = Table.objects.create(number=1, mission="Misión de la mesa 1")
        self.table2 = Table.objects.create(number=2, mission="Misión de la mesa 2")

    def tearDown(self):
        self._settings_override.disable()
        shutil.rmtree(self._tempdir, ignore_errors=True)
        super().tearDown()

    def upload(self, table, files, *, json_response=True, client=None, follow=False, **extra):
        url = reverse("album:upload_photos", args=[table.token])
        data = {"photos": files}
        headers = {}
        if json_response:
            headers = {
                "HTTP_X_REQUESTED_WITH": "XMLHttpRequest",
                "HTTP_ACCEPT": "application/json",
            }
        headers.update(extra)
        return (client or self.client).post(url, data, follow=follow, **headers)

    def jpeg_file(self, name="foto.jpg", **kwargs):
        return SimpleUploadedFile(name, make_image_bytes(**kwargs), content_type="image/jpeg")

    def png_file(self, name="foto.png", **kwargs):
        return SimpleUploadedFile(name, make_image_bytes(fmt="PNG", **kwargs), content_type="image/png")

    def webp_file(self, name="foto.webp", **kwargs):
        return SimpleUploadedFile(name, make_image_bytes(fmt="WEBP", **kwargs), content_type="image/webp")

    def heic_file(self, name="foto.heic", **kwargs):
        return SimpleUploadedFile(name, make_heic_bytes(**kwargs), content_type="image/heic")

    def approve(self, photo):
        photo.status = Photo.Status.APPROVED
        photo.save(update_fields=["status"])
        return photo

    def publish(self):
        self.config.is_published = True
        self.config.save()

    def close_uploads(self):
        self.config.uploads_enabled = False
        self.config.save()

    def assert_private_files_exist(self, photo):
        self.assertTrue(photo.original.storage.exists(photo.original.name))
        self.assertTrue(photo.display.storage.exists(photo.display.name))
        self.assertTrue(photo.thumbnail.storage.exists(photo.thumbnail.name))
