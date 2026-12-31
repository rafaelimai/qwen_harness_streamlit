#!/usr/bin/env bash
set -euo pipefail
BIN="${LLAMA_SERVER:-$HOME/llama.cpp/build/bin/llama-server}"
MODEL="${MODEL_PATH:-$HOME/models/Qwen3-Coder-Next/Qwen3-Coder-Next-Q4_K_M.gguf}"
GPU_LAYERS="${GPU_LAYERS:-auto}"
GPU_DEVICE="${GPU_DEVICE:-auto}"
GPU_FIT_TARGET="${GPU_FIT_TARGET:-1024}"

fail() { echo "Erro: $*" >&2; exit 1; }

CONTEXT_SIZE="${1:-${CONTEXT:-262144}}"
if (( $# > 0 )); then
    shift
fi
[[ "$CONTEXT_SIZE" =~ ^[1-9][0-9]*$ ]] || fail "Tamanho de contexto inválido: $CONTEXT_SIZE"

[[ -x "$BIN" ]] || fail "llama-server não encontrado ou não executável: $BIN"
[[ -f "$MODEL" ]] || fail "modelo GGUF não encontrado: $MODEL"

# Evita que uma instalação NVIDIA seja usada acidentalmente só pela CPU. O
# driver e o backend CUDA do llama.cpp precisam estar operacionais.
if [[ "$GPU_LAYERS" != 0 ]]; then
    if command -v lspci >/dev/null && lspci -nn | grep -qi 'NVIDIA'; then
        gpu_model="$(sed -n 's/^Model:[[:space:]]*//p' /proc/driver/nvidia/gpus/*/information 2>/dev/null | head -n 1 || true)"
        if ! command -v nvidia-smi >/dev/null || ! nvidia-smi >/dev/null 2>&1; then
            cat >&2 <<EOF
Erro: ${gpu_model:-uma GPU NVIDIA} foi detectada, mas o driver CUDA não está operacional.
Confirme que nvidia-smi funciona antes de iniciar o modelo. Verifique também se
/dev/nvidia0 e /dev/nvidiactl existem; depois de instalar/corrigir o driver,
reinicie a máquina. Para usar CPU temporariamente: GPU_LAYERS=0 bash iniciar_modelo.sh
EOF
            exit 1
        fi
    fi

    devices="$($BIN --list-devices 2>&1)" || fail "não foi possível consultar os dispositivos do llama.cpp."
    mapfile -t cuda_devices < <(grep -oE 'CUDA[0-9]+' <<<"$devices" | sort -u)
    if (( ${#cuda_devices[@]} == 0 )); then
        if command -v lspci >/dev/null && lspci -nn | grep -qi 'NVIDIA'; then
            cat >&2 <<'EOF'
Erro: a GPU NVIDIA funciona, mas este llama.cpp foi compilado sem backend CUDA.
Recompile o llama.cpp com:
  cmake -B build -DGGML_CUDA=ON -DCMAKE_BUILD_TYPE=Release
  cmake --build build --config Release -j
Para usar CPU temporariamente, execute com GPU_LAYERS=0.
EOF
            exit 1
        fi
        fail 'GPU solicitada, mas nenhum dispositivo CUDA foi encontrado. Use GPU_LAYERS=0 para CPU.'
    fi
    if [[ "$GPU_DEVICE" == auto ]]; then
        GPU_DEVICE="${cuda_devices[0]}"
    elif ! printf '%s\n' "${cuda_devices[@]}" | grep -Fxq -- "$GPU_DEVICE"; then
        fail "dispositivo $GPU_DEVICE indisponível; encontrados: ${cuda_devices[*]}."
    fi
fi

args=(-m "$MODEL" --alias qwen --jinja -ngl "$GPU_LAYERS"
    -t "${THREADS:-20}" -c "$CONTEXT_SIZE"
    --host 127.0.0.1 --port 8080)
if [[ "$GPU_LAYERS" != 0 ]]; then
    args+=(--device "$GPU_DEVICE" --fit on --fit-target "$GPU_FIT_TARGET")
fi

exec "$BIN" "${args[@]}" "$@"
