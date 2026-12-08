# Despliegue manual: Render Free + Neon Free + Cloudflare R2

Esta guía deja preparado el álbum para producción. La validación real de cuentas,
bucket, base de datos y dominio queda pendiente hasta tener los accesos.

## Arquitectura

- **Django** en un Web Service Free de Render, con Gunicorn y WhiteNoise.
- **PostgreSQL** externo en Neon Free, con conexión TLS.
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

## 2. Crear la base en Neon

Creá un proyecto Free y elegí una base vacía. En **Connect**, seleccioná la
rama, la base y un rol con permisos para crear tablas y aplicar migraciones
(por ejemplo, el rol propietario de esa base). Desactivá **Connection pooling**
para copiar el host **directo** (sin `-pooler`), que se usará tanto para la app
como para las migraciones. Si podés, elegí regiones cercanas entre Neon y Render.

De una URL de ejemplo como
`postgresql://neondb_owner:contrasena@ep-ejemplo-123456.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require`
se toman los siguientes valores:

| Variable | Valor de ejemplo | Campo de Neon |
| --- | --- | --- |
| `POSTGRES_HOST` | `ep-ejemplo-123456.us-east-2.aws.neon.tech` | Solo el host directo, sin protocolo, puerto ni ruta |
| `POSTGRES_DB` | `neondb` | Nombre de la base, no del proyecto ni de la rama |
| `POSTGRES_USER` | `neondb_owner` | Rol seleccionado en **Connect** |
| `POSTGRES_PASSWORD` | `contrasena` | Contraseña real del rol, sin codificación de URL |
| `POSTGRES_PORT` | `5432` | Puerto PostgreSQL de Neon |
| `POSTGRES_SSLMODE` | `require` | Exige TLS |
| `PGCHANNELBINDING` | `require` | libpq lo lee directamente; conserva la protección de la URL de Neon |
| `POSTGRES_CONN_MAX_AGE` | `0` | Cierra la conexión al terminar cada petición; punto de partida para Free |

**Dejá `DATABASE_URL` sin definir.** Tiene prioridad sobre `POSTGRES_*` y el
parser actual no admite el sufijo con parámetros que entrega Neon. Con las
variables separadas, `config/settings.py` ya soporta PostgreSQL externo y SSL.

## 3. Crear el Web Service manual en Render

**No uses «New Blueprint».** Si lo aplicás, `render.yaml` aprovisiona una base
de Render llamada `casamiento-db` y un servicio web pago `1c-2g`. El archivo se
conserva como alternativa; al crear un Web Service manual no se aplica.

Subí el código a un repositorio privado conectado a Render. En **New → Web
Service**, seleccioná ese repositorio y configurá:

| Campo en Render | Valor |
| --- | --- |
| Runtime | `Python 3` |
| Instance Type | `Free` |
| Root Directory | Vacío si `manage.py` está en la raíz |
| Build Command | `bash build.sh && python manage.py migrate --noinput` |
| Start Command | `gunicorn config.wsgi:application -c gunicorn.conf.py` |
| Health Check Path | `/healthz/` |

Render Free no ofrece **Pre-Deploy Command** ni Shell/SSH. Por eso las
migraciones a Neon van al final del **Build Command**, después de instalar las
dependencias y ejecutar `collectstatic`. Se aplican solo las pendientes en
cada deploy. Si fallan, revisá el Build Log antes de continuar. No ejecutes
`seed_demo` ni copies la base local a Neon.

### Variables obligatorias

Además de las variables de Neon de arriba, cargá estas en **Environment**.
Usá [`.env.production.example`](../.env.production.example) como referencia;
no guardes secretos en Git. Generá `DJANGO_SECRET_KEY` con
`python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"`
en un entorno con Django instalado.

```text
PYTHON_VERSION=3.13.7
DJANGO_DEBUG=False
DJANGO_SECRET_KEY=<valor largo y aleatorio>
DJANGO_ALLOWED_HOSTS=casamiento-cami.onrender.com
DJANGO_CSRF_TRUSTED_ORIGINS=https://casamiento-cami.onrender.com
WEB_CONCURRENCY=1

R2_BUCKET=...
R2_ACCESS_KEY_ID=...
R2_SECRET_ACCESS_KEY=...
R2_ENDPOINT_URL=https://<account-id>.r2.cloudflarestorage.com
R2_REGION=auto
```

Un worker es un punto de partida para los 512 MB de Render Free. Con
`DJANGO_DEBUG=False` la aplicación **no arranca** si falta PostgreSQL o R2.
Render también rechaza `DJANGO_DEBUG=True`.

Reemplazá `casamiento-cami.onrender.com` por el host real. Render agrega su host
automáticamente si proporciona `RENDER_EXTERNAL_HOSTNAME`. Si usás un dominio
propio, agregalo a las dos variables (sin protocolo en `DJANGO_ALLOWED_HOSTS`,
con `https://` en `DJANGO_CSRF_TRUSTED_ORIGINS`).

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

## 4. Crear el primer administrador sin Shell de Render

Después de que termine el primer build, abrí `https://<tu-servicio>.onrender.com/healthz/`
y comprobá que devuelva `200`. Luego, desde la raíz del proyecto en **una nueva
ventana local de PowerShell**, con la `.venv` y las dependencias instaladas,
configurá los mismos destinos de Neon y R2. Reemplazá los valores de ejemplo.
Estas variables solo duran en esa ventana; no las guardes en un archivo de Git.

```powershell
Set-Location 'F:\Casamiento-Cami'
Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue

$env:DJANGO_DEBUG = 'False'
$env:DJANGO_ALLOWED_HOSTS = 'casamiento-cami.onrender.com'
$env:DJANGO_SECRET_KEY = .\.venv\Scripts\python.exe -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"

$env:POSTGRES_HOST = 'ep-solitary-dust-bdzt90bf.c-8.us-east-2.aws.neon.tech'
$env:POSTGRES_DB = 'neondb'
$env:POSTGRES_USER = 'neondb_owner'
$env:POSTGRES_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'Contraseña actual del rol de Neon' -AsSecureString)).Password
$env:POSTGRES_PORT = '5432'
$env:POSTGRES_SSLMODE = 'require'
$env:PGCHANNELBINDING = 'require'
$env:POSTGRES_CONN_MAX_AGE = '0'

$env:R2_BUCKET = 'casamiento-lucas-cami'
$env:R2_ACCESS_KEY_ID = Read-Host 'Access Key ID de R2'
$env:R2_SECRET_ACCESS_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Secret Access Key de R2' -AsSecureString)).Password
$env:R2_ENDPOINT_URL = 'https://988f03b964d5a8f92de6909a7935e3f0.r2.cloudflarestorage.com'
$env:R2_REGION = 'auto'

.\.venv\Scripts\python.exe manage.py shell -c "from django.db import connection; print(connection.vendor, connection.settings_dict['HOST'], connection.settings_dict['NAME'])"
.\.venv\Scripts\python.exe manage.py showmigrations album

.venv\Scripts\python manage.py shell -c "from django.db import connection; print(connection.vendor, connection.settings_dict['HOST'], connection.settings_dict['NAME'])"
.venv\Scripts\python manage.py showmigrations album
```

Confirmá que el destino impreso sea `postgresql`, tu host de Neon y tu base, y
que las migraciones figuren con `[X]`. Solo entonces ejecutá:

```powershell
.venv\Scripts\python manage.py createsuperuser
```

Django pide el usuario y la contraseña de forma interactiva. No pongas la
contraseña del admin en el Build Command ni en variables de Render. Entrá con
ese usuario en `https://<tu-servicio>.onrender.com/admin/` y cerrá la ventana de
PowerShell al terminar. Este flujo escribe en Neon, no en `db.sqlite3`.

Si querés verificar las credenciales de R2 antes de subir una foto, ejecutá
`.venv\Scripts\python manage.py check_storage` en ese mismo entorno: escribe, lee y borra un
objeto de prueba, pero no comprueba el acceso desde Render ni que el bucket
sea privado.

Creá una mesa de prueba desde el admin, sin imprimir ningún QR. Usá su enlace
para validar el flujo y retirá los datos de prueba antes de abrir el álbum a los
invitados.

## 5. Dominio estable

1. Agregar el dominio en Render y configurar DNS en Cloudflare.
2. Esperar el certificado TLS.
3. Actualizar `DJANGO_ALLOWED_HOSTS` y `DJANGO_CSRF_TRUSTED_ORIGINS` con el
   dominio definitivo, sin barra final.
4. Redeploy.
5. Verificar que `https://album.example.com/healthz/` devuelva `200` y que HTTP
   redirija a HTTPS.

Los QR definitivos se generan **solo después** de que esta URL sea la definitiva
y de completar la validación móvil.

## 6. Validación real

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
9. Recién entonces generar y probar el QR de cada mesa con la URL final.

## 7. Operación y seguridad

- Si se protege `/admin/` con Cloudflare Access en el dominio definitivo,
  deshabilitar el subdominio `onrender.com` una vez configurado ese dominio,
  para que la misma administración no siga expuesta en otra URL.
- No permitir borrados masivos accidentales desde el admin.
- Revisar la ventana de recuperación de Neon Free y hacer una copia de la base
  antes de migraciones importantes.
- Revisar logs de Render y alertas de errores 5xx.
- Mantener el token de R2 con el mínimo permiso necesario.
- Rotar `DJANGO_SECRET_KEY` solo con una ventana de mantenimiento.
- Render Free suspende el servicio tras 15 minutos sin tráfico; la primera
  visita puede tardar alrededor de un minuto. Neon también puede tener un
  arranque en frío. Probá el enlace en frío y probá varias subidas a la vez
  antes del evento. Revisá los límites de tráfico: Render puede suspender un
  servicio Free con mucho tráfico saliente hacia servicios externos, incluidos
  Neon y R2. El límite de 30 días de Render Postgres Free no aplica a Neon.
- No generar los QR hasta validar URL, móvil con datos, HEIC real y ZIP.
- Al actualizar desde una versión anterior a `0008_guest_quota_reservations`, si
  el álbum está en uso, cerrá las subidas y esperá a que terminen los envíos antes
  del deploy. La versión anterior no distinguía las reservas del cupo usado.

La generación desde el admin es síncrona. Si un ZIP grande supera el tiempo
de la petición, ejecutá el comando desde tu equipo con el mismo entorno
Neon/R2 del paso 4. El ZIP queda en R2 y se descarga desde el admin cuando esté
listo:

```powershell
.venv\Scripts\python manage.py export_originals --username usuario-admin
```

La generación necesita espacio temporal para el ZIP completo; la descarga
desde R2 no. Probá un volumen representativo antes del evento. No apliques una
regla de expiración automática al prefijo `exports/`: podría borrar el ZIP
vigente. `cleanup_exports --dry-run` muestra qué exportaciones no vigentes se
limpiarían.
