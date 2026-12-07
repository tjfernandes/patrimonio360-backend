#!/bin/bash
# Serve o modelo de salvaguardas do chat (amalia-llm/amaliaguard-4b, vLLM, API
# OpenAI) na GPU desta máquina, em 127.0.0.1:8006.
#
# É a ele que o backend mostra a mensagem do visitante antes de tudo o resto,
# quando o .env tem GUARD_BASE_URL (app/services/guardrails.py): responde
# «Safety: Safe» ou «Safety: Unsafe» e a categoria, em cerca de 80 ms. Sem ele a
# responder o chat continua a funcionar, sem filtro.
#
# Memória: ~7,6 GB de pesos mais a cache KV, fixada em MB (AMALIA_GUARD_KV_CACHE_MB,
# 512 por omissão → ~9 GB no total). Um pedido tem cerca de 700 tokens (o
# template leva as categorias), por isso bastam 2048 de contexto.
#
# Segurança: bind só em 127.0.0.1; a revisão do modelo é pinada; os pesos vêm
# da cache HF e o arranque corre em modo offline, sem ir à rede.
#
#   deploy/guard/amalia_guard.sh            arranca (se não estiver) e espera ficar pronto
#   deploy/guard/amalia_guard.sh --status   só diz se está a responder
#   deploy/guard/amalia_guard.sh --stop     pára o servidor
#
# Configuração por variáveis (com defaults):
#   AMALIA_GUARD_MODEL, AMALIA_GUARD_REVISION, AMALIA_GUARD_PORT (8006),
#   AMALIA_GUARD_KV_CACHE_MB (512), AMALIA_GUARD_MAX_MODEL_LEN (2048),
#   AMALIA_GUARD_MAX_NUM_SEQS (4), AMALIA_GUARD_CONDA_ENV (hbim-llm)
set -u

MODEL="${AMALIA_GUARD_MODEL:-amalia-llm/amaliaguard-4b}"
REVISION="${AMALIA_GUARD_REVISION:-9f54985cfd701306321048de9b1a423d89698490}"
PORT="${AMALIA_GUARD_PORT:-8006}"
KV_CACHE_MB="${AMALIA_GUARD_KV_CACHE_MB:-512}"
MAX_LEN="${AMALIA_GUARD_MAX_MODEL_LEN:-2048}"
MAX_SEQS="${AMALIA_GUARD_MAX_NUM_SEQS:-4}"
ENV_NAME="${AMALIA_GUARD_CONDA_ENV:-hbim-llm}"
LOG="${AMALIA_GUARD_LOG:-$HOME/.amalia_guard.log}"
BASE="http://127.0.0.1:$PORT"

verde()    { printf '\033[92m%s\033[0m\n' "$1"; }
vermelho() { printf '\033[91m%s\033[0m\n' "$1"; }
amarelo()  { printf '\033[93m%s\033[0m\n' "$1"; }

pronto() { curl -sf -m 5 "$BASE/v1/models" 2>/dev/null | grep -q "\"$MODEL\""; }
pid_servidor() { pgrep -f "vllm serve $MODEL .*--port $PORT" | head -1; }

arranca() {
  if pronto; then verde "salvaguardas já estão prontas em $BASE ($MODEL)"; return 0; fi
  if [ -n "$(pid_servidor)" ]; then
    amarelo "vLLM já está a arrancar (pid $(pid_servidor)) — a esperar…"
  else
    # shellcheck disable=SC1091
    source "$HOME/miniconda3/etc/profile.d/conda.sh"
    # os scripts activate.d do cuda-nvcc referenciam variáveis sem default
    set +u; conda activate "$ENV_NAME"; set -u
    # triton/flashinfer compilam em JIT: usar o gcc e o CUDA do próprio ambiente
    export CC="${CC:-$CONDA_PREFIX/bin/gcc}"
    export CUDA_HOME="${CUDA_HOME:-$CONDA_PREFIX}"
    # WSL2: memória pinned/UVA desligada por omissão no vLLM
    export VLLM_WSL2_ENABLE_PIN_MEMORY=1
    # pesos e tokenizer já estão na cache: nunca ir à rede no arranque
    export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
    amarelo "a arrancar vLLM: $MODEL@${REVISION:0:8} em $BASE (cache KV de $KV_CACHE_MB MB, max len $MAX_LEN)…"
    setsid nohup vllm serve "$MODEL" \
      --revision "$REVISION" \
      --served-model-name "$MODEL" \
      --host 127.0.0.1 --port "$PORT" \
      --gpu-memory-utilization 0.10 \
      --kv-cache-memory-bytes "$((KV_CACHE_MB * 1024 * 1024))" \
      --max-model-len "$MAX_LEN" \
      --max-num-seqs "$MAX_SEQS" \
      > "$LOG" 2>&1 < /dev/null &
  fi
  for _ in $(seq 1 180); do
    if pronto; then verde "salvaguardas prontas em $BASE"; return 0; fi
    if [ -z "$(pid_servidor)" ]; then
      vermelho "o vLLM terminou durante o arranque — últimas linhas de $LOG:"; tail -20 "$LOG"; return 1
    fi
    sleep 5
  done
  vermelho "o vLLM não ficou pronto em 15 min — ver $LOG"; return 1
}

case "${1:---start}" in
  --status)
    if pronto; then verde "salvaguardas ok ($MODEL em $BASE)"; else vermelho "salvaguardas EM BAIXO ($BASE)"; exit 1; fi ;;
  --stop)
    p="$(pid_servidor)"
    if [ -z "$p" ]; then amarelo "não há vLLM a correr para $MODEL no porto $PORT"; exit 0; fi
    kill "$p" && sleep 5
    pkill -f "vllm serve $MODEL .*--port $PORT" 2>/dev/null
    verde "vLLM parado" ;;
  --start|*)
    arranca ;;
esac
