# Windows setup + keyboard shortcut

*[Leer en español](setup-windows.md)*

Step-by-step guide for binding `obsidian-agent --from-voice` to a global keyboard shortcut. Assumes Windows 10/11 and PowerShell 5.1+ (the one that ships with the OS). Other platforms aren't supported yet — see [`cross-platform.md`](cross-platform.md).

## 1. Prerequisites

| Tool | How to install | Why |
|---|---|---|
| **Python ≥3.11** | [python.org](https://www.python.org/downloads/) or `winget install Python.Python.3.13` | Run the agent. |
| **Obsidian** (desktop) | [obsidian.md](https://obsidian.md/) or `winget install Obsidian.Obsidian` | The `obsidian.com` CLI ships with the install. |
| **ffmpeg** | `winget install Gyan.FFmpeg` | Mic capture via dshow (only `--from-voice`). |
| **whisper.cpp** + model | Build locally; see the [whisper.cpp README](https://github.com/ggerganov/whisper.cpp). The agent's default points at `C:\whisper.cpp-vulkan\whisper-cli.exe` with the `ggml-large-v3-turbo.bin` model. | Local Spanish transcription (only `--from-voice`). |
| **llama.cpp** | Build locally with your backend (CUDA / Vulkan / Metal). Agent default: `C:\llama.cpp\llama-server.exe`. | Local LLM inference. |
| **Qwen3-8B GGUF** | `unsloth/Qwen3-8B-GGUF` (`Qwen3-8B-UD-Q5_K_XL.gguf` by default) — `llama-server` downloads it automatically the first time. | Agent's model. |

The default paths are what the repo has wired in. All of them can be overridden via environment variables (see [README → Environment variables](../README.en.md#environment-variables)) — you don't have to follow the exact locations.

## 2. Install the agent

```powershell
git clone https://github.com/<your-user>/obsidian-agent.git
cd obsidian-agent
pip install -e .
```

Verify it installed correctly:

```powershell
obsidian-agent --list-tools
```

It should print the tool catalog. If it says "the term 'obsidian-agent' is not recognised", reopen PowerShell — Python adds `Scripts\` to PATH at install time, but already-open sessions don't see it.

## 3. Test the voice flow manually

Before tying it to a hotkey, confirm the pieces talk to each other:

```powershell
# Terminal 1 — llama-server in foreground
& .\scripts\start-llama.ps1

# Terminal 2 — agent (with Obsidian open)
obsidian-agent --list-mics                              # see available mics
$env:OBSIDIAN_AGENT_MIC = "Exact mic name"              # e.g. "Microphone (USB Audio)"
obsidian-agent --from-voice --seconds 5                 # say something for 5 seconds
```

Without the env var or a `--mic NAME` flag, the agent lists available mics and exits. To make the config persist across sessions, see [persisting env vars](#persisting-env-vars).

If `--from-voice` fails with `ffmpeg no está en el PATH`, see [troubleshooting](#troubleshooting).

## 4. Wrapper script for the hotkey

`scripts/start-obsidian-agent.ps1` is a wrapper designed to survive the classic case where the PowerShell session was opened before the tools were installed and is dragging an old PATH along. By default it invokes `obsidian-agent --from-voice`; any extra arguments are passed through.

Copy it to your home folder:

```powershell
Copy-Item .\scripts\start-obsidian-agent.ps1 $env:USERPROFILE\
```

Confirm it runs standalone:

```powershell
& $env:USERPROFILE\start-obsidian-agent.ps1
```

You should see the `▶▶▶  HABLÁ AHORA — Enter para parar` prompt.

## 5. Assign the keyboard shortcut

Two paths. **Option B** doesn't require PowerToys; **Option A** integrates with your existing PowerToys config if you already use it.

### Option A — PowerToys Keyboard Manager (≥0.78)

1. PowerToys Settings → **Keyboard Manager** → enable → **Remap a shortcut** → **Add shortcut**.
2. **Select**: press your combination (e.g. `Ctrl+Alt+V`).
3. **Action**: switch from `Send key/shortcut` to **Run Program**.
4. Fill in:
   - **App**: `C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe`
   - **Args**: `-NoExit -File C:\Users\<you>\start-obsidian-agent.ps1`
   - **Start in**: `C:\Users\<you>` (any directory; just avoid System32).
   - **If running**: "Start a new instance".
5. **Save**. Test it from any window.

### Option B — Native Windows shortcut (no PowerToys)

1. Right-click the desktop → **New → Shortcut**.
2. **Location**: `powershell.exe -NoExit -File C:\Users\<you>\start-obsidian-agent.ps1`
3. Name it: `Obsidian voice agent` (or whatever you prefer).
4. **Move it** to `%APPDATA%\Microsoft\Windows\Start Menu\Programs\` or leave it on the desktop. Windows only respects the "Shortcut key" field when the `.lnk` lives in one of those two locations.
5. Right-click the `.lnk` → **Properties** → **Shortcut** tab → click into **Shortcut key** → press your combination. Windows automatically prepends `Ctrl+Alt+`.
6. **OK**.

### Which to pick

- **Option B** if you want zero dependencies and the shortcut to keep working even after uninstalling PowerToys.
- **Option A** if you already use Keyboard Manager and prefer all your shortcuts in one place. PowerToys also lets you build combinations of 3+ keys that the native `.lnk` doesn't support.

## 6. Optional: a shortcut for llama-server

If you start llama-server often, bind it to a separate hotkey using the same pattern:

```powershell
Copy-Item .\scripts\start-llama.ps1 $env:USERPROFILE\
```

Then repeat the **Option A** or **B** steps pointing at `start-llama.ps1` instead of `start-obsidian-agent.ps1`.

## Persisting env vars

`$env:OBSIDIAN_AGENT_MIC = "..."` only lives for the duration of that PowerShell session. Open a new one (or have the hotkey spawn a fresh shell) and the variable is gone. Three ways to make it stick, narrow → wide. Same pattern works for `OBSIDIAN_AGENT_SYSTEM_PROMPT_FILE`, `OBSIDIAN_AGENT_WHISPER_PROMPT_FILE`, etc.

### Option 1 — inside the hotkey wrapper (recommended if voice only runs via the hotkey)

Edit `~\start-obsidian-agent.ps1` and uncomment the matching line in the personal-config block at the top:

```powershell
$env:OBSIDIAN_AGENT_MIC = 'Exact name of your mic'
```

Only applies when the wrapper runs (which is what the hotkey does). Zero effect outside that.

### Option 2 — PowerShell profile (every PS session sees it)

```powershell
if (-not (Test-Path $PROFILE)) { New-Item -ItemType File -Path $PROFILE -Force }
notepad $PROFILE
```

Add inside:

```powershell
$env:OBSIDIAN_AGENT_MIC = 'Exact name of your mic'
```

Every new PowerShell session (including the hotkey's) inherits it. Worth it if you also run `obsidian-agent` from terminals you open by hand.

### Option 3 — Windows user-level env var (every program sees it)

```powershell
[Environment]::SetEnvironmentVariable("OBSIDIAN_AGENT_MIC", "Exact name of your mic", "User")
```

Survives PowerShell reinstalls and appears in every new process for your user, not just PS. You need to close and reopen terminals for them to see it. GUI equivalent: **System Properties → Environment Variables → User variables**.

You can stack the options (e.g. mic at user level, prompt files only in the wrapper).

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `obsidian-agent : no se reconoce...` | PowerShell has a PATH from before `pip install`. | Close and reopen PowerShell. The wrapper already covers this for the hotkey. |
| `ffmpeg no está en el PATH` | The session was opened before installing ffmpeg via winget. | Reopen the terminal. The wrapper handles this automatically by searching `%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg_*`. |
| `llama-server no responde` | Server isn't up, or the port is taken. | Run `& .\scripts\start-llama.ps1` in another terminal and leave it open. |
| `Obsidian no responde a través del CLI` | Obsidian isn't open, or the wrong vault is active. | Open Obsidian, select the right vault, retry. |
| The hotkey does nothing | The `.lnk` isn't in a valid location (Option B). | Move it to the Start Menu (see step 5). |
| Hotkey opens PowerShell but the window closes instantly | The script errored. | Edit the shortcut and add `-NoExit` to the args if you lost it. |
| No "talk now" beep | Many USB audio devices serialize playback behind active capture. | The visual `▶▶▶ HABLÁ AHORA` cue is the real one. The beep is best-effort. |

## See also

- [README — Environment variables](../README.en.md#environment-variables)
- [README — Exit codes](../README.en.md#exit-codes)
- [`architecture.md`](architecture.md) — modules, safety model, how to add a tool.
- [`cross-platform.md`](cross-platform.md) — what would change for macOS/Linux.
