#!/bin/sh
# Pull the latest code and restart the bot, keeping the same token and data.
# Extra settings (e.g. NSFW_THRESHOLD=0.6) can be put in a .env file next to this script.
set -e
cd "$(dirname "$0")"
umask 077
ENVFILE=$(mktemp)
OLDENV=$(mktemp)
trap 'rm -f "$ENVFILE" "$OLDENV"' EXIT
docker inspect editguard --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null \
  | grep -E '^(BOT_TOKEN|NSFW_THRESHOLD|NSFW_MODEL_MIN|NSFW_CORROBORATE|CLIP_GORE|CLIP_DRUGS|CLIP_GORE_SIM|CLIP_DRUGS_SIM|STICKER_CLIP|MEDIA_SPAM_LIMIT|AI_MAX_ACTION|AI_BAN|ANTHROPIC_API_KEY|AI_MODEL|AI_DAILY_LIMIT|AI_MODE|AI_MIN_CONFIDENCE|LOCAL_AI_URL|LOCAL_AI_MODEL|LOCAL_AI_PARALLEL)=' > "$OLDENV" || true
# Settings from the running container are kept, but anything in .env wins.
if [ -f .env ]; then
  awk -F= 'NR == FNR { seen[$1] = 1; next } !($1 in seen)' .env "$OLDENV" > "$ENVFILE"
  cat .env >> "$ENVFILE"
else
  cat "$OLDENV" > "$ENVFILE"
fi
grep -q '^BOT_TOKEN=' "$ENVFILE" || { echo "BOT_TOKEN not found in the running container or .env"; exit 1; }
git pull
docker build -t edit-guard-bot .
docker rm -f editguard
# Join the local AI model's network when ./ai-local.sh has set one up.
NET=""
docker network inspect editguard-net >/dev/null 2>&1 && NET="--network editguard-net"
docker run -d --name editguard --restart unless-stopped $NET --env-file "$ENVFILE" -v editguard:/data edit-guard-bot
echo "Updated. Logs: docker logs -f editguard"
