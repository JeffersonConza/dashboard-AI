# Panel de Uso de Tokens y Cuotas (`/usage`)

Panel web local en FastAPI para consultar y visualizar el porcentaje de cuota disponible reportado por **`/usage`** en **Antigravity CLI (`agy`)** y **Claude Code (`claude`)**.

![Vista del Panel](Vista.png)

Con el tema de temporada (Navidad y Janucá):

![Panel con el tema de Navidad y Janucá](Vista-temporada.png)

## Instalación rápida (Quickstart)

```bash
# 1. Clonar el repositorio
git clone https://github.com/JeffersonConza/dashboard-AI.git
cd dashboard-AI

# 2. Instalar dependencias Python
pip install -r requirements.txt

# 3. (Opcional) Copiar la plantilla de configuración
cp config.example.json config.json

# 4. Iniciar el servidor
./start.sh
```

Abre tu navegador en `http://localhost:8080`.

## Características principales

- **Interfaz minimalista con modo claro / oscuro**: alterna entre tema claro y oscuro desde el botón superior (guarda tu preferencia en `localStorage` o sigue la preferencia del sistema `prefers-color-scheme`).
- **Temas de temporada**: decoración sobre el modo claro u oscuro que cambia sola según la fecha: Año Nuevo (30 dic – 2 ene), San Valentín (10 – 14 feb), Carnaval (lunes y martes, según Pascua), Halloween (24 – 31 oct), Día de los Difuntos (1 – 2 nov) y Navidad y Janucá (1 – 29 dic, más las noches de Janucá que caigan fuera). Si coinciden dos, gana la más corta; fuera de esas fechas el panel se ve normal. En **Configurar → Este navegador** se puede fijar una temporada o elegir «Sin tema». Los colores de estado de las cuotas no cambian y se respeta `prefers-reduced-motion`.
- **Actualización al abrir**: al abrir el panel (doble clic en el lanzador o recarga) se consultan ambos CLIs automáticamente, salvo que las dos capturas tengan menos de 1 minuto.
- **Cuenta regresiva**: bajo el título se muestra una pequeña barra animada con el tiempo restante para la próxima actualización automática (se reinicia tras cada actualización general).
- **Botones independientes**: el **Actualizar** de cada tarjeta y el botón ↻ de la barra superior solo consultan su asistente; el botón general consulta ambos.
- **Barra del límite más ajustado**: destaca arriba el límite con menos cuota disponible entre los que tienen consumo (a igualdad, el que se recupera antes), con su % disponible, cuándo se recupera y si vas con «Ritmo alto». Los límites al 100 % no aparecen: su reinicio no devuelve nada. Si una captura quedó vieja (reinicio ya cumplido), pide actualizar.
- **Avisos de cuota baja**: por debajo del 20 % la barra se tiñe de rojo y por debajo del 10 % pasa a «Cuota crítica». El título de la pestaña (`⚠ 3,2% Antigravity Gemini · semanal — …`) y el favicon (círculo del color del tono con el % disponible) avisan aunque el panel esté en segundo plano.
- **Notificación opcional**: en **Configurar → Este navegador** puedes pedir una notificación del navegador cuando un límite baje del 10 %. Avisa una vez por límite (una captura fallida no hace que se repita) y vuelve a avisar si se recupera y cae de nuevo.
- **Estándar unificado entre ambos asistentes**:
  - Muestra primero la cuota actual (`Límite de 5 horas`) y luego la semanal (`Límite semanal`).
  - Grupos normalizados (`Modelos Gemini`, `Modelos Claude y GPT`, `Modelos Claude`).
  - Horas en formato **12h `am/pm`** (solo hora y minutos, sin segundos) y tiempos restantes en horas/minutos (o días/horas si superan 24h), sin mostrar región horaria.
- **Privacidad**: sanea correos electrónicos y metadatos de cuenta tanto en la caché (`.cache/last_snapshot.json`) como en las salidas capturadas de `/usage`.
- **Desplegables colapsados por defecto**: salida limpia de `/usage` de cada CLI y, en Claude Code, desglose por modelo y consejos de uso.
- **Resumen superior (KPI)**: cuota de 5 horas más baja (cuál es y cuándo se reinicia), ritmo semanal (si vas holgado o ajustado respecto al tiempo transcurrido), tokens totales y racha de Claude Code. Cada tarjeta avisa si su dato viene de una captura fallida o es más antiguo de lo esperado.
- **Tendencia de cuotas**: gráfico del % disponible de cada límite (5 horas y semanal) en las últimas 24 h o 7 días, con tooltip al pasar el cursor y tabla de datos. Se alimenta del historial local `.cache/history.jsonl` (una línea por captura correcta, solo números; se recorta a 30 días).
- **Predicción de agotamiento**: si al ritmo reciente un límite se acaba antes de reiniciarse, su barra lo indica («A este ritmo se agota hacia las 4:30 pm»). Usa los últimos 90 min para los límites de 5 horas y las últimas 24 h para los semanales; sin datos suficientes no muestra nada.
- **Imprimir o guardar en PDF**: sale en tema claro, sin botones ni comandos (así no aparecen los IDs de sesión) y con las tarjetas sin cortar.
- **Límites ampliados**: si Claude Code marca un límite con «2x», la tarjeta lo muestra junto a su nombre.
- **Exportar historial**: en **Tendencia de cuotas → Ver tabla de datos** se descargan los últimos 30 días en CSV.
- **Actividad de Claude Code**: mapa de calor, rachas, sesiones y tokens acumulados de la pestaña Stats de `/usage`, además del desglose por modelo, consejos y tablas «% del uso» (p. ej. Skills).
- **Créditos de ElevenLabs (opcional)**: si el CLI `elevenlabs` está instalado y con sesión iniciada, una tarjeta muestra los créditos del mes, el % disponible y cuándo se reinician. Se consulta como mucho una vez por hora (su botón **Actualizar** lo hace al momento) y solo se guardan plan, créditos y fecha de reinicio. Si una consulta falla, mantiene el último dato con su fecha. Avisa por debajo del 10 % si activas las notificaciones; no entra en la barra del límite más ajustado, la tendencia ni los consejos de Lumina.
- **Comandos de reanudación** (`agy --conversation=…`, `claude --resume …`) que se copian con un clic.
- **Lumina**: mascota que refleja el estado y el ritmo de las cuotas (holgada, baja, crítica, ritmo alto o error de captura), avisa por iniciativa propia ante cambios importantes y da consejos por grupo de modelos con acciones rápidas (tecla `C`; lista de atajos con `?`). Se puede ocultar o desactivar sus atajos desde **Configurar → Este navegador**; oculta, se pausa, no suena y sus atajos de teclado no hacen nada.
- **Tarjetas compactas**: con más de 3 modelos, el grupo se pliega en «N modelos»; los cambios de código se muestran como `+710 / −12` y la duración de la captura en segundos enteros. Cuando Antigravity informa `Quota available` (no da hora de reinicio), se muestra «Sin reinicio pendiente».

## Requisitos

- Python 3.10+ (dependencias en `requirements.txt`: `fastapi`, `uvicorn`, `pydantic`).
- `agy` (Antigravity CLI) y/o `claude` (Claude Code) instalados y autenticados en el entorno (Linux o WSL).

## Inicio rápido en Windows (doble clic)

En la carpeta del proyecto:

- **`Abrir Panel AI.vbs`**: con doble clic enciende el servidor dentro de WSL (distro predeterminada) si aún no estaba activo, sin consola visible, y abre `http://localhost:8080` en tu navegador. El servidor queda corriendo en un `wsl.exe` oculto (`scripts/panel-ctl.sh run`), así WSL no apaga la distro por inactividad.
- **`Detener Panel AI.vbs`**: detiene limpiamente el servidor iniciado por los lanzadores o por `panel-ctl.sh`. Si el panel se abrió con `./start.sh`, avisa y no lo toca: ciérralo desde esa terminal.
- **`Instalar Acceso Directo.bat`**: menú opcional para crear un acceso directo en el Escritorio o activar/desactivar el inicio automático en segundo plano al iniciar sesión en Windows. El inicio automático **no** se activa por defecto.

Los lanzadores usan la distro predeterminada de WSL (`wsl -l -v` la marca con `*`) y el puerto `8080`.
Si el panel ya corre en un puerto cercano (`8081`–`8085`), abren o detienen ese.
Para otros valores, ejecuta
`powershell -File scripts\launch.ps1 -Action start -Distro Ubuntu -Port 9090`.

Si algo falla, se muestra un aviso: puerto ocupado por otro programa, servidor que no
responde a tiempo, etc. El registro del servidor está en `.cache\server.log`.

## Inicio rápido en terminal WSL

En primer plano:

```bash
./start.sh
```

Luego abre `http://localhost:8080` (puedes cambiar el puerto con `PORT=9090 ./start.sh`).

Para controlarlo en segundo plano desde WSL:

```bash
scripts/panel-ctl.sh start   # inicia en segundo plano
scripts/panel-ctl.sh run     # ejecuta en primer plano (usado por los lanzadores de Windows)
scripts/panel-ctl.sh status  # muestra el estado actual
scripts/panel-ctl.sh stop    # detiene el servidor
```

Acepta `PORT` y `HOST` como variables de entorno (`PORT=9090 scripts/panel-ctl.sh start`).
Guarda el PID en `.cache/server-<puerto>.pid` y el registro en `.cache/server.log`.

| Código de salida | Significado |
|---|---|
| `0` | Correcto (incluye «ya estaba en marcha» y «no estaba en marcha») |
| `1` | Falló el arranque, o `status`: detenido |
| `2` | Uso o `PORT` no válidos |
| `3` | El puerto está ocupado por otro programa que no es el panel |
| `4` | `stop`: el panel responde, pero no lo inició este script (p. ej. `./start.sh`) |

## Configuración (`config.json`)

Puedes editar los IDs de conversación/sesión desde el botón **Configurar** en el panel web o directamente en `config.json`.
Las opciones de **Este navegador** (tema de temporada, Lumina visible, atajos de teclado de Lumina y notificaciones críticas) se guardan en `localStorage`, no en `config.json`.

- `antigravity_conversation_id`: ID para retomar con `agy --conversation=<id>`.
- `claude_session_id`: ID para retomar con `claude --resume <id>`.
- `workdir`: Directorio de trabajo desde donde se ejecutan los CLIs (debe existir; se guarda como ruta absoluta).
- `auto_refresh_seconds`: Intervalo automático en segundos (`0` = manual). Los valores de `1` a `29` se suben a `30`; el máximo es `86400` (la API rechaza valores mayores o negativos).

Si `config.json` está dañado, el panel lo avisa y, al guardar, conserva el original como `config.json.bak-<fecha>`.

Los IDs admiten hasta 128 caracteres: letras, números, `.`, `_`, `:` y `-`. No pueden empezar por `-`
(así no se pueden colar opciones del CLI como `--dangerously-skip-permissions`).

## Endpoints principales

- `GET /`: Interfaz web del panel.
- `GET /api/status`: Devuelve la configuración actual y el último snapshot guardado en `.cache/last_snapshot.json`.
- `POST /api/refresh?provider=all|antigravity|claude|elevenlabs`: Ejecuta `/usage` en PTY en vivo (o consulta los créditos de ElevenLabs) y actualiza el snapshot.
- `GET /api/history?hours=24`: Historial del % disponible por límite (de 1 h a 30 días).
- `GET /api/history.csv?hours=720`: el mismo historial en CSV.
- `GET /api/config` y `POST /api/config`: Lee o actualiza `config.json`.

Si se pide una actualización mientras otra del mismo CLI está en curso, se espera
a esa captura en lugar de lanzar una segunda.

En Antigravity solo vale el panel que termina en `esc Close` al pie de la pantalla; uno
viejo que siga en el historial se ignora. La sesión reanudada de Claude Code puede contener en su historial textos del propio
panel (`% used`, `esc to close`…). Por eso la captura solo lee el panel anclado al pie
de la pantalla e ignora lo que hay encima.

## Seguridad

- Por defecto escucha solo en `127.0.0.1`. Los endpoints `POST` lanzan `agy`/`claude`
  y modifican `config.json`, por eso el servidor rechaza peticiones con una cabecera
  `Host` ajena (DNS rebinding) y `POST` desde otro origen (CSRF).
- Para abrirlo desde otro nombre de host, añádelo con
  `DASHBOARD_ALLOWED_HOSTS=mi-host ./start.sh`.
- `HOST=0.0.0.0` lo expone a la red **sin autenticación**: úsalo solo en redes de confianza.

## Pruebas

Se ejecutan también en GitHub Actions con cada push (`.github/workflows/tests.yml`). No tocan tu `config.json` ni `.cache`.

```bash
bash -n scripts/panel-ctl.sh
python3 -m pytest test_dashboard.py -v
node --check static/app.js
node --check static/trends.js
node --check static/seasons.js
node --check static/festive.js
```

## Licencia

Distribuido bajo la Licencia MIT. Para más detalles, consulta el archivo [LICENSE](LICENSE).
