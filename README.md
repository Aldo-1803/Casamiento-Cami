# Álbum colaborativo del casamiento

Aplicación Django para que los invitados suban fotos desde el QR de su mesa,
con cupo acumulado por invitado, moderación, galería publicada, almacenamiento
privado y exportación ZIP de los originales aprobados.

Incluye dos mesas demo para desarrollo local. **Producción arranca vacía**.

## Requisitos

- Python 3.13 (probado con 3.13.7)
- Las dependencias de `requirements.txt`

## Puesta en marcha local (Windows PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
python manage.py createsuperuser
python manage.py runserver
```

`seed_demo` crea las mesas 1 y 2 si no existen y **conserva sus tokens** si ya
existen. Tampoco pisa misiones editadas ni reactiva mesas desactivadas. Al
ejecutarlo imprime las dos URLs locales.

- Inicio: http://127.0.0.1:8000/
- Admin: http://127.0.0.1:8000/admin/
- Health check: http://127.0.0.1:8000/healthz/

Las URLs de cada mesa tienen la forma:

```text
http://127.0.0.1:8000/m/<token>/
```

## Pruebas

```powershell
python manage.py test album -v 2
```

La suite actual tiene **90 tests** y cubre, entre otros:

- Cupo inicial 5 y cambio a 3 desde el admin.
- Rechazo entero del lote que supera las fotos disponibles del invitado.
- Cupo compartido entre mesas, persistente entre recargas y por navegador.
- Lotes mixtos, archivos inválidos y reenvío de fallidas.
- Subidas cerradas, galería publicada y URLs directas protegidas.
- HEIC/HEIF con un archivo sintético y conservación del original.
- Guards de producción: PostgreSQL y R2 obligatorios con `DEBUG=False`.
- Límite total por lote y health check de base de datos.
- Permisos de exportación, selección de aprobadas, integridad del ZIP,
  regeneración, ZIP anterior conservado y descarga desde el admin.

## Configuración del álbum

En el admin, “Configuración del álbum” permite:

- Cambiar el **máximo total de fotos por invitado** (1–20; inicial 5).
- Abrir o cerrar las subidas.
- Publicar o despublicar la galería.
- Ver la fecha de publicación.

Aprobar fotos, publicar la galería y cerrar subidas son acciones independientes.
La galería solo muestra fotos aprobadas si el álbum está publicado; las URLs
directas de fotos pendientes, rechazadas o de un álbum cerrado devuelven 404.

## Cupo acumulado por invitado

Cada navegador recibe una cookie persistente `album_guest` (dos años,
`HttpOnly`, `SameSite=Lax`, `Path=/`) que identifica al invitado en todas las
mesas. El cupo usado se guarda en la tabla `Guest`, no solo en la cookie.

- La página de cada mesa muestra cuántas fotos quedan.
- El máximo del admin es un cupo total para todo el casamiento, no por envío.
- Si el invitado selecciona más fotos de las que le quedan, se rechaza el lote
  completo y no se guarda ninguna.
- Solo consumen cupo las fotos guardadas correctamente.
- Aprobar o rechazar una foto en el admin no devuelve cupo.
- La reserva usa un `UPDATE` condicional atómico.
- Otro navegador u otro dispositivo obtiene un invitado nuevo.

Las fotos existentes antes de la migración de cupo se conservan y no se imputan
al cupo de ningún invitado nuevo.

## Almacenamiento privado

En desarrollo los archivos se guardan en `private_media/`. En producción se
guardan en **Cloudflare R2 privado**. Nunca se sirve `MEDIA_URL` ni una URL
pública del bucket.

- `/foto/<uuid>/` → versión para galería.
- `/foto/<uuid>/miniatura/` → miniatura.
- El original solo se usa internamente y para el ZIP de exportación.

`PrivateStorage` es un proxy estable para las migraciones: resuelve el backend
real (`PrivateMediaStorage` o `PrivateS3Storage`) desde `STORAGES["private"]`.
Así `makemigrations` no cambia según la máquina ni guarda credenciales de R2.

## Exportación ZIP de originales aprobados

El admin tiene una sección **Exportaciones ZIP**. Un usuario con el permiso
`album.export_originals` puede generar o regenerar un ZIP con todos los
originales aprobados.

- El ZIP usa `ZIP_STORED`: conserva los bytes originales, incluidos HEIC.
- Incluye `manifest.json` con tamaño, SHA-256 y ruta interna de cada original.
- Incluye `LEEME.txt` con instrucciones.
- Se guarda en el storage privado persistente: R2 en producción, disco local en
  desarrollo.
- La descarga se hace por una vista protegida del admin; no hay URL pública.
- Al regenerar, el ZIP nuevo pasa a ser el vigente y el anterior queda como
  historial descargable.
- Si la regeneración falla, el ZIP anterior sigue vigente y disponible.
- Si cambió la selección de aprobadas, el ZIP vigente se marca como
  **desactualizado** hasta regenerarlo.
- La generación desde el admin es síncrona. Para un ZIP grande, usá
  `python manage.py export_originals --username <administrador-autorizado>`
  desde la shell y descargalo luego desde el admin. Los originales pueden
  conservar metadatos como la ubicación.
- Los novios guardan manualmente una copia en su Drive.

Limpieza de ZIP no vigentes:

```powershell
python manage.py cleanup_exports --days 7 --dry-run
python manage.py cleanup_exports --days 7
```

## Producción: Render + PostgreSQL + R2

La guía completa está en [`docs/DEPLOY.md`](docs/DEPLOY.md). Resumen:

- Django en Render, con Gunicorn y WhiteNoise.
- PostgreSQL gestionado por Render.
- Cloudflare R2 privado para fotos y ZIP.
- `render.yaml`, `build.sh`, `gunicorn.conf.py` y `.env.production.example`
  quedan preparados en el repositorio.

Con `DJANGO_DEBUG=False` la aplicación **no arranca** si falta PostgreSQL o R2.
Esto evita un fallback silencioso a SQLite o al disco efímero de Render.

Variables principales:

```text
DJANGO_DEBUG=False
DJANGO_SECRET_KEY=...
DJANGO_ALLOWED_HOSTS=album.example.com
DJANGO_CSRF_TRUSTED_ORIGINS=https://album.example.com

DATABASE_URL=postgresql://usuario:contrasena@host-interno:5432/casamiento
POSTGRES_SSLMODE=require

R2_BUCKET=...
R2_ACCESS_KEY_ID=...
R2_SECRET_ACCESS_KEY=...
R2_ENDPOINT_URL=https://<account-id>.r2.cloudflarestorage.com
R2_REGION=auto
```

Render inyecta `DATABASE_URL` desde PostgreSQL. `build.sh` ejecuta
`collectstatic`; Render aplica `migrate` en el paso previo al arranque.
En la primera puesta en marcha:

```bash
python manage.py createsuperuser
python manage.py check --deploy
python manage.py check_storage
```

`seed_demo` está limitado al desarrollo local. Los 8 QR definitivos se crean
después de validar la URL estable y el flujo completo.

## HEIC / HEIF y validación pendiente

`pillow-heif` convierte HEIC/HEIF a JPEG para la galería. La suite usa un HEIC
sintético y el ZIP conserva el archivo original. **Falta validar con un HEIC
real de iPhone**, desde un celular con datos móviles y sin Wi-Fi.

## Antes de generar los ocho QR

No generar los QR definitivos hasta completar:

1. Dominio final con HTTPS y variables de producción.
2. Subida real y persistencia tras reiniciar Render.
3. Celular real con datos móviles.
4. HEIC real de iPhone.
5. Generación y descarga del ZIP desde el admin, con hashes verificados.

Después, generar y escanear los ocho QR con la URL final. La copia definitiva
del ZIP se guarda manualmente en Drive.

## Notas de seguridad

- No se sirve `MEDIA_URL`.
- El storage privado no genera URLs.
- El bucket R2 no tiene listado ni acceso público.
- La cookie es `HttpOnly` y usa `Secure` cuando `DJANGO_DEBUG=False`.
- El servidor valida y reserva el cupo acumulado en cada request.
- Los originales no se exponen a los invitados.
- El ZIP solo lo genera y descarga un administrador autorizado.
- Proteger `/admin/` con Cloudflare Access o una allowlist.
- Activar backups/PITR de PostgreSQL y no usar planes gratuitos para el evento.
