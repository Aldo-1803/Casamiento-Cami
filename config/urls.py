from django.contrib import admin
from django.urls import include, path

admin.site.site_header = "Álbum del casamiento"
admin.site.site_title = "Álbum del casamiento"
admin.site.index_title = "Administración"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("album.urls")),
]
