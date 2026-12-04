from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("album", "0005_exportbatch"),
    ]

    operations = [
        migrations.AddField(
            model_name="albumconfig",
            name="wedding_date",
            field=models.DateField(
                "Fecha del casamiento",
                blank=True,
                null=True,
                help_text="Se muestra en la portada cuando está cargada.",
            ),
        ),
    ]
