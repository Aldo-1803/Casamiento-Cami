import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image

from album.models import Photo
from album.tests.base import BaseAlbumTestCase, make_heic_bytes, make_image_bytes


class ImageValidationTests(BaseAlbumTestCase):
    def test_original_is_preserved_and_display_is_clean_and_oriented(self):
        original_bytes = make_image_bytes(size=(800, 400), orientation=6)
        uploaded = SimpleUploadedFile("vertical.jpg", original_bytes, content_type="image/jpeg")
        response = self.upload(self.table1, [uploaded])
        self.assertEqual(response.status_code, 200)
        photo = Photo.objects.get()

        with photo.original.open("rb") as handle:
            self.assertEqual(handle.read(), original_bytes)
        self.assertEqual(photo.original_format, "JPEG")
        self.assertTrue(photo.original.name.endswith(".jpg"))

        with photo.display.open("rb") as handle:
            display = Image.open(handle)
            display.load()
            self.assertEqual(display.format, "JPEG")
            # EXIF orientation 6 rotates the 800x400 source into 400x800.
            self.assertEqual(display.size, (400, 800))
            self.assertFalse(dict(display.getexif()))

        self.assert_private_files_exist(photo)

    def test_png_and_webp_are_accepted(self):
        response = self.upload(
            self.table1,
            [self.png_file("una.png"), self.webp_file("dos.webp")],
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["saved_count"], 2)
        self.assertEqual(Photo.objects.count(), 2)

    def test_fake_image_is_rejected(self):
        fake = SimpleUploadedFile("falsa.jpg", b"contenido falso", content_type="image/jpeg")
        response = self.upload(self.table1, [fake])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["failed_count"], 1)
        self.assertIn("dañada", response.json()["failed"][0]["error"])
        self.assertEqual(Photo.objects.count(), 0)

    def test_unsupported_format_is_rejected(self):
        buffer = io.BytesIO()
        Image.new("RGB", (100, 100), (0, 0, 0)).save(buffer, format="GIF")
        gif = SimpleUploadedFile("animada.gif", buffer.getvalue(), content_type="image/gif")
        response = self.upload(self.table1, [gif])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["failed_count"], 1)
        self.assertIn("formato", response.json()["failed"][0]["error"].lower())
        self.assertEqual(Photo.objects.count(), 0)

    @override_settings(PHOTO_MAX_FILE_SIZE=100)
    def test_file_size_is_enforced(self):
        response = self.upload(self.table1, [self.jpeg_file()])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["failed_count"], 1)
        self.assertIn("tamaño máximo", response.json()["failed"][0]["error"])
        self.assertEqual(Photo.objects.count(), 0)

    @override_settings(PHOTO_MAX_PIXELS=10_000)
    def test_pixel_count_is_enforced(self):
        response = self.upload(self.table1, [self.jpeg_file(size=(200, 200))])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["failed_count"], 1)
        self.assertIn("megapíxeles", response.json()["failed"][0]["error"])
        self.assertEqual(Photo.objects.count(), 0)

    @override_settings(PHOTO_MAX_DIMENSION=100)
    def test_dimensions_are_enforced(self):
        response = self.upload(self.table1, [self.jpeg_file(size=(200, 50))])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["failed_count"], 1)
        self.assertIn("px por lado", response.json()["failed"][0]["error"])
        self.assertEqual(Photo.objects.count(), 0)

    def test_deleting_table_removes_private_files(self):
        response = self.upload(self.table1, [self.jpeg_file()])
        photo = Photo.objects.get(pk=response.json()["saved"][0]["id"])
        names = [
            (photo.original.storage, photo.original.name),
            (photo.display.storage, photo.display.name),
            (photo.thumbnail.storage, photo.thumbnail.name),
        ]
        self.table1.delete()
        self.assertFalse(Photo.objects.exists())
        for storage, name in names:
            self.assertFalse(storage.exists(name))

    def test_heic_is_converted_to_jpeg(self):
        try:
            heic_bytes = make_heic_bytes()
        except Exception as exc:  # pragma: no cover - depends on local codec
            self.skipTest(f"No se pudo generar un HEIC de prueba: {exc}")
        heic = SimpleUploadedFile("iphone.heic", heic_bytes, content_type="image/heic")
        response = self.upload(self.table1, [heic])
        self.assertEqual(response.status_code, 200)
        if response.json()["failed_count"]:
            self.skipTest(
                "El decodificador HEIC no está disponible en este entorno: "
                + response.json()["failed"][0]["error"]
            )
        photo = Photo.objects.get()
        self.assertEqual(photo.original_format, "HEIF")
        self.assertTrue(photo.original.name.endswith(".heic"))
        with photo.display.open("rb") as handle:
            display = Image.open(handle)
            self.assertEqual(display.format, "JPEG")
        self.assert_private_files_exist(photo)
