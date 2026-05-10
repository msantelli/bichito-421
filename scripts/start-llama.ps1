# start-llama.ps1
#
# Launches llama-server in the foreground with the Qwen3-8B settings the
# obsidian-agent system prompt + sampling were tuned for. Tweak the variables
# at the top to swap models, change context size, or move the install dir.
#
# Usage:
#   & .\start-llama.ps1
#
# Stop with Ctrl+C. Leave the window open while you use obsidian-agent.

$ErrorActionPreference = 'Stop'

# --- Tweakables -------------------------------------------------------------

# Where llama.cpp lives. Override with the env var if you keep it elsewhere.
$LlamaDir = if ($env:LLAMA_CPP_DIR) { $env:LLAMA_CPP_DIR } else { "C:\llama.cpp" }

# Model. The HF spec is `<repo>:<quant>` for `-hf`; `-hff` overrides the
# specific GGUF filename when the repo has multiple. Defaults match the
# obsidian-agent README.
$ModelRepo = "unsloth/Qwen3-8B-GGUF"
$ModelFile = "Qwen3-8B-UD-Q5_K_XL.gguf"

# Server config. -c is context window in tokens. Raise -c if you run long
# REPL sessions; lower it if VRAM is tight. Flash-attention + q8 KV cache
# halves KV memory; some Vulkan/AMD builds glitch with these — drop them
# (`-fa on --cache-type-k q8_0 --cache-type-v q8_0`) if you hit corruption.
$ContextSize = 40960
$Host_       = "127.0.0.1"
$Port        = 8080

# --- Preflight --------------------------------------------------------------

$exe = Join-Path $LlamaDir "llama-server.exe"
if (-not (Test-Path $exe)) {
    Write-Host "No encuentro llama-server.exe en $LlamaDir." -ForegroundColor Red
    Write-Host "  Editá `$LlamaDir en este script o seteá el env var LLAMA_CPP_DIR."
    Read-Host "Enter para cerrar"
    exit 1
}

# --- Launch -----------------------------------------------------------------

Set-Location $LlamaDir
& $exe `
    -hf $ModelRepo `
    -hff $ModelFile `
    --jinja `
    -ngl 99 `
    -c $ContextSize `
    -fa on `
    --cache-type-k q8_0 `
    --cache-type-v q8_0 `
    --host $Host_ `
    --port $Port
