import uuid

from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Verifica escritura, lectura y borrado en el almacenamiento privado."

    def handle(self, *args, **options):
        storage = storages["private"]
        name = f"healthcheck/probe-{uuid.uuid4().hex}.txt"
        payload = b"album private storage probe\n"

        try:
            saved_name = storage.save(name, ContentFile(payload))
            try:
                with storage.open(saved_name, "rb") as stored:
                    stored_payload = stored.read()
                if stored_payload != payload:
                    raise CommandError("El archivo leído no coincide con el escrito.")
            finally:
                storage.delete(saved_name)
        except CommandError:
            raise
        except Exception as exc:
            raise CommandError(f"No se pudo usar el storage privado: {exc}") from exc

        self.stdout.write(
            self.style.SUCCESS(
                f"Storage privado OK: {storage.__class__.__module__}."
                f"{storage.__class__.__name__}"
            )
        )
