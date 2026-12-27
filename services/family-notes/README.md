# Diario privado

Desde Inicio, abre **Diario** (`/family-notes`). Selecciona quién escribe, ajusta la fecha si hace falta y pulsa **Guardar entrada**. La fecha inicial corresponde a Madrid. La página muestra las últimas 20 entradas por orden de guardado y necesita JavaScript para guardar.

**Descargar todo en JSON** (`/family-notes/export.json`) obtiene todas las entradas en orden de guardado, con autor, fecha, texto completo y marca de creación UTC. Guarda el archivo en un lugar privado: es texto sin cifrar. Se puede consultar sin el portal; no hay importación automática.

Los dos botones indican autoría, no sustituyen al inicio de sesión. Los administradores conservan acceso completo. Para dar acceso a otra cuenta existente, abre **Permisos** (`/permissions`), marca **Diario** (`family-notes`) para esa cuenta y guarda sin cambiar sus demás permisos. El diario no crea ni modifica cuentas ni asigna roles o permisos automáticamente; los reinicios respetan las concesiones y revocaciones manuales. La base SQLite queda en una carpeta privada con permisos restringidos bajo `/data/enriqwe-state/family-notes/family-notes.sqlite3`.

## Verificación local

Usar este directorio como contexto, no la raíz del repositorio. El overlay añade el módulo y su plantilla, e integra el acceso en el portal. Verifica los hashes fijados de `dashboard_server.py` y `auth_core.py`, y exige que cada ancla aparezca exactamente una vez. El arranque no crea ni modifica cuentas, no concede permisos automáticamente y conserva los roles persistidos; el comando de inicio se mantiene. Se requiere acceso local a la imagen base fijada en el Dockerfile.

```sh
docker build --network=none --pull=false -t private-journal:local-check .
docker run --network none --read-only --tmpfs /tmp --tmpfs /data -e DASHBOARD_AUTH_DIR=/tmp/isolated --rm -i --entrypoint python private-journal:local-check -B - < smoke_container.py
```

La prueba de contenedor usa sistemas de archivos temporales sin montajes del host. Comprueba el panel, los permisos y las escrituras simultáneas. No ejecutes el script directamente en el host.

Para pytest, usa un entorno aislado con Flask 3.1.3, tzdata, pytest, Playwright y Chromium. Define `PORTAL_SOURCE` como la carpeta de extracción local de `dashboard_server.py` y `auth_core.py` de la imagen base verificada, fuera del repositorio. Si el navegador no está en la ubicación predeterminada de Playwright, define `CHROMIUM` con la ruta del ejecutable. Ejecuta `python -B -m pytest -p no:cacheprovider -q test_notes.py`. Las pruebas usan bases temporales y conectan Chromium al cliente Flask sin exponer un servidor.

## Publicación

`fly.toml` refleja la configuración existente de producción de `enriqwe-hub`; no crea un entorno nuevo. Antes de reutilizarlo en otro despliegue, comprueba que sigue coincidiendo con Fly. Desde este directorio:

```sh
fly config validate --config fly.toml
fly deploy --config fly.toml --app enriqwe-hub --local-only --ha=false --yes
```
