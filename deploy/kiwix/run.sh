#!/bin/bash
# kiwix-serve for the house's copy of Wikipedia: the newest English and Polish "maxi" ZIM
# on port 8181, as a container that restarts with the machine. Served from the hot cache
# on the NVMe when it holds them (deploy/hotcache/, which also runs this after a new
# month), else from the download folder. WIKIPEDIA_DIR names the folder outright.
set -euo pipefail
HOT="${WIKIPEDIA_HOT:-/var/cache/mowca/wikipedia}"
if ls "$HOT"/wikipedia_*_all_maxi_[0-9][0-9][0-9][0-9]-[0-9][0-9].zim >/dev/null 2>&1; then
  DEFAULT_DIR="$HOT"
else
  DEFAULT_DIR="$HOME/archivedisk/wikipedia"
fi
DIR="${WIKIPEDIA_DIR:-$DEFAULT_DIR}"
PORT="${KIWIX_PORT:-8181}"
IMAGE="${KIWIX_IMAGE:-ghcr.io/kiwix/kiwix-tools:latest}"
NAME="${KIWIX_NAME:-kiwix}"

books=()
for lang in en pl; do
  newest=$(ls -1 "$DIR"/wikipedia_${lang}_all_maxi_[0-9][0-9][0-9][0-9]-[0-9][0-9].zim 2>/dev/null | sort | tail -1 || true)
  if [ -n "$newest" ]; then
    books+=("/data/$(basename "$newest")")
  fi
done
if [ ${#books[@]} -eq 0 ]; then
  echo "no wikipedia_*_all_maxi_YYYY-MM.zim in $DIR" >&2
  exit 1
fi
echo "serving: ${books[*]}"
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" --restart unless-stopped \
  -v "$DIR":/data:ro -p "$PORT":8080 "$IMAGE" \
  kiwix-serve --port 8080 --nosearchbar --nolibrarybutton "${books[@]}"
sleep 3
docker ps --filter "name=$NAME" --format '{{.Status}}  {{.Ports}}'
curl -s "http://127.0.0.1:$PORT/catalog/v2/entries" | grep -o '<name>[^<]*</name>' || \
  { echo "the catalogue did not answer yet; docker logs $NAME" >&2; exit 1; }
