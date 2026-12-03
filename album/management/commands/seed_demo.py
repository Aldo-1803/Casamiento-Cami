from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from album.models import AlbumConfig, Table


MISSIONS = {
    1: (
        "Mesa 1: retratá la alegría del brindis. Buscá una foto espontánea "
        "de los novios, de tu mesa o de ese abrazo que no se puede repetir."
    ),
    2: (
        "Mesa 2: cazá los detalles de la fiesta. La mesa, la torta, la pista "
        "de baile o cualquier pequeño momento que quieras recordar."
    ),
}


class Command(BaseCommand):
    help = "Crea o actualiza las dos mesas de prueba conservando sus tokens."

    def add_arguments(self, parser):
        parser.add_argument(
            "--base-url",
            default="http://127.0.0.1:8000",
            help="URL base para imprimir los enlaces locales.",
        )

    def handle(self, *args, **options):
        if not settings.DEBUG or settings.DATABASES["default"]["ENGINE"] != "django.db.backends.sqlite3":
            raise CommandError("seed_demo es solo para el desarrollo local con SQLite.")
        config = AlbumConfig.load()
        base_url = options["base_url"].rstrip("/")
        tables = []

        for number, mission in MISSIONS.items():
            # Only seed missing tables. Re-running the command must not
            # overwrite missions edited in the admin or reactivate a table.
            table, created = Table.objects.get_or_create(
                number=number,
                defaults={"mission": mission, "is_active": True},
            )
            tables.append(table)
            state = "creada" if created else "existente"
            self.stdout.write(f"Mesa {number} {state}: token {table.token}")

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("Enlaces locales:"))
        for table in tables:
            self.stdout.write(f"  Mesa {table.number}: {base_url}{table.get_absolute_url()}")
        self.stdout.write(f"  Admin: {base_url}/admin/")
        self.stdout.write("")
        self.stdout.write(
            f"Configuracion: maximo total {config.max_photos_per_submission} fotos por invitado, "
            f"subidas {'abiertas' if config.uploads_enabled else 'cerradas'}, "
            f"galeria {'publicada' if config.is_published else 'cerrada'}."
        )
