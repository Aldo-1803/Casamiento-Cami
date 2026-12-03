# Despliegue en Render + PostgreSQL + Cloudflare R2

Esta guía deja preparado el álbum para producción. La validación real de cuentas,
bucket, base de datos y dominio queda pendiente hasta tener los accesos.

## Arquitectura

- **Django** en Render, con Gunicorn y estáticos servidos por WhiteNoise.
- **PostgreSQL** gestionado por Render.
- **Cloudflare R2 privado** para originales, versiones de galería, miniaturas y
  el ZIP de exportación.
- No se sirve `MEDIA_URL`. Las fotos se entregan por vistas protegidas y el ZIP
  se descarga desde el admin con permiso explícito.

Producción arranca **sin fotos ni mesas demo**, con una base y un bucket nuevos.
Las migraciones preparan la configuración inicial: galería sin publicar y cupo
total de 5 fotos por invitado, editable desde el admin. `seed_demo` solo funciona
en desarrollo con SQLite; no subir `db.sqlite3` ni `private_media/` al repositorio.

## 1. Crear el bucket R2

1. En Cloudflare, crear un bucket R2, por ejemplo `casamiento-originales`.
2. Dejarlo **privado**. No habilitar acceso público, `r2.dev` ni un dominio
   público para el bucket.
3. Crear un token de API con permiso **Object Read & Write** limitado a ese
   bucket.
4. Anotar:
   - `R2_BUCKET`
   - `R2_ACCESS_KEY_ID`
   - `R2_SECRET_ACCESS_KEY`
   - `R2_ENDPOINT_URL` con la forma
     `https://<account-id>.r2.cloudflarestorage.com`

No hace falta configurar CORS: todas las operaciones las hace Django del lado
del servidor.

## 2. Crear el servicio en Render

Subí el código a un repositorio privado conectado a Render. El Blueprint
`render.yaml` usa un servicio web pago (`1c-2g`) y PostgreSQL interno. Confirmá
los planes y costos antes de crearlos. Para una configuración manual, asegurate
de que el servicio y PostgreSQL estén en la misma región, y usá:

- Runtime: Python.
- Build Command: `bash build.sh`
- Pre-Deploy Command: `python manage.py migrate --noinput`
- Start Command: `gunicorn config.wsgi:application -c gunicorn.conf.py`
- Health Check Path: `/healthz/`

`build.sh` instala dependencias y ejecuta `collectstatic`. Render aplica las
migraciones antes de arrancar el servicio. `/healthz/` comprueba PostgreSQL;
R2 se valida por separado con `check_storage`.

### Variables obligatorias

Ver `.env.production.example`. Cargá los secretos en Render, no en Git. Para
generar `DJANGO_SECRET_KEY`, ejecutá `python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"`
en un entorno con Django instalado. Las variables principales son:

```text
DJANGO_DEBUG=False
DJANGO_SECRET_KEY=<valor largo y aleatorio>
DJANGO_ALLOWED_HOSTS=album.example.com,<servicio>.onrender.com
DJANGO_CSRF_TRUSTED_ORIGINS=https://album.example.com,https://<servicio>.onrender.com

DATABASE_URL=postgresql://usuario:contrasena@host-interno:5432/casamiento
POSTGRES_SSLMODE=require

R2_BUCKET=...
R2_ACCESS_KEY_ID=...
R2_SECRET_ACCESS_KEY=...
R2_ENDPOINT_URL=https://<account-id>.r2.cloudflarestorage.com
R2_REGION=auto
```

El Blueprint llena `DATABASE_URL` desde la conexión interna de Render. Para
configuración manual, copiá esa URL sin parámetros o usá `POSTGRES_DB`,
`POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST` y, si hace falta,
`POSTGRES_PORT`. Con `DJANGO_DEBUG=False` la aplicación **no arranca** si falta
PostgreSQL o R2. Render también rechaza `DJANGO_DEBUG=True`.

`RENDER_EXTERNAL_HOSTNAME` se agrega automáticamente a `ALLOWED_HOSTS` y a los
orígenes CSRF cuando Render la provee, pero el dominio final debe declararse
igual en las variables.

### Variables de límites

```text
PHOTO_MAX_FILE_SIZE=20971520
PHOTO_MAX_BATCH_SIZE=99614720
PHOTO_MAX_PIXELS=50000000
PHOTO_MAX_DIMENSION=12000
```

`PHOTO_MAX_BATCH_SIZE` debe quedar por debajo del límite de Cloudflare/proxy.
El valor de ejemplo deja margen para el multipart si el proxy admite 100 MB.
Si se sube el cupo a muchas fotos, revisar también el límite del proxy.

## 3. Primer arranque

Desde la Shell de Render:

```bash
python manage.py createsuperuser
python manage.py check --deploy
python manage.py check_storage
```

`check_storage` escribe, lee y borra un archivo de prueba en el storage privado.
Sirve para confirmar credenciales y permisos de R2 antes de probar una foto.

Creá una mesa de prueba desde el admin, sin imprimir ningún QR. Usá su enlace
para validar el flujo y retirá los datos de prueba antes de abrir el álbum a los
invitados.

## 4. Dominio estable

1. Agregar el dominio en Render y configurar DNS en Cloudflare.
2. Esperar el certificado TLS.
3. Actualizar `DJANGO_ALLOWED_HOSTS` y `DJANGO_CSRF_TRUSTED_ORIGINS` con el
   dominio definitivo, sin barra final.
4. Redeploy.
5. Verificar que `https://album.example.com/healthz/` devuelva `200` y que HTTP
   redirija a HTTPS.

Los QR definitivos se generan **solo después** de que esta URL sea la definitiva
y de completar la validación móvil.

## 5. Validación real

Con un usuario administrador:

1. Subir una foto JPEG desde el celular.
2. Confirmar en R2 que existen el original, el display y la miniatura.
3. Reiniciar el servicio en Render.
4. Confirmar que la foto, el cupo y la galería siguen disponibles.
5. En Cloudflare, verificar que siguen desactivados `r2.dev` y los dominios
   públicos del bucket. Confirmar que un acceso directo sin credenciales no
   entrega objetos. `check_storage` verifica acceso autenticado, no privacidad.
6. Subir un HEIC real de iPhone con datos móviles, sin Wi-Fi.
7. Aprobar la foto, generar y descargar el ZIP desde **Exportaciones ZIP** con
   un administrador autorizado. Verificar el manifiesto y los SHA-256, probar
   que un staff sin permiso no puede descargar y que el ZIP sigue disponible
   tras reiniciar Render. Cambiar una aprobación y confirmar el aviso de
   desactualización.
8. Guardar manualmente el ZIP en Drive cuando sea el respaldo definitivo.
9. Recién entonces generar y probar los ocho QR con la URL final.

## 6. Operación y seguridad

- Si se protege `/admin/` con Cloudflare Access en el dominio definitivo,
  deshabilitar el subdominio `onrender.com` una vez configurado ese dominio,
  para que la misma administración no siga expuesta en otra URL.
- No permitir borrados masivos accidentales desde el admin.
- Activar backups/PITR de PostgreSQL.
- Revisar logs de Render y alertas de errores 5xx.
- Mantener el token de R2 con el mínimo permiso necesario.
- Rotar `DJANGO_SECRET_KEY` solo con una ventana de mantenimiento.
- No usar el plan gratuito de Render para el evento: los servicios gratuitos se
  suspenden por inactividad y las bases gratuitas tienen vencimiento.
- No generar los QR hasta validar URL, móvil con datos, HEIC real y ZIP.

La generación desde el admin es síncrona. Si un ZIP grande supera el tiempo
de la petición, generá el respaldo desde la Shell de Render y descargalo desde
el admin cuando quede listo:

```bash
python manage.py export_originals --username <administrador-autorizado>
```

La generación necesita espacio temporal para el ZIP completo; la descarga
desde R2 no. Probá un volumen representativo antes del evento. No apliques una
regla de expiración automática al prefijo `exports/`: podría borrar el ZIP
vigente. `cleanup_exports --dry-run` muestra qué exportaciones no vigentes se
limpiarían.
