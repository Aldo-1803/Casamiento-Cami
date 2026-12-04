import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
DEV_SECRET_KEY = "dev-only-insecure-secret-change-me"


def env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


def env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ImproperlyConfigured(f"{name} debe ser un número entero.") from exc


def require_env(names: tuple[str, ...], *, context: str) -> None:
    missing = [name for name in names if not os.environ.get(name, "").strip()]
    if missing:
        raise ImproperlyConfigured(
            f"Faltan variables de {context}: " + ", ".join(missing)
        )


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "").strip() or DEV_SECRET_KEY
RENDER_EXTERNAL_HOSTNAME = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
ON_RENDER = bool(RENDER_EXTERNAL_HOSTNAME) or env_bool("RENDER")
DEBUG = env_bool("DJANGO_DEBUG", not ON_RENDER)
# Use the canonical public domain for QR cards, regardless of the admin host.
GUEST_SITE_ORIGIN = "" if DEBUG else "https://casamiento-cami.onrender.com"
if ON_RENDER and DEBUG:
    raise ImproperlyConfigured("DJANGO_DEBUG debe estar desactivado en Render.")
if not DEBUG and SECRET_KEY == DEV_SECRET_KEY:
    raise ImproperlyConfigured(
        "Configurá DJANGO_SECRET_KEY con una clave segura cuando DJANGO_DEBUG=False."
    )

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost,[::1]")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# Render exposes this variable automatically. It lets the service boot with a
# sensible host and CSRF origin even before the custom domain is configured.
if RENDER_EXTERNAL_HOSTNAME:
    if RENDER_EXTERNAL_HOSTNAME not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)
    render_origin = f"https://{RENDER_EXTERNAL_HOSTNAME}"
    if render_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(render_origin)

if not DEBUG and not os.environ.get("DJANGO_ALLOWED_HOSTS", "").strip() and not RENDER_EXTERNAL_HOSTNAME:
    raise ImproperlyConfigured(
        "Configurá DJANGO_ALLOWED_HOSTS con el dominio de producción cuando DJANGO_DEBUG=False."
    )

POSTGRES_DB = os.environ.get("POSTGRES_DB", "").strip()
POSTGRES_USER = os.environ.get("POSTGRES_USER", "").strip()
POSTGRES_PASSWORD = os.environ.get("POSTGRES_PASSWORD", "").strip()
POSTGRES_HOST = os.environ.get("POSTGRES_HOST", "").strip()
POSTGRES_PORT = os.environ.get("POSTGRES_PORT", "5432").strip() or "5432"
POSTGRES_SSLMODE = os.environ.get("POSTGRES_SSLMODE", "").strip() or (
    "prefer" if DEBUG else "require"
)

# Render's Blueprint supplies the internal connection string as a single value.
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
if DATABASE_URL:
    try:
        db_url = urlsplit(DATABASE_URL)
        if (
            db_url.scheme not in {"postgres", "postgresql"}
            or not db_url.hostname
            or not db_url.path.lstrip("/")
            or db_url.query
            or db_url.fragment
        ):
            raise ValueError
        POSTGRES_DB = unquote(db_url.path.lstrip("/"))
        POSTGRES_USER = unquote(db_url.username or "")
        POSTGRES_PASSWORD = unquote(db_url.password or "")
        POSTGRES_HOST = db_url.hostname
        POSTGRES_PORT = str(db_url.port or 5432)
        if not POSTGRES_USER or not POSTGRES_PASSWORD:
            raise ValueError
    except ValueError:
        raise ImproperlyConfigured(
            "DATABASE_URL debe ser la URL PostgreSQL interna con usuario y contraseña; "
            "configurá SSL por separado con POSTGRES_SSLMODE."
        ) from None

R2_BUCKET = os.environ.get("R2_BUCKET", "").strip()
R2_ACCESS_KEY_ID = os.environ.get("R2_ACCESS_KEY_ID", "").strip()
R2_SECRET_ACCESS_KEY = os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()
R2_ENDPOINT_URL = os.environ.get("R2_ENDPOINT_URL", "").strip()
R2_REGION = os.environ.get("R2_REGION", "auto").strip() or "auto"

if not DEBUG:
    # Production is deliberately strict: no silent SQLite or local-disk
    # fallback. A misconfigured deploy must fail at boot, not at the wedding.
    if not DATABASE_URL:
        require_env(
            ("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_HOST"),
            context="PostgreSQL (producción)",
        )
    require_env(
        ("R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_ENDPOINT_URL"),
        context="Cloudflare R2 (producción)",
    )
    if not re.fullmatch(r"https://[a-z0-9-]+(?:\.(?:eu|fedramp))?\.r2\.cloudflarestorage\.com/?", R2_ENDPOINT_URL):
        raise ImproperlyConfigured("R2_ENDPOINT_URL debe ser el endpoint HTTPS de la API de Cloudflare R2.")
    R2_ENDPOINT_URL = R2_ENDPOINT_URL.rstrip("/")

# Local development: SQLite. Production: PostgreSQL (required above).
if POSTGRES_DB:
    missing_postgres = [
        name
        for name, value in (
            ("POSTGRES_USER", POSTGRES_USER),
            ("POSTGRES_PASSWORD", POSTGRES_PASSWORD),
            ("POSTGRES_HOST", POSTGRES_HOST),
        )
        if not value
    ]
    if missing_postgres:
        raise ImproperlyConfigured(
            "Faltan variables de PostgreSQL: " + ", ".join(missing_postgres)
        )
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": POSTGRES_DB,
            "USER": POSTGRES_USER,
            "PASSWORD": POSTGRES_PASSWORD,
            "HOST": POSTGRES_HOST,
            "PORT": POSTGRES_PORT,
            "CONN_MAX_AGE": env_int("POSTGRES_CONN_MAX_AGE", 600),
            "CONN_HEALTH_CHECKS": True,
            "OPTIONS": {"sslmode": POSTGRES_SSLMODE},
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "album.apps.AlbumAppConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "es-ar"
TIME_ZONE = "America/Argentina/Buenos_Aires"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Private files are never exposed through MEDIA_URL or a static route.
PRIVATE_MEDIA_ROOT = Path(os.environ.get("PRIVATE_MEDIA_ROOT", BASE_DIR / "private_media"))
MEDIA_ROOT = BASE_DIR / "media"  # reserved; not served in this project
MEDIA_URL = "/media/"  # deliberately not routed

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    "private": {"BACKEND": "album.storage.PrivateMediaStorage"},
}

if not DEBUG:
    MIDDLEWARE.insert(1, "whitenoise.middleware.WhiteNoiseMiddleware")
    STORAGES["staticfiles"]["BACKEND"] = "whitenoise.storage.CompressedManifestStaticFilesStorage"

# Production R2/S3: the bucket must stay private. The private storage refuses to
# generate public URLs; originals and exports are served only by Django views.
if R2_BUCKET:
    missing_r2 = [
        name
        for name, value in (
            ("R2_ACCESS_KEY_ID", R2_ACCESS_KEY_ID),
            ("R2_SECRET_ACCESS_KEY", R2_SECRET_ACCESS_KEY),
            ("R2_ENDPOINT_URL", R2_ENDPOINT_URL),
        )
        if not value
    ]
    if missing_r2:
        raise ImproperlyConfigured(
            "Faltan variables de R2: " + ", ".join(missing_r2)
        )
    STORAGES["private"] = {
        "BACKEND": "album.storage.PrivateS3Storage",
        "OPTIONS": {
            "bucket_name": R2_BUCKET,
            "access_key": R2_ACCESS_KEY_ID,
            "secret_key": R2_SECRET_ACCESS_KEY,
            "endpoint_url": R2_ENDPOINT_URL,
            "region_name": R2_REGION,
            "default_acl": None,
            "querystring_auth": True,
            "file_overwrite": False,
            "signature_version": "s3v4",
            "addressing_style": "path",
        },
    }

# Persistent guest identity shared by every table route (path="/").
GUEST_COOKIE_NAME = "album_guest"
GUEST_COOKIE_MAX_AGE = 60 * 60 * 24 * 365 * 2  # Two years.
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

EXPORT_RETENTION_DAYS = env_int("EXPORT_RETENTION_DAYS", 7)

PHOTO_MAX_FILE_SIZE = env_int("PHOTO_MAX_FILE_SIZE", 20 * 1024 * 1024)
# Keep this below the proxy/Cloudflare limit. Cloudflare accepts up to 100 MB;
# the multipart envelope needs some headroom.
PHOTO_MAX_BATCH_SIZE = env_int("PHOTO_MAX_BATCH_SIZE", 95 * 1024 * 1024)
PHOTO_MAX_PIXELS = env_int("PHOTO_MAX_PIXELS", 50_000_000)
PHOTO_MAX_DIMENSION = env_int("PHOTO_MAX_DIMENSION", 12_000)
PHOTO_DISPLAY_MAX_SIZE = env_int("PHOTO_DISPLAY_MAX_SIZE", 2_400)
PHOTO_THUMBNAIL_MAX_SIZE = env_int("PHOTO_THUMBNAIL_MAX_SIZE", 600)
PHOTO_JPEG_QUALITY = env_int("PHOTO_JPEG_QUALITY", 85)

FILE_UPLOAD_MAX_MEMORY_SIZE = env_int("FILE_UPLOAD_MAX_MEMORY_SIZE", 5 * 1024 * 1024)
DATA_UPLOAD_MAX_MEMORY_SIZE = env_int("DATA_UPLOAD_MAX_MEMORY_SIZE", 30 * 1024 * 1024)
DATA_UPLOAD_MAX_NUMBER_FILES = env_int("DATA_UPLOAD_MAX_NUMBER_FILES", 50)

if not DEBUG:
    SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", True)
    # Render's health check may reach the service over HTTP internally. The
    # endpoint is public but contains no sensitive information.
    SECURE_REDIRECT_EXEMPT = [r"^healthz/?$"]
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = env_int("DJANGO_SECURE_HSTS_SECONDS", 31536000)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", True)
    SECURE_HSTS_PRELOAD = env_bool("DJANGO_SECURE_HSTS_PRELOAD", True)
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "same-origin"
    X_FRAME_OPTIONS = "DENY"

LOG_LEVEL = os.environ.get("DJANGO_LOG_LEVEL", "INFO").strip().upper() or "INFO"
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {
            "format": "{levelname} {asctime} {name} {message}",
            "style": "{",
        }
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        }
    },
    "root": {
        "handlers": ["console"],
        "level": LOG_LEVEL,
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": LOG_LEVEL,
            "propagate": False,
        },
        "django.request": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
        "album": {
            "handlers": ["console"],
            "level": LOG_LEVEL,
            "propagate": False,
        },
    },
}
