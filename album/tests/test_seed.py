import io

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from album.models import AlbumConfig, Table


class SeedDemoTests(TestCase):
    @override_settings(DEBUG=False)
    def test_seed_does_not_populate_production(self):
        with self.assertRaises(CommandError):
            call_command("seed_demo")
        self.assertFalse(Table.objects.exists())

    @override_settings(DEBUG=True)
    def test_seed_creates_two_tables_with_distinct_missions_and_keeps_tokens(self):
        output = io.StringIO()
        call_command("seed_demo", stdout=output)
        first = {table.number: table.token for table in Table.objects.all()}
        self.assertEqual(set(first), {1, 2})
        self.assertEqual(Table.objects.count(), 2)
        self.assertNotEqual(
            Table.objects.get(number=1).mission,
            Table.objects.get(number=2).mission,
        )
        self.assertEqual(AlbumConfig.objects.count(), 1)

        second_output = io.StringIO()
        call_command("seed_demo", stdout=second_output)
        second = {table.number: table.token for table in Table.objects.all()}
        self.assertEqual(first, second)
        self.assertEqual(Table.objects.count(), 2)
        self.assertIn("/m/", output.getvalue())

    @override_settings(DEBUG=True)
    def test_seed_preserves_edited_mission_and_active_state(self):
        call_command("seed_demo", stdout=io.StringIO())
        table = Table.objects.get(number=1)
        table.mission = "Misión personalizada"
        table.is_active = False
        table.save(update_fields=["mission", "is_active"])

        call_command("seed_demo", stdout=io.StringIO())
        table.refresh_from_db()
        self.assertEqual(table.mission, "Misión personalizada")
        self.assertFalse(table.is_active)
