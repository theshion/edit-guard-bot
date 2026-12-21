#!/bin/bash
# Music player (/play, /vplay) next to the moderation bot.
#
# Runs TgMusicBot (https://github.com/AshokShau/TgMusicBot, GPL-3.0, by Ashok Shau) as its
# own bot in its own containers on this server; this script only downloads, configures
# and starts it. It needs:
#   - a second bot from @BotFather (two programs can't share one bot token)
#   - API_ID / API_HASH from https://my.telegram.org (Apps)
#   - a second Telegram account, the "assistant" that joins voice chats and plays.
#     Use a spare account: its login is stored on this server.
#
#   ./music.sh setup    ask for the settings, log the assistant in, build and start
#   ./music.sh session  log the assistant account in again (new session string)
#   ./music.sh update   rebuild and restart with the current settings
#   ./music.sh logs     follow the music bot's log
#   ./music.sh status   is it running?
#   ./music.sh off      stop it (settings and database are kept)
set -euo pipefail
cd "$(dirname "$0")"

REPO=https://github.com/AshokShau/TgMusicBot
REV=3da93617f522dbbb05321917a45a7337e7d56781  # 2026-11-18
DIR=music           # music/.env (settings, secrets) and music/src (source checkout)
ENV="$DIR/.env"
NET=music-net
PYROGRAM=kurigram==2.2.28  # maintained Pyrogram fork, only used to log the assistant in

umask 077
mkdir -p "$DIR"
touch "$ENV"
chmod 600 "$ENV"

getv() { grep -m1 "^$1=" "$ENV" | cut -d= -f2- || true; }
setv() {
  { grep -v "^$1=" "$ENV" || true; printf '%s=%s\n' "$1" "$2"; } > "$ENV.tmp"
  mv "$ENV.tmp" "$ENV"
  chmod 600 "$ENV"
}

# ask KEY "prompt" regex [secret]
ask() {
  local key=$1 prompt=$2 pattern=$3 secret=${4:-} value
  value=$(getv "$key")
  if [[ $value =~ $pattern ]]; then
    echo "$key: already saved (edit $ENV to change it)"
    return 0
  fi
  while true; do
    if [ -n "$secret" ]; then
      read -rsp "$prompt: " value
      echo
    else
      read -rp "$prompt: " value
    fi
    value=$(printf '%s' "$value" | tr -d '[:space:]')
    if [[ $value =~ $pattern ]]; then
      setv "$key" "$value"
      if [ -n "$secret" ]; then echo "  saved (${#value} characters)"; fi
      return 0
    fi
    echo "  That doesn't look right - try again (Ctrl+C to stop)."
  done
}

need_docker() {
  command -v docker >/dev/null || { echo "Docker isn't installed."; exit 1; }
}

session() {
  need_docker
  [ -n "$(getv API_ID)" ] || ask API_ID "API_ID (numbers, from my.telegram.org)" '^[0-9]{4,12}$'
  [ -n "$(getv API_HASH)" ] || ask API_HASH "API_HASH (32 characters, hidden)" '^[0-9a-f]{32}$' secret
  echo
  echo "Logging in the ASSISTANT account (the spare account that will play in voice chats)."
  echo "Telegram sends a login code to that account. Enter its phone number with country code, e.g. +91..."
  echo
  rm -f "$DIR/.session"
  API_ID=$(getv API_ID) API_HASH=$(getv API_HASH) docker run --rm -it \
    -e API_ID -e API_HASH -v "$PWD/$DIR:/out" python:3.12-slim sh -c "
      umask 077
      pip install -q --disable-pip-version-check --root-user-action=ignore '$PYROGRAM' >/dev/null &&
      python - <<'PY'
import asyncio, os
from pyrogram import Client

async def main():
    async with Client('assistant', api_id=int(os.environ['API_ID']),
                      api_hash=os.environ['API_HASH'], in_memory=True) as app:
        string = await app.export_session_string()
        me = await app.get_me()
    with open('/out/.session', 'w') as f:
        f.write(string)
    print(f'Logged in as {me.first_name} (id {me.id}).')

asyncio.run(main())
PY"
  [ -s "$DIR/.session" ] || { echo "Login didn't finish - nothing saved."; exit 1; }
  setv SESSION_TYPE pyrogram
  setv STRING1 "$(cat "$DIR/.session")"
  rm -f "$DIR/.session"
  echo "Assistant session saved in $ENV (only root can read it)."
}

start() {
  need_docker
  for key in API_ID API_HASH TOKEN OWNER_ID STRING1; do
    [ -n "$(getv "$key")" ] || { echo "$key is missing - run ./music.sh setup first."; exit 1; }
  done
  docker network inspect "$NET" >/dev/null 2>&1 || docker network create "$NET" >/dev/null

  # MongoDB 5+ needs a CPU with AVX; older VPS CPUs get 4.4.
  local mongo_image=mongo:7.0
  grep -qw avx /proc/cpuinfo || mongo_image=mongo:4.4
  if [ -z "$(docker ps -q -f name=^tgmusic-mongo$)" ]; then
    docker rm -f tgmusic-mongo >/dev/null 2>&1 || true
    echo "Starting the music database ($mongo_image)..."
    docker run -d --name tgmusic-mongo --network "$NET" --restart unless-stopped --memory 768m \
      -v tgmusic-mongo:/data/db "$mongo_image" --wiredTigerCacheSizeGB 0.25 >/dev/null
  fi

  if [ ! -d "$DIR/src/.git" ]; then
    git init -q "$DIR/src"
    git -C "$DIR/src" remote add origin "$REPO"
  fi
  git -C "$DIR/src" fetch -q --depth 1 origin "$REV"
  git -C "$DIR/src" checkout -q --force FETCH_HEAD
  echo "Building the music bot (the first build takes several minutes)..."
  docker build -t tgmusic "$DIR/src"
  docker rm -f tgmusic >/dev/null 2>&1 || true
  docker run -d --name tgmusic --network "$NET" --restart unless-stopped --memory 1500m \
    --env-file "$ENV" tgmusic >/dev/null
  echo
  echo "Music bot started. Check it with: ./music.sh logs"
}

setup() {
  echo "Music bot setup. Answers are saved in $ENV (only root can read it)."
  echo
  ask API_ID "API_ID (numbers, from my.telegram.org -> API development tools)" '^[0-9]{4,12}$'
  ask API_HASH "API_HASH (32 characters, hidden)" '^[0-9a-f]{32}$' secret
  ask TOKEN "Token of the NEW music bot from @BotFather (hidden)" '^[0-9]{6,12}:[A-Za-z0-9_-]{30,}$' secret
  ask OWNER_ID "Your own Telegram user id (numbers, e.g. from @userinfobot)" '^[0-9]{5,15}$'
  setv MONGO_URI "mongodb://tgmusic-mongo:27017"
  setv DB_NAME MusicBot
  setv ENABLE_VPLAY true
  setv AUTO_LEAVE true
  setv SONG_DURATION_LIMIT 3600
  [ -n "$(getv STRING1)" ] || session
  start
}

case "${1:-}" in
  setup) setup ;;
  session) session && echo "Run ./music.sh update to use it." ;;
  update) start ;;
  logs) docker logs -f --tail 100 tgmusic ;;
  status) docker ps -a --filter name=tgmusic --format '{{.Names}}: {{.Status}}' ;;
  off) docker rm -f tgmusic tgmusic-mongo >/dev/null 2>&1 || true; echo "Music bot stopped (settings and database kept)." ;;
  *) sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//' ;;
esac
