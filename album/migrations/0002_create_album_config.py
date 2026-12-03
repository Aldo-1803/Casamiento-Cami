from django.db import migrations


def create_album_config(apps, schema_editor):
    AlbumConfig = apps.get_model("album", "AlbumConfig")
    AlbumConfig.objects.get_or_create(pk=1)


def delete_album_config(apps, schema_editor):
    AlbumConfig = apps.get_model("album", "AlbumConfig")
    AlbumConfig.objects.filter(pk=1).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("album", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(create_album_config, delete_album_config),
    ]
