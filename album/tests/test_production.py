import os
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from album.models import Photo
from album.storage import PrivateMediaStorage, PrivateStorage
from album.tests.base import BaseAlbumTestCase


class ProductionSettingsTests(SimpleTestCase):
    def _run_settings(self, **overrides):
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("DJANGO_", "POSTGRES_", "R2_"))
        }
        env.update(
            {
                "DJANGO_SETTINGS_MODULE": "config.settings",
                "PYTHONPATH": str(settings.BASE_DIR),
            }
        )
        env.update(overrides)
        return subprocess.run(
            [sys.executable, "-c", "import config.settings"],
            cwd=settings.BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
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
