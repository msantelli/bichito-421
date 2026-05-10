# Setup en Windows + atajo de teclado

*[Read in English](setup-windows.en.md)*

Guía paso a paso para dejar `obsidian-agent --from-voice` colgado de un atajo de teclado global. Asume Windows 10/11, PowerShell 5.1+ (la que viene de fábrica). Para otras plataformas, todavía no — ver [`cross-platform.es.md`](cross-platform.es.md).

## 1. Prerequisitos

| Herramienta | Cómo instalarla | Para qué |
|---|---|---|
| **Python ≥3.11** | [python.org](https://www.python.org/downloads/) o `winget install Python.Python.3.13` | Correr el agente. |
| **Obsidian** (desktop) | [obsidian.md](https://obsidian.md/) o `winget install Obsidian.Obsidian` | El CLI `obsidian.com` viene con la instalación. |
| **ffmpeg** | `winget install Gyan.FFmpeg` | Captura del micrófono vía dshow (solo `--from-voice`). |
| **whisper.cpp** + modelo | Build local; ver [whisper.cpp README](https://github.com/ggerganov/whisper.cpp). El default del agente apunta a `C:\whisper.cpp-vulkan\whisper-cli.exe` con el modelo `ggml-large-v3-turbo.bin`. | Transcripción local en español (solo `--from-voice`). |
| **llama.cpp** | Build local con tu backend (CUDA / Vulkan / Metal). Default del agente: `C:\llama.cpp\llama-server.exe`. | Inferencia LLM local. |
| **Qwen3-8B GGUF** | `unsloth/Qwen3-8B-GGUF` (`Qwen3-8B-UD-Q5_K_XL.gguf` por default) — `llama-server` lo descarga automáticamente la primera vez. | Modelo del agente. |

Los paths por default son los que tiene cableados el repo. Todos se pueden sobrescribir con variables de entorno (ver [README → Variables de entorno](../README.md#variables-de-entorno)) — no necesitás respetar las ubicaciones exactas.

## 2. Instalar el agente

```powershell
git clone https://github.com/<tu-usuario>/obsidian-agent.git
cd obsidian-agent
pip install -e .
```

Verificá que arrancó bien:

```powershell
obsidian-agent --list-tools
```

Debería imprimir el catálogo de tools. Si dice "no se reconoce el término 'obsidian-agent'", reabrí PowerShell — Python agrega `Scripts\` al PATH al instalar pero las sesiones abiertas previas no lo ven.

## 3. Probar el flujo de voz manualmente

Antes de atarlo a un hotkey, confirmá que las piezas hablan entre sí:

```powershell
# Terminal 1 — llama-server en foreground
& .\scripts\start-llama.ps1

# Terminal 2 — agente (con Obsidian abierto)
obsidian-agent --list-mics                                # ver mics disponibles
$env:OBSIDIAN_AGENT_MIC = "Nombre exacto de tu mic"       # ej. "Microphone (USB Audio)"
obsidian-agent --from-voice --seconds 5                   # decí algo durante 5 seg
```

Sin la variable o un `--mic NAME`, el agente lista los mics disponibles y sale. Para que la config persista entre sesiones, ver [persistir las env vars](#persistir-las-env-vars).

Si `--from-voice` falla con `ffmpeg no está en el PATH`, ver [troubleshooting](#troubleshooting).

## 4. Wrapper script para el hotkey

`scripts/start-obsidian-agent.ps1` es un wrapper pensado para sobrevivir el caso clásico en que la sesión de PowerShell se abrió antes de instalar las herramientas y arrastra un PATH viejo. Por default invoca `obsidian-agent --from-voice`; si le pasás argumentos los reenvía tal cual.

Copialo a tu home:

```powershell
Copy-Item .\scripts\start-obsidian-agent.ps1 $env:USERPROFILE\
```

Probá que corre standalone:

```powershell
& $env:USERPROFILE\start-obsidian-agent.ps1
```

Deberías ver el prompt `▶▶▶  HABLÁ AHORA — Enter para parar`.

## 5. Asignar el atajo de teclado

Dos caminos. **Opción B** no requiere PowerToys; **Opción A** integra con tu config de PowerToys si ya la usás.

### Opción A — PowerToys Keyboard Manager (≥0.78)

1. PowerToys Settings → **Keyboard Manager** → enable → **Remap a shortcut** → **Add shortcut**.
2. **Select**: presioná tu combinación (por ejemplo `Ctrl+Alt+V`).
3. **Action**: cambiá de `Send key/shortcut` a **Run Program**.
4. Completá:
   - **App**: `C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe`
   - **Args**: `-NoExit -File C:\Users\<vos>\start-obsidian-agent.ps1`
   - **Start in**: `C:\Users\<vos>` (o cualquier dir; evitá System32).
   - **If running**: "Start a new instance".
5. **Save**. Probalo desde cualquier ventana.

### Opción B — Atajo nativo de Windows (sin PowerToys)

1. Click derecho en el escritorio → **Nuevo → Acceso directo**.
2. **Ubicación**: `powershell.exe -NoExit -File C:\Users\<vos>\start-obsidian-agent.ps1`
3. Nombre: `Obsidian voice agent` (o el que prefieras).
4. **Movelo** a `%APPDATA%\Microsoft\Windows\Start Menu\Programs\` o dejalo en el escritorio. Windows solo respeta el campo "Tecla de método abreviado" si el `.lnk` vive en una de esas dos ubicaciones.
5. Click derecho en el `.lnk` → **Propiedades** → pestaña **Acceso directo** → click en **Tecla de método abreviado** → presioná tu combinación. Windows le antepone `Ctrl+Alt+` automáticamente.
6. **Aceptar**.

### Cuál elegir

- **Opción B** si querés cero dependencias y que el atajo siga andando aunque desinstales PowerToys.
- **Opción A** si ya usás Keyboard Manager y preferís tener todos tus atajos en un solo lado. PowerToys además te deja armar combinaciones de 3 o más teclas que el `.lnk` nativo no banca.

## 6. Atajo opcional para llama-server

Si arrancás llama-server seguido, atalo a un atajo aparte usando el mismo patrón:

```powershell
Copy-Item .\scripts\start-llama.ps1 $env:USERPROFILE\
```

Y repetí los pasos de la **Opción A** o **B** apuntando a `start-llama.ps1` en vez de `start-obsidian-agent.ps1`.

## Persistir las env vars

`$env:OBSIDIAN_AGENT_MIC = "..."` solo dura mientras esa sesión de PowerShell esté abierta. Si abrís una nueva (o si el hotkey lanza una fresca) la variable no está. Tres formas de persistirla, ordenadas de más acotada a más amplia. Aplican igual a `OBSIDIAN_AGENT_SYSTEM_PROMPT_FILE`, `OBSIDIAN_AGENT_WHISPER_PROMPT_FILE` y compañía.

### Opción 1 — adentro del wrapper del hotkey (recomendado si solo usás voz vía atajo)

Editá `~\start-obsidian-agent.ps1` y descomentá la línea correspondiente del bloque de config personal en el tope:

```powershell
$env:OBSIDIAN_AGENT_MIC = 'Nombre exacto de tu mic'
```

Solo aplica cuando se invoca el wrapper (que es lo que el hotkey hace). Cero efecto fuera de eso.

### Opción 2 — perfil de PowerShell (todas las sesiones de PS lo ven)

```powershell
if (-not (Test-Path $PROFILE)) { New-Item -ItemType File -Path $PROFILE -Force }
notepad $PROFILE
```

Agregá adentro:

```powershell
$env:OBSIDIAN_AGENT_MIC = 'Nombre exacto de tu mic'
```

Cualquier nueva sesión de PowerShell (incluida la del hotkey) lo va a tener. Sirve cuando además corrés `obsidian-agent` desde terminales abiertas a mano.

### Opción 3 — env var de Windows a nivel usuario (todas las apps lo ven)

```powershell
[Environment]::SetEnvironmentVariable("OBSIDIAN_AGENT_MIC", "Nombre exacto de tu mic", "User")
```

Persiste a través de reinstalaciones de PowerShell y aparece en cualquier proceso nuevo del usuario, no solo en PS. Hay que cerrar y reabrir las terminales para que la vean. Equivalente desde la GUI: **Propiedades del sistema → Variables de entorno → Variables de usuario**.

Las opciones se pueden combinar (ej. mic a nivel usuario, prompt files solo en el wrapper).

## Troubleshooting

| Síntoma | Causa probable | Solución |
|---|---|---|
| `obsidian-agent : no se reconoce...` | PowerShell tiene un PATH previo a `pip install`. | Cerrar y reabrir PowerShell. El wrapper ya cubre este caso para el hotkey. |
| `ffmpeg no está en el PATH` | La sesión se abrió antes de instalar ffmpeg con winget. | Reabrir la terminal. El wrapper lo resuelve solo buscando en `%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg_*`. |
| `llama-server no responde` | El servidor no está levantado o el puerto está ocupado. | Corré `& .\scripts\start-llama.ps1` en otra terminal y dejala abierta. |
| `Obsidian no responde a través del CLI` | Obsidian no está abierto, o el vault correcto no está activo. | Abrir Obsidian, seleccionar el vault, reintentar. |
| El hotkey no hace nada | El `.lnk` no está en una ubicación válida (Opción B). | Movelo al Start Menu (ver paso 5). |
| El hotkey abre PowerShell pero la ventana se cierra al instante | El script erroró. | Editá el atajo y agregá `-NoExit` a los args si lo perdiste. |
| No hay sonido de "habláme" | Muchas placas de audio USB serializan la reproducción detrás de la captura activa. | El cartel visual `▶▶▶ HABLÁ AHORA` es el real. El beep es best-effort. |

## Ver también

- [README — Variables de entorno](../README.md#variables-de-entorno)
- [README — Exit codes](../README.md#exit-codes)
- [`architecture.es.md`](architecture.es.md) — módulos, modelo de seguridad, cómo agregar una herramienta.
- [`cross-platform.es.md`](cross-platform.es.md) — qué cambiaría para macOS/Linux.
