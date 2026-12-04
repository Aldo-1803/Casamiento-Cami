from django.core.validators import MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("album", "0006_albumconfig_wedding_date"),
    ]

    operations = [
        migrations.AddField(
            model_name="albumconfig",
            name="max_table_number",
            field=models.PositiveSmallIntegerField(
                "Número máximo de mesa",
                blank=True,
                null=True,
                validators=[MinValueValidator(1)],
                help_text=(
                    "Dejalo vacío para no fijar un tope. Se aplica al crear o renumerar mesas desde el admin. "
                    "Las mesas ya guardadas conservan su número y su QR."
                ),
            ),
        ),
        migrations.AlterField(
            model_name="table",
            name="number",
            field=models.PositiveSmallIntegerField("Número de mesa", unique=True, validators=[MinValueValidator(1)]),
        ),
    ]
