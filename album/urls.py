from django.urls import path

from album import views

app_name = "album"

urlpatterns = [
    path("healthz/", views.health, name="health"),
    path("", views.home, name="home"),
    path("album/", views.gallery, name="public_gallery"),
    path("m/<uuid:token>/", views.table_detail, name="table_detail"),
    path("m/<uuid:token>/subir/", views.upload_photos, name="upload_photos"),
    path("m/<uuid:token>/galeria/", views.gallery, name="gallery"),
    path("foto/<uuid:pk>/", views.photo_display, name="photo_display"),
    path("foto/<uuid:pk>/miniatura/", views.photo_thumb, name="photo_thumb"),
]
