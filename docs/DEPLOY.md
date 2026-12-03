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

Producción arranca **vacía**. No ejecutar `seed_demo` en producción: ese comando
crea las dos mesas locales de prueba.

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

Opción recomendada: usar el `render.yaml` del repositorio como Blueprint.
También se puede crear un Web Service manual con:

- Runtime: Python.
- Build Command: `bash build.sh`
- Start Command: `gunicorn config.wsgi:application -c gunicorn.conf.py`
- Health Check Path: `/healthz`

`build.sh` instala dependencias, ejecuta `collectstatic` y aplica migraciones.
Para una base grande o varios servicios, mover las migraciones a un
`preDeployCommand` y ejecutarlas una sola vez.

### Variables obligatorias

Ver `.env.production.example`. Las críticas son:

```text
DJANGO_DEBUG=False
DJANGO_SECRET_KEY=<valor largo y aleatorio>
DJANGO_ALLOWED_HOSTS=album.example.com,<servicio>.onrender.com
DJANGO_CSRF_TRUSTED_ORIGINS=https://album.example.com,https://<servicio>.onrender.com

POSTGRES_DB=...
POSTGRES_USER=...
POSTGRES_PASSWORD=...
POSTGRES_HOST=...
POSTGRES_PORT=5432
POSTGRES_SSLMODE=require

R2_BUCKET=...
R2_ACCESS_KEY_ID=...
R2_SECRET_ACCESS_KEY=...
R2_ENDPOINT_URL=https://<account-id>.r2.cloudflarestorage.com
R2_REGION=auto
```

Con `DJANGO_DEBUG=False` la aplicación **no arranca** si falta PostgreSQL o R2.
Esto es intencional para evitar que producción use SQLite o el disco efímero de
Render por error.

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
Cloudflare acepta hasta 100 MB; dejamos margen para el envelope multipart.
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

No crear las 8 mesas ni generar QR todavía. Primero validar el flujo completo.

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
5. Probar un acceso anónimo directo al bucket: debe devolver `403` o `404`.
6. Subir un HEIC real de iPhone con datos móviles, sin Wi-Fi.
7. Generar y descargar el ZIP desde el admin; verificar el manifiesto y los
   hashes SHA-256.
8. Guardar manualmente el ZIP en Drive.
9. Recién entonces generar y probar los ocho QR con la URL final.

## 6. Operación y seguridad

- Proteger `/admin/` con Cloudflare Access o una allowlist.
- No permitir borrados masivos accidentales desde el admin.
- Activar backups/PITR de PostgreSQL.
- Revisar logs de Render y alertas de errores 5xx.
- Mantener el token de R2 con el mínimo permiso necesario.
- Rotar `DJANGO_SECRET_KEY` solo con una ventana de mantenimiento.
- No usar el plan gratuito de Render para el evento: los servicios gratuitos se
  suspenden por inactividad y las bases gratuitas tienen vencimiento.
- No generar los QR hasta validar URL, móvil con datos, HEIC real y ZIP.
