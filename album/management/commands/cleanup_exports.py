from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from album.services.exports import cleanup_old_exports


class Command(BaseCommand):
    help = "Borra exportaciones ZIP no vigentes y sus archivos privados."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=settings.EXPORT_RETENTION_DAYS,
            help="Antigüedad mínima en días (default: EXPORT_RETENTION_DAYS).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Solo informa cuántas exportaciones se borrarían.",
        )

    def handle(self, *args, **options):
        if options["days"] < 1:
            raise CommandError("--days debe ser al menos 1.")
        count = cleanup_old_exports(
            days=options["days"],
            dry_run=options["dry_run"],
        )
        if options["dry_run"]:
            self.stdout.write(f"Se borrarían {count} exportación(es).")
        else:
            self.stdout.write(self.style.SUCCESS(f"Se borraron {count} exportación(es)."))
