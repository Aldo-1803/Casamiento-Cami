from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from album.services.exports import ExportError, generate_export


class Command(BaseCommand):
    help = "Genera el ZIP privado fuera del límite de tiempo de una petición web."

    def add_arguments(self, parser):
        parser.add_argument("--username", required=True, help="Usuario staff con permiso de exportación.")

    def handle(self, *args, **options):
        users = get_user_model()
        try:
            user = users._default_manager.get_by_natural_key(options["username"])
        except users.DoesNotExist:
            raise CommandError("No existe ese usuario.") from None
        if not (user.is_active and user.is_staff and user.has_perm("album.export_originals")):
            raise CommandError("El usuario no tiene permiso para exportar originales.")

        try:
            batch = generate_export(user)
        except ExportError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(f"ZIP listo en el admin: {batch.pk} ({batch.approved_count} originales)."))
