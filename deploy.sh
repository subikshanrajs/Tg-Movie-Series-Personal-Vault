#!/usr/bin/env bash
# deploy.sh - build everything on YOUR machine, then upload the finished files to the VM.
#
#   ./deploy.sh            data only: rebuild TMDB info, upload data.py + tmdb_meta.jsonl (bot needs no restart,
#                          it re-imports them when you send /reload to the bot - or let this script do the restart)
#   ./deploy.sh code       also upload the bot's code and restart it
#   ./deploy.sh export ch1.json [ch2.json ...]   run grouper.py on new channel exports first
#
# Edit these two lines once:
VM="${VM:-youruser@your.vm.ip}"
DIR="${DIR:-moviebot}"          # folder on the VM, relative to its home
set -euo pipefail
cd "$(dirname "$0")"
mode="${1:-data}"

if [ "$mode" = "export" ]; then
  shift
  python grouper.py "$@"
  mode="data"
fi

echo "== matching with TMDB (new titles only) =="
python tmdb_local.py

files=(data.py tmdb_meta.jsonl)
if [ "$mode" = "code" ]; then
  files+=(bot.py common.py tmdb.py requirements.txt)
fi
echo "== uploading: ${files[*]} =="
if command -v rsync >/dev/null; then
  rsync -avz --progress "${files[@]}" "$VM:$DIR/"
else
  scp "${files[@]}" "$VM:$DIR/"
fi

if [ "$mode" = "code" ]; then
  ssh -t "$VM" "cd $DIR && ./venv/bin/pip install -q -r requirements.txt && sudo systemctl restart moviebot"
  echo "bot restarted"
else
  echo "done. Send /reload to the bot to load the new data (no restart needed)."
fi