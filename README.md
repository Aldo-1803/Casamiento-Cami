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

Para probar los selectores de cámara y galería en un navegador (opcional):

```powershell
python -m pip install playwright
python -m playwright install chromium
$env:RUN_BROWSER_TESTS = '1'
python manage.py test album.tests.test_upload_browser
Remove-Item Env:RUN_BROWSER_TESTS
```

Estas pruebas simulan la captura del archivo y la cancelación; no usan una
cámara real.

La suite de Django cubre, entre otros:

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

En **Panel de los novios → Configuración del álbum** podés:

- Cargar la **fecha del casamiento**. Si la dejás vacía, no se muestra en la portada.
- Cambiar el **máximo total de fotos por invitado** (1–20; inicial 5).
- Fijar el **número máximo de mesa** al crear o renumerar mesas desde el admin.
  Si lo dejás vacío (por defecto), no hay tope configurado. Bajar el máximo
  no cambia las mesas guardadas ni invalida sus enlaces o QR.
- Abrir o cerrar las subidas.
- Publicar o despublicar la galería.
- Ver la fecha de publicación.

Aprobar fotos, publicar la galería y cerrar subidas son acciones independientes.
El botón **Ver álbum** de la portada abre la galería sin QR. Para subir fotos,
los invitados siguen entrando con el QR de su mesa.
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
- Las subidas en curso reservan lugares por lote. Cada foto guardada convierte
  su reserva en un descuento; las fallidas liberan sus lugares al cerrar el lote.
- Si un proceso de subida se interrumpe, los lugares pendientes dejan de
  reservarse 15 minutos después de reservar el lote o guardar su última foto.
  Una subida que intenta guardar después del vencimiento no puede usar la reserva.
- Aprobar o rechazar una foto en el admin no devuelve cupo.
- Reservar, guardar una foto y ajustar el cupo se coordinan por invitado en la
  base de datos. No se mantiene el bloqueo durante el guardado de archivos.
- Otro navegador u otro dispositivo obtiene un invitado nuevo.

Las fotos existentes antes de la migración de cupo se conservan y no se imputan
al cupo de ningún invitado nuevo.

En **Admin → Invitados**, con permiso de cambiar invitados, podés **Reiniciar
cupo** o **Devolver lugares** para un invitado. El reinicio pone el usado en cero
y conserva las reservas en curso, sus fotos y sus estados. Antes de confirmar,
el panel muestra fotos guardadas, lugares usados, reservas vigentes y vencidas
(si hay). El **Historial** registra quién ajustó el cupo, cuándo y cuánto cambió.
El contador previo a esta versión se conserva: no se puede identificar una
reserva vieja restando las fotos del contador, porque las fotos borradas también
pudieron consumir cupo. Devolvé solo los lugares de un descuento verificado.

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
  desde tu equipo con el [entorno Neon/R2 de producción](docs/DEPLOY.md#4-crear-el-primer-administrador-sin-shell-de-render)
  y descargalo luego desde el admin. Los originales pueden
  conservar metadatos como la ubicación.
- Los novios guardan manualmente una copia en su Drive.

Limpieza de ZIP no vigentes:

```powershell
python manage.py cleanup_exports --days 7 --dry-run
python manage.py cleanup_exports --days 7
```

## Producción: Render Free + Neon Free + R2

Creá un Web Service manual siguiendo [`docs/DEPLOY.md`](docs/DEPLOY.md). No
apliques `render.yaml`: ese Blueprint crea una base de Render y un servicio web
pago. El despliegue manual usa PostgreSQL externo en Neon y R2 privado para
fotos y ZIP.

Con `DJANGO_DEBUG=False` la aplicación **no arranca** si falta PostgreSQL o R2.
Esto evita un fallback silencioso a SQLite o al disco efímero de Render.

Las variables `POSTGRES_*` y R2 están en [`.env.production.example`](.env.production.example).
No definas `DATABASE_URL` para Neon. En Render Free, el build aplica las
migraciones; el primer administrador se crea desde una terminal local que
apunta a Neon, porque Render Free no tiene Shell.

`seed_demo` está limitado al desarrollo local. Los QR definitivos se crean
después de validar la URL estable y el flujo completo.

## HEIC / HEIF y validación pendiente

`pillow-heif` convierte HEIC/HEIF a JPEG para la galería. La suite usa un HEIC
sintético y el ZIP conserva el archivo original. **Falta validar con un HEIC
real de iPhone**, desde un celular con datos móviles y sin Wi-Fi.

## Antes de generar los QR

No generar los QR definitivos hasta completar:

1. Dominio final con HTTPS y variables de producción.
2. Subida real y persistencia tras reiniciar Render.
3. Celular real con datos móviles.
4. HEIC real de iPhone.
5. Generación y descarga del ZIP desde el admin, con hashes verificados.

Después, en **Admin → Mesas**, usá **Descargar QR** para cada mesa guardada y
escaneá todos los PNG antes de imprimirlos. **Abrir** y **Copiar enlace** usan
la misma URL de invitados que el QR. Editar el número o la misión no cambia el
enlace. La copia definitiva del ZIP se guarda manualmente en Drive.

## Notas de seguridad

- No se sirve `MEDIA_URL`.
- El storage privado no genera URLs.
- El bucket R2 no tiene listado ni acceso público.
- La cookie es `HttpOnly` y usa `Secure` cuando `DJANGO_DEBUG=False`.
- El servidor valida y reserva el cupo acumulado en cada request.
- Los originales no se exponen a los invitados.
- El ZIP solo lo genera y descarga un administrador autorizado.
- Proteger `/admin/` con Cloudflare Access o una allowlist.
- Revisar los límites de los planes Free, la recuperación de Neon y el arranque en frío antes del evento.
