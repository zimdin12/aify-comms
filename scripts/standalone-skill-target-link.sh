#!/usr/bin/env bash
# Report the original destination if any component is linked. Run before Git Bash's cygpath,
# which would erase junctions from a path before the standalone writer can check them.
set -euo pipefail
target="${1:?expected a standalone skill destination}"
probe="${target//\\//}"
case "$probe" in /*|[A-Za-z]:/*) ;; *) probe="$PWD/$probe" ;; esac
while :; do
  if [ -L "$probe" ]; then printf '%s\n' "$target"; exit 0; fi
  parent="$(dirname -- "$probe")"
  [ "$parent" != "$probe" ] || break
  probe="$parent"
done
