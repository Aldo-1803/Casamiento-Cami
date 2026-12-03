import os

from django.conf import settings
from django.core.files.storage import FileSystemStorage, storages


class NoPublicUrlMixin:
    """Private files are served only by protected views, never by storage URLs."""

    def url(self, name):
        raise ValueError("El almacenamiento privado no expone URLs públicas.")

    def open_download(self, name):
        return self.open(name, "rb")


class PrivateStorage:
    """Stable model storage that resolves the runtime backend lazily.

    Model fields must serialize the same storage class in migrations whether
    the app runs with local disk or R2. This proxy delegates every operation to
    ``STORAGES["private"]``, which is the actual configured backend.
    """

    def __getattr__(self, name):
        return getattr(storages["private"], name)

    def deconstruct(self):
        return ("album.storage.PrivateStorage", [], {})

    def __repr__(self):
        return "PrivateStorage()"


class PrivateMediaStorage(NoPublicUrlMixin, FileSystemStorage):
    """Local private storage.

    ``location`` is resolved on every access so tests can override
    ``PRIVATE_MEDIA_ROOT`` without rebuilding the storage instance.
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("base_url", None)
        super().__init__(**kwargs)

    @property
    def base_location(self):
        return str(settings.PRIVATE_MEDIA_ROOT)

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    def deconstruct(self):
        # Keep migrations independent from the local path and from the tests'
        # temporary PRIVATE_MEDIA_ROOT. The actual location is configured by
        # Django settings at runtime.
        return ("album.storage.PrivateMediaStorage", [], {})


try:
    from botocore.exceptions import ClientError
    from storages.backends.s3 import S3Storage
    from storages.utils import clean_name
except ImportError:  # pragma: no cover - production dependency
    S3Storage = None


if S3Storage is not None:

    class PrivateS3Storage(NoPublicUrlMixin, S3Storage):
        """R2/S3 storage that refuses to generate direct URLs."""

        def open_download(self, name):
            # django-storages' generic open() stages the whole object before
            # reading. Use a signed server-to-server GET and stream its body.
            key = self._normalize_name(clean_name(name))
            try:
                return self.bucket.Object(key).get()["Body"]
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                    raise FileNotFoundError(name) from exc
                raise

        def deconstruct(self):
            # Never serialize bucket names, endpoints or credentials into a
            # migration. The backend is selected through STORAGES at runtime.
            return ("album.storage.PrivateS3Storage", [], {})
