#!/bin/sh
# Independent host entrypoint. With DATA_DIR set (e.g. a Railway volume
# mounted at /data), sessions and queue survive redeploys.
set -e
cd "$(dirname "$0")"
if [ -n "$DATA_DIR" ]; then
  mkdir -p "$DATA_DIR/vids-home/profile" "$DATA_DIR/gflow-home" \
           "$DATA_DIR/scenarios/vids-queue" "$DATA_DIR/scenarios/inbox" \
           "$DATA_DIR/scenarios/elements" "$DATA_DIR/output"
  for d in vids-home gflow-home scenarios output; do
    rm -rf "$d"
    ln -s "$DATA_DIR/$d" "$d"
  done
  chmod 700 "$DATA_DIR/vids-home" "$DATA_DIR/gflow-home" || true
fi
mkdir -p output scenarios/inbox scenarios/elements scenarios/vids-queue \
         vids-home/profile gflow-home
exec "$(command -v python3 || command -v python)" bot.py
