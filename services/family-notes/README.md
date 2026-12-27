# Diario privado

Desde Inicio, abre **Diario** (`/family-notes`). Selecciona quién escribe, ajusta la fecha si hace falta y pulsa **Guardar entrada**. La fecha inicial corresponde a Madrid. La página muestra las últimas 20 entradas por orden de guardado y necesita JavaScript para guardar.

**Descargar todo en JSON** (`/family-notes/export.json`) obtiene todas las entradas en orden de guardado, con autor, fecha, texto completo y marca de creación UTC. Guarda el archivo en un lugar privado: es texto sin cifrar. Se puede consultar sin el portal; no hay importación automática.

Los dos botones indican autoría, no sustituyen al inicio de sesión. Los administradores conservan acceso completo. Para dar acceso a otra cuenta existente, abre **Permisos** (`/permissions`), marca **Diario** (`family-notes`) para esa cuenta y guarda sin cambiar sus demás permisos. El diario no crea ni modifica cuentas ni asigna roles o permisos automáticamente; los reinicios respetan las concesiones y revocaciones manuales. La base SQLite queda en una carpeta privada con permisos restringidos bajo `/data/enriqwe-state/family-notes/family-notes.sqlite3`.

## Audio asíncrono

En la misma página, **Grabar audio → Parar** o selecciona un archivo. Añade texto si quieres y pulsa **Guardar entrada**. Espera la confirmación de subida; después puedes cerrar la web. Al volver o recargar verás Pendiente, Transcribiendo, Transcrito o Error. Tras una transcripción correcta, el audio se elimina de la base activa y la entrada lo indica; si falla, queda adjunto. La transcripción se añade al final del texto de esa entrada, no crea otra. Si el MiniPC está apagado, la cola espera. La grabación necesita HTTPS y permiso de micrófono. No se usa reconocimiento del navegador.

- `POST /family-notes/audio` requiere la sesión, permiso y CSRF del diario. Guarda en una transacción la nota y su adjunto original en la tabla adicional `voice` de la misma SQLite privada del volumen Fly. No modifica filas de cuentas o permisos. Una clave por selección permite repetir la misma subida tras un fallo de confirmación, no deduplica selecciones nuevas.
- Máximo 12 MiB por audio y 128 MiB de adjuntos en total, con reserva de espacio libre. WAV, WebM, M4A, Ogg o MP3: validación inicial de MIME y firma, decodificación completa en el MiniPC. Solo una pista de audio, sin vídeo, máximo 5 minutos para transcribir. Si falla, el adjunto se conserva para el siguiente intento; después del fallo definitivo no tiene caducidad ni hay botón para borrarlo. Tras el éxito, el BLOB se vacía y SQLite `secure_delete` está activo. Verificar capacidad y retención de snapshots/copias antes de publicar.
- Los usuarios con acceso al diario pueden descargar el audio mientras esté pendiente, en proceso o con error; tras el éxito, la ruta devuelve 404. El JSON conserva el estado, pero no incluye el binario ni una ruta después de borrarlo. No hay cifrado extremo a extremo: el portal ve audio y texto mientras se procesa. Flask puede usar temporales de petición que se cierran al terminar. No habilitar trazas de cuerpos, cabeceras o variables de entorno. El transcriptor opera en memoria sin crear archivos de audio. Los snapshots o copias anteriores podrían conservar bloques antiguos; su ciclo de vida no se ha verificado.

### Activación posterior (no automática)

Confirmar antes de activar que `https://enriqwe.es` sirve el portal correcto sin redirecciones, que admite el tamaño configurado y que se acepta el impacto del tráfico y los despertares de Fly. El proceso consulta por HTTPS saliente cada 120 segundos en reposo; puede impedir el autoapagado. No requiere abrir puertos, VPN ni una API de STT externa.

1. Generar mediante un gestor seguro un secreto exclusivo de 32 bytes aleatorios, codificado como 64 caracteres hexadecimales minúsculos. Inyectarlo solo en el proceso local como `JOURNAL_WORKER_TOKEN`; configurar en el servidor solo `JOURNAL_WORKER_SHA256` (SHA-256 hexadecimal del texto ASCII de esos 64 caracteres). No usar contraseñas de usuarios, argumentos CLI ni ficheros versionados. Sin hash válido el consumo se rechaza. Rotar el par si se sospecha exposición.
2. En el MiniPC, con el modelo multilingüe `small` ya en caché, faster-whisper 1.2.1, CTranslate2 4.8.3 y PyAV 18.1.1 o posterior (18.1.0 está retirada por corrupción de memoria al decodificar ciertos diseños de canales), ejecutar `python -B voice_worker.py` bajo una cuenta restringida y supervisada. `--once` consulta una vez. No se incluye en la imagen del portal. Solo recibe el audio reclamado y un identificador de reserva; no recibe sesión, autor, texto ni acceso al historial. No sigue redirecciones. Decodifica localmente y transcribe en español, CPU INT8, sin descargas ni alternativa en nube.
3. `POST /family-notes/audio/claim` reserva en exclusiva durante 15 minutos. `POST /family-notes/audio/finish` acepta únicamente el resultado de esa reserva; repetir el mismo envío no duplica texto. Hay hasta tres intentos por trabajo, con espera de un minuto tras un fallo transitorio; las reservas vencidas se recuperan al consultar. Verificar con audio sintético y asignación manual antes de usar datos reales.

## Verificación local

Usar este directorio como contexto, no la raíz del repositorio. El overlay valida los hashes del portal de producción fijado, que ya incluye la tarjeta y el registro del diario. No modifica `dashboard_server.py` ni `auth_core.py`; exige que la integración siga presente y que el arranque no ejecute el seed de usuarios. El arranque conserva los roles y permisos persistidos; el comando de inicio se mantiene. Se requiere acceso local a la imagen base fijada en el Dockerfile.

```sh
docker build --network=none --pull=false -t private-journal:local-check .
docker run --network none --read-only --tmpfs /tmp --tmpfs /data -e DASHBOARD_AUTH_DIR=/tmp/isolated --rm -i --entrypoint python private-journal:local-check -B - < smoke_container.py
```

La prueba de contenedor usa sistemas de archivos temporales sin montajes del host. Comprueba el panel, los permisos y las escrituras simultáneas. No ejecutes el script directamente en el host.

Para pytest, usa un entorno aislado con Flask 3.1.3, tzdata, pytest, Playwright y Chromium. Define `PORTAL_SOURCE` como la carpeta de extracción local de `dashboard_server.py` y `auth_core.py` de la imagen base verificada, fuera del repositorio. Si el navegador no está en la ubicación predeterminada de Playwright, define `CHROMIUM` con la ruta del ejecutable. Ejecuta `python -B -m pytest -p no:cacheprovider -q test_notes.py`. Las pruebas usan bases temporales y conectan Chromium al cliente Flask sin exponer un servidor.

Para incluir el audio, ejecutar `python -B -m pytest -p no:cacheprovider -q test_notes.py test_audio.py test_voice_local.py`. Con `VOICE_SMOKE=1` en Windows y las dependencias locales del transcriptor, las pruebas también sintetizan voz española con SAPI en memoria, suben desde Chromium al cliente Flask aislado y ejecutan el consumidor real con transporte HTTPS sustituido por ese cliente. Se bloquean y cuentan los intentos Python de conexión y resolución. No verifica la red real, TLS de producción ni un micrófono físico.

## Publicación

`fly.toml` refleja la configuración existente de producción de `enriqwe-hub`; no crea un entorno nuevo. Antes de reutilizarlo en otro despliegue, comprueba que sigue coincidiendo con Fly. Desde este directorio:

```sh
fly config validate --config fly.toml
fly deploy --config fly.toml --app enriqwe-hub --local-only --ha=false --yes
```
