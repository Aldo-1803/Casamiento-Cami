import os
import subprocess
import sys
from unittest.mock import PropertyMock, patch

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from album.models import Photo
from album.storage import PrivateMediaStorage, PrivateS3Storage, PrivateStorage
from album.tests.base import BaseAlbumTestCase


class ProductionSettingsTests(SimpleTestCase):
    def _run_settings(self, code="import config.settings", **overrides):
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("DJANGO_", "POSTGRES_", "R2_", "RENDER")) and key != "DATABASE_URL"
        }
        env.update(
            {
                "DJANGO_SETTINGS_MODULE": "config.settings",
                "PYTHONPATH": str(settings.BASE_DIR),
            }
        )
        env.update(overrides)
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=settings.BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )

    @staticmethod
    def _production_env(**overrides):
        env = {
            "DJANGO_DEBUG": "False",
            "DJANGO_SECRET_KEY": "test-production-secret-key",
            "DJANGO_ALLOWED_HOSTS": "album.example.com",
            "DJANGO_CSRF_TRUSTED_ORIGINS": "https://album.example.com",
            "POSTGRES_DB": "album",
            "POSTGRES_USER": "album",
            "POSTGRES_PASSWORD": "secret",
            "POSTGRES_HOST": "db.internal",
            "R2_BUCKET": "album-private",
            "R2_ACCESS_KEY_ID": "key",
            "R2_SECRET_ACCESS_KEY": "secret",
            "R2_ENDPOINT_URL": "https://account.r2.cloudflarestorage.com",
        }
        env.update(overrides)
        return env

    def test_production_requires_postgresql(self):
        result = self._run_settings(
            DJANGO_DEBUG="False",
            DJANGO_SECRET_KEY="test-production-secret-key",
            DJANGO_ALLOWED_HOSTS="album.example.com",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PostgreSQL", result.stderr)

    def test_production_requires_r2_after_postgresql(self):
        env = self._production_env()
        for key in (
            "R2_BUCKET",
            "R2_ACCESS_KEY_ID",
            "R2_SECRET_ACCESS_KEY",
            "R2_ENDPOINT_URL",
        ):
            env.pop(key)
        result = self._run_settings(**env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cloudflare R2", result.stderr)

    def test_production_accepts_complete_postgresql_and_r2_config(self):
        result = self._run_settings(**self._production_env())
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_render_uses_internal_database_url_and_defaults_to_production(self):
        env = {key: value for key, value in self._production_env().items() if key.startswith("R2_")}
        result = self._run_settings(
            "from config import settings as s; assert not s.DEBUG; "
            "assert 'album.onrender.com' in s.ALLOWED_HOSTS; db = s.DATABASES['default']; "
            "assert s.GUEST_SITE_ORIGIN == 'https://casamiento-cami.onrender.com'; "
            "assert db['ENGINE'] == 'django.db.backends.postgresql'; "
            "assert (db['HOST'], db['PASSWORD'], db['NAME'], db['OPTIONS']['sslmode']) "
            "== ('db.internal', 'a@b', 'album', 'require'); "
            "assert s.STORAGES['private']['BACKEND'] == 'album.storage.PrivateS3Storage'",
            **env,
            RENDER_EXTERNAL_HOSTNAME="album.onrender.com",
            DJANGO_SECRET_KEY="test-production-secret-key",
            DATABASE_URL="postgresql://album:a%40b@db.internal:5432/album",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_render_disallows_debug(self):
        result = self._run_settings(RENDER="true", DJANGO_DEBUG="True")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DJANGO_DEBUG", result.stderr)

    def test_production_rejects_public_or_non_r2_endpoints(self):
        result = self._run_settings(**self._production_env(R2_ENDPOINT_URL="https://album.r2.dev"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("R2_ENDPOINT_URL", result.stderr)

    def test_private_storage_deconstruct_is_runtime_independent(self):
        path, args, kwargs = PrivateStorage().deconstruct()
        self.assertEqual(path, "album.storage.PrivateStorage")
        self.assertEqual(args, [])
        self.assertEqual(kwargs, {})

    def test_local_private_storage_deconstruct_is_runtime_independent(self):
        path, args, kwargs = PrivateMediaStorage().deconstruct()
        self.assertEqual(path, "album.storage.PrivateMediaStorage")
        self.assertEqual(args, [])
        self.assertEqual(kwargs, {})

    def test_r2_download_returns_object_body_without_buffering_or_public_url(self):
        storage = PrivateS3Storage(location="private")
        with patch.object(PrivateS3Storage, "bucket", new_callable=PropertyMock) as bucket:
            obj = bucket.return_value.Object.return_value
            obj.get.return_value = {"Body": obj.body}
            self.assertIs(storage.open_download("exports/album.zip"), obj.body)
            bucket.return_value.Object.assert_called_once_with("private/exports/album.zip")
            obj.body.read.assert_not_called()
        with self.assertRaises(ValueError):
            storage.url("exports/album.zip")


class HealthCheckTests(TestCase):
    def test_health_check_reports_database_ok(self):
        response = self.client.get(reverse("album:health"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        self.assertEqual(response.json()["database"], "ok")


class BatchSizeTests(BaseAlbumTestCase):
    @override_settings(PHOTO_MAX_BATCH_SIZE=1)
    def test_batch_over_limit_is_rejected_before_processing(self):
        response = self.upload(self.table1, [self.jpeg_file()])
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["code"], "batch_too_large")
        self.assertEqual(Photo.objects.count(), 0)
