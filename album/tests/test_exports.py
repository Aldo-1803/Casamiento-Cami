import hashlib
import io
import json
import zipfile
from unittest.mock import patch

from botocore.response import StreamingBody
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.storage import storages
from django.core.management import CommandError, call_command
from django.test import Client
from django.urls import reverse

from album.models import ExportBatch, Photo
from album.services.exports import ExportError, _store_archive, generate_export
from album.storage import PrivateMediaStorage
from album.tests.base import BaseAlbumTestCase

User = get_user_model()


class ExportTestMixin:
    def _upload_photos(self, specs):
        files = []
        for spec in specs:
            name, color = spec[:2]
            fmt = spec[2] if len(spec) > 2 else "JPEG"
            if fmt == "HEIC":
                files.append(self.heic_file(name, color=color))
            else:
                files.append(self.jpeg_file(name, color=color))
        response = self.upload(self.table1, files)
        self.assertEqual(response.status_code, 200, response.content[:500])
        payload = response.json()
        self.assertTrue(payload["ok"], payload)
        return [Photo.objects.get(pk=item["id"]) for item in payload["saved"]]

    def _approved_zip(self, batch):
        with batch.archive.open("rb") as archive:
            archive_bytes = archive.read()
        return archive_bytes, zipfile.ZipFile(io.BytesIO(archive_bytes))

    def _make_permissioned_staff(self):
        permission = Permission.objects.get(
            content_type__app_label="album",
            codename="export_originals",
        )
        user = User.objects.create_user(
            "exportador",
            password="test-password",
            is_staff=True,
        )
        user.user_permissions.add(permission)
        return user


class ExportServiceTests(ExportTestMixin, BaseAlbumTestCase):
    def setUp(self):
        super().setUp()
        self.user = self._make_permissioned_staff()

    def test_zip_contains_only_approved_originals_and_preserves_bytes(self):
        photos = self._upload_photos(
            [
                ("aprobada.jpg", (120, 80, 60)),
                ("aprobada.heic", (80, 140, 100), "HEIC"),
                ("rechazada.jpg", (20, 20, 20)),
                ("pendiente.jpg", (30, 30, 30)),
            ]
        )
        self.approve(photos[0])
        self.approve(photos[1])
        photos[2].status = Photo.Status.REJECTED
        photos[2].save(update_fields=["status"])

        batch = generate_export(self.user)

        self.assertEqual(batch.status, ExportBatch.Status.READY)
        self.assertTrue(batch.is_current)
        self.assertEqual(batch.approved_count, 2)
        self.assertFalse(batch.is_stale)

        archive_bytes, archive = self._approved_zip(batch)
        try:
            self.assertIsNone(archive.testzip())
            names = archive.namelist()
            self.assertIn("manifest.json", names)
            self.assertIn("LEEME.txt", names)
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["photo_count"], 2)
            self.assertEqual(manifest["selection_hash"], batch.selection_hash)
            self.assertEqual(
                hashlib.sha256(archive_bytes).hexdigest(),
                batch.archive_sha256,
            )

            approved_ids = {str(photos[0].pk), str(photos[1].pk)}
            self.assertEqual({item["id"] for item in manifest["photos"]}, approved_ids)

            for item in manifest["photos"]:
                photo = Photo.objects.get(pk=item["id"])
                with photo.original.open("rb") as original:
                    original_bytes = original.read()
                self.assertEqual(archive.read(item["archived_as"]), original_bytes)
                self.assertEqual(archive.getinfo(item["archived_as"]).compress_type, zipfile.ZIP_STORED)
                self.assertEqual(item["sha256"], photo.sha256)
                self.assertEqual(item["size_bytes"], photo.size_bytes)

            rejected_entry = next(
                (
                    item
                    for item in manifest["photos"]
                    if item["id"] == str(photos[2].pk)
                ),
                None,
            )
            self.assertIsNone(rejected_entry)
            self.assertEqual(len(names), 4)  # Two originals, no derivatives, and two metadata files.
        finally:
            archive.close()

        self.assertTrue(storages["private"].exists(batch.archive.name))
        with self.assertRaises(ValueError):
            batch.archive.storage.url(batch.archive.name)

    def test_regeneration_marks_previous_as_superseded_and_stale(self):
        photos = self._upload_photos(
            [
                ("primera.jpg", (100, 100, 60)),
                ("segunda.jpg", (60, 100, 100)),
            ]
        )
        self.approve(photos[0])
        first = generate_export(self.user)
        self.assertFalse(first.is_stale)

        self.approve(photos[1])
        first.refresh_from_db()
        self.assertTrue(first.is_stale)

        second = generate_export(self.user)
        first.refresh_from_db()
        second.refresh_from_db()

        self.assertFalse(first.is_current)
        self.assertIsNotNone(first.superseded_at)
        self.assertTrue(second.is_current)
        self.assertFalse(second.is_stale)
        self.assertEqual(second.approved_count, 2)
        self.assertTrue(first.archive.storage.exists(first.archive.name))
        self.assertTrue(second.archive.storage.exists(second.archive.name))

        _, first_zip = self._approved_zip(first)
        _, second_zip = self._approved_zip(second)
        try:
            self.assertEqual(len(first_zip.namelist()), 3)
            self.assertEqual(len(second_zip.namelist()), 4)
        finally:
            first_zip.close()
            second_zip.close()

    def test_failed_regeneration_keeps_previous_zip_available(self):
        photos = self._upload_photos(
            [
                ("vigente.jpg", (110, 90, 70)),
                ("faltante.jpg", (70, 90, 110)),
            ]
        )
        self.approve(photos[0])
        first = generate_export(self.user)

        self.approve(photos[1])
        photos[1].original.delete(save=False)

        with self.assertRaises(ExportError):
            generate_export(self.user)

        first.refresh_from_db()
        self.assertTrue(first.is_current)
        self.assertEqual(first.status, ExportBatch.Status.READY)
        self.assertTrue(first.archive.storage.exists(first.archive.name))
        self.assertTrue(first.is_stale)

        failed = ExportBatch.objects.exclude(pk=first.pk).get()
        self.assertEqual(failed.status, ExportBatch.Status.FAILED)
        self.assertFalse(failed.is_current)
        self.assertFalse(failed.archive)

    def test_no_approved_photos_does_not_create_a_batch(self):
        self._upload_photos([("pendiente.jpg", (90, 90, 90))])
        with self.assertRaises(ExportError):
            generate_export(self.user)
        self.assertEqual(ExportBatch.objects.count(), 0)

    def test_revoking_all_approvals_can_replace_the_zip_with_an_empty_selection(self):
        photo, = self._upload_photos([("aprobada.jpg", (90, 90, 90))])
        self.approve(photo)
        first = generate_export(self.user)
        Photo.objects.filter(pk=photo.pk).update(status=Photo.Status.REJECTED)

        self.assertTrue(first.is_stale)
        empty = generate_export(self.user)
        _, archive = self._approved_zip(empty)
        with archive:
            self.assertEqual(set(archive.namelist()), {"manifest.json", "LEEME.txt"})
            self.assertEqual(json.loads(archive.read("manifest.json"))["photos"], [])
        self.assertFalse(empty.is_stale)

    def test_selection_change_during_write_does_not_replace_the_previous_zip(self):
        photo, = self._upload_photos([("aprobada.jpg", (90, 90, 90))])
        self.approve(photo)
        first = generate_export(self.user)

        def store_then_reject(batch, *args, **kwargs):
            _store_archive(batch, *args, **kwargs)
            Photo.objects.filter(pk=photo.pk).update(status=Photo.Status.REJECTED)

        with patch("album.services.exports._store_archive", side_effect=store_then_reject):
            with self.assertRaisesMessage(ExportError, "La selección cambió durante la generación"):
                generate_export(self.user)

        first.refresh_from_db()
        self.assertTrue(first.is_current)
        self.assertTrue(first.is_stale)
        self.assertTrue(first.archive.storage.exists(first.archive.name))
        self.assertFalse(ExportBatch.objects.get(status=ExportBatch.Status.FAILED).archive)

    def test_corrupt_original_is_not_published(self):
        photo, = self._upload_photos([("aprobada.jpg", (90, 90, 90))])
        self.approve(photo)
        Photo.objects.filter(pk=photo.pk).update(sha256="0" * 64)
        with self.assertRaisesMessage(ExportError, "no coincide con el SHA-256"):
            generate_export(self.user)
        self.assertFalse(ExportBatch.objects.filter(is_current=True).exists())


class ExportAdminTests(ExportTestMixin, BaseAlbumTestCase):
    def setUp(self):
        super().setUp()
        self.allowed = self._make_permissioned_staff()
        self.denied = User.objects.create_user(
            "sin-permiso",
            password="test-password",
            is_staff=True,
        )
        photos = self._upload_photos([("aprobada.jpg", (100, 80, 120))])
        self.approve(photos[0])

    def test_staff_without_permission_cannot_view_or_generate(self):
        self.client.force_login(self.denied)
        self.assertEqual(
            self.client.get(reverse("admin:album_exportbatch_changelist")).status_code,
            403,
        )
        response = self.client.post(reverse("admin:album_exportbatch_generate"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(ExportBatch.objects.count(), 0)

    def test_authorized_staff_generates_and_downloads_zip(self):
        self.client.force_login(self.allowed)
        response = self.client.get(reverse("admin:album_exportbatch_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Generar ZIP")

        response = self.client.post(reverse("admin:album_exportbatch_generate"))
        self.assertEqual(response.status_code, 302)
        batch = ExportBatch.objects.get()
        self.assertEqual(batch.status, ExportBatch.Status.READY)

        change = self.client.get(reverse("admin:album_exportbatch_change", args=[batch.pk]))
        self.assertContains(change, "Descargar ZIP")
        self.assertNotContains(change, batch.archive.name)

        download = self.client.get(
            reverse("admin:album_exportbatch_download", args=[batch.pk])
        )
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download["Content-Type"], "application/zip")
        self.assertIn("attachment", download["Content-Disposition"])
        self.assertIn("originales-aprobados-", download["Content-Disposition"])
        self.assertEqual(download["Content-Length"], str(batch.archive_size))
        self.assertIn("no-store", download["Cache-Control"])
        archive = zipfile.ZipFile(io.BytesIO(b"".join(download.streaming_content)))
        try:
            self.assertIsNone(archive.testzip())
            self.assertIn("manifest.json", archive.namelist())
        finally:
            archive.close()
            download.close()

        Photo.objects.update(status=Photo.Status.REJECTED)
        history = self.client.get(reverse("admin:album_exportbatch_changelist"))
        self.assertContains(history, "Regenerar ZIP (desactualizado)")
        self.assertContains(history, "Descargar ZIP vigente")

    def test_download_streams_a_remote_body_without_seeking_and_closes_it(self):
        batch = generate_export(self.allowed)
        with batch.archive.open("rb") as stored:
            data = stored.read()
        file = io.BytesIO(data)
        body = StreamingBody(file, len(data))
        self.client.force_login(self.allowed)

        with patch.object(PrivateMediaStorage, "open_download", return_value=body):
            response = self.client.get(reverse("admin:album_exportbatch_download", args=[batch.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(file.tell(), 0)
        self.assertEqual(b"".join(response.streaming_content), data)
        response.close()
        self.assertTrue(file.closed)

    def test_generation_requires_post_and_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.allowed)
        url = reverse("admin:album_exportbatch_generate")
        self.assertEqual(client.get(url).status_code, 405)
        self.assertEqual(client.post(url).status_code, 403)
        self.assertFalse(ExportBatch.objects.exists())

    def test_shell_fallback_checks_the_named_users_export_permission(self):
        with self.assertRaises(CommandError):
            call_command("export_originals", username=self.denied.get_username())
        self.assertFalse(ExportBatch.objects.exists())
        call_command("export_originals", username=self.allowed.get_username(), stdout=io.StringIO())
        self.assertEqual(ExportBatch.objects.get(is_current=True).generated_by, self.allowed)

    def test_download_requires_permission_and_ready_batch(self):
        batch = generate_export(self.allowed)
        download_url = reverse("admin:album_exportbatch_download", args=[batch.pk])

        self.client.force_login(self.denied)
        self.assertEqual(self.client.get(download_url).status_code, 403)

        failed = ExportBatch.objects.create(
            status=ExportBatch.Status.FAILED,
            generated_by=self.allowed,
        )
        self.client.force_login(self.allowed)
        self.assertEqual(
            self.client.get(
                reverse("admin:album_exportbatch_download", args=[failed.pk])
            ).status_code,
            404,
        )

    def test_anonymous_download_redirects_to_admin_login(self):
        batch = generate_export(self.allowed)
        response = self.client.get(
            reverse("admin:album_exportbatch_download", args=[batch.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login/", response["Location"])
