#!/usr/bin/env bash
# Converts a few files through a running Compose setup and checks that nothing is left behind.
# Usage: scripts/smoke-test.sh [address]
set -euo pipefail
url=${1:-http://127.0.0.1:8080}
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT

convert() { # converter, output, file, new file
  local job state
  job=$(curl -fsS -H 'X-Requested-With: plainconvert' -F "converter=$1" -F "output=$2" -F "files=@$dir/$3" \
    "$url/api/web/jobs" | jq -r .id)
  for _ in $(seq 240); do
    state=$(curl -fsS "$url/api/web/jobs/$job")
    case $(jq -r .status <<<"$state") in
      done) break ;;
      failed) echo "FAILED $1 $3 -> $2: $(jq -r .error <<<"$state")"; exit 1 ;;
    esac
    sleep 0.5
  done
  curl -fsS -o "$dir/$4" "$url/api/web/jobs/$job/download"
  echo "ok $1: $3 -> $4 ($(file -b "$dir/$4" | cut -c1-60))"
}

for _ in $(seq 60); do curl -fsS "$url/healthz" >/dev/null 2>&1 && break; sleep 1; done
curl -fsS "$url/healthz" >/dev/null
curl -fsS "$url/" | grep -q Plainconvert
curl -fsS "$url/swagger/swagger-ui.css" >/dev/null

echo '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360"><rect width="640" height="360" fill="#0a7"/></svg>' > "$dir/a.svg"
printf '# Hello\n\nGrüße aus Wien.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n' > "$dir/a.md"
python3 -c "
import math, struct, sys, wave
w = wave.open(sys.argv[1], 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(44100)
w.writeframes(b''.join(struct.pack('<h', int(9000 * math.sin(i / 16))) for i in range(88200)))" "$dir/a.wav"

convert image avif a.svg a.avif
convert image gif a.avif a.gif
convert video mp4 a.gif a.mp4
convert video webm a.mp4 a.webm
convert audio mp3 a.wav a.mp3
convert document docx a.md a.docx
convert document pdf a.docx a.pdf
convert pdf docx a.pdf b.docx
convert pdf-to-images png a.pdf a.png
convert ocr txt a.png a.txt
grep -q Hello "$dir/a.txt"

sleep 2
if [ -n "$(docker compose exec -T worker ls /data/jobs)" ]; then echo "FAILED: files were left behind"; exit 1; fi
echo "ok nothing left on disk"
if docker compose exec -T worker python -c "import socket; socket.create_connection(('1.1.1.1', 443), 4)" 2>/dev/null; then
  echo "FAILED: the worker can reach the internet"; exit 1
fi
echo "ok the worker is offline"
