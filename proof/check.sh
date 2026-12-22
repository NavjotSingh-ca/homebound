#!/bin/sh
# Checks the proof from scratch: first with AnTT, then again with its separate, slower checker.
set -e
cd "$(dirname "$0")"
ANTT_CACHE_DIR=$(mktemp -d)
export ANTT_CACHE_DIR
antt check src
report=$ANTT_CACHE_DIR/report.txt
antt-core --allow-native-ext nat --show homebound.Proof.yes-means-inside \
    --show homebound.Proof.no-means-something "$ANTT_CACHE_DIR" > "$report" || { tail -n 5 "$report"; exit 1; }
tail -n 2 "$report"
