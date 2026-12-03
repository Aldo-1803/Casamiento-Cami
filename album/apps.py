from django.apps import AppConfig


class AlbumAppConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "album"
    verbose_name = "Álbum"

    def ready(self):
        try:
            from pillow_heif import register_heif_opener

            register_heif_opener()
        except ImportError:
            # HEIC/HEIF files will be rejected with a clear error if the
            # optional decoder is not installed.
            pass
