#!/bin/sh
# Free AI moderation: run an open-source model on this server (no API key, no per-message cost).
#
#   ./ai-local.sh          Qwen3.5 2B  - fast, ~1.3 GB download, ~2 GB RAM (default)
#   ./ai-local.sh smart    Qwen3.5 4B  - better judgement, ~2.7 GB download, ~3.5 GB RAM, ~2x slower
#   ./ai-local.sh gemma    Gemma 4 E2B - Google's small model, ~3.1 GB download, ~3.5 GB RAM
#   ./ai-local.sh off      stop the model and go back to the normal filters
#
# The model runs in llama.cpp's official server image, in its own container that only the
# bot can reach. Model files are pinned to exact versions and checked against their checksums.
set -e
cd "$(dirname "$0")"

IMAGE=ghcr.io/ggml-org/llama.cpp:server-b12767
HF=https://huggingface.co

case "${1:-fast}" in
  fast)
    NAME="Qwen3.5 2B"; FILE=Qwen3.5-2B-Q4_K_M.gguf; MEM=3g
    URL=$HF/unsloth/Qwen3.5-2B-GGUF/resolve/f6d5376be1edb4d416d56da11e5397a961aca8ae/$FILE
    SHA=aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223 ;;
  smart)
    NAME="Qwen3.5 4B"; FILE=Qwen3.5-4B-Q4_K_M.gguf; MEM=5g
    URL=$HF/unsloth/Qwen3.5-4B-GGUF/resolve/e87f176479d0855a907a41277aca2f8ee7a09523/$FILE
    SHA=00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4 ;;
  gemma)
    NAME="Gemma 4 E2B"; FILE=gemma-4-E2B-it-Q4_K_M.gguf; MEM=5g
    URL=$HF/unsloth/gemma-4-E2B-it-GGUF/resolve/0314792d7f1f7e229411f620751375812bb9faf2/$FILE
    SHA=740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8 ;;
  off)
    docker rm -f editguard-ai >/dev/null 2>&1 || true
    touch .env && chmod 600 .env
    sed -i '/^LOCAL_AI_/d' .env
    echo "LOCAL_AI_URL=" >> .env  # empty = off (overrides the running container's setting)
    ./update.sh
    echo "Local AI stopped. Downloaded models stay in llm-models/ (delete the folder to free the space)."
    exit 0 ;;
  *)
    echo "Usage: ./ai-local.sh [fast|smart|gemma|off]"; exit 1 ;;
esac

mkdir -p llm-models
if [ ! -f "llm-models/$FILE" ] || ! echo "$SHA  llm-models/$FILE" | sha256sum -c --status; then
  echo "Downloading $NAME ($FILE)..."
  curl -fL --retry 3 -o "llm-models/$FILE.part" "$URL"
  if ! echo "$SHA  llm-models/$FILE.part" | sha256sum -c --status; then
    rm -f "llm-models/$FILE.part"
    echo "Checksum mismatch - download rejected."; exit 1
  fi
  mv "llm-models/$FILE.part" "llm-models/$FILE"
fi

docker network create editguard-net >/dev/null 2>&1 || true
docker rm -f editguard-ai >/dev/null 2>&1 || true
# Leave one core for the bot itself when there are several.
CORES=$(nproc); THREADS=$(( CORES > 2 ? CORES - 1 : CORES ))
# A low CPU weight: the model may use idle cores, but voice-chat music (Mogger Music)
# and the bot itself come first when the CPU is busy, so songs don't crackle.
docker run -d --name editguard-ai --restart unless-stopped --network editguard-net \
  --cpu-shares 256 --memory "$MEM" -v "$PWD/llm-models:/models:ro" "$IMAGE" \
  -m "/models/$FILE" -c 4096 --parallel 2 -t "$THREADS" --reasoning-budget 0 \
  --host 0.0.0.0 --port 8080 >/dev/null

printf "Starting the model"
i=0
# Older llama.cpp builds log "server is listening", newer ones "listening on http://..."
until docker logs editguard-ai 2>&1 | grep -qE "server is listening|listening on http"; do
  i=$((i + 1))
  if [ $i -gt 90 ] || [ "$(docker inspect -f '{{.State.Running}}' editguard-ai)" != true ]; then
    echo; echo "The model didn't start. Last log lines:"; docker logs --tail 20 editguard-ai; exit 1
  fi
  printf "."; sleep 2
done
echo " ready."

touch .env && chmod 600 .env
sed -i '/^LOCAL_AI_/d' .env
printf 'LOCAL_AI_URL=http://editguard-ai:8080\nLOCAL_AI_MODEL=%s\n' "$NAME" >> .env
./update.sh
echo "Local AI moderation is on ($NAME). In the group: /ai shows its status, /check <text> tests it."
