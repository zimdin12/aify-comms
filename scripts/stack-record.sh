#!/usr/bin/env bash
# Where this host's stack record is, and one way to ask about it. Sourced by chain-handoff.sh and components.sh.
# The record is aify-env's (its docs/STACK-INSTALL-v1.md); stack-record.mjs, beside this file, reads it.
#
# STACK_RECORD is its path whether or not it exists; empty when this host cannot say (Windows without LOCALAPPDATA).
# Node runs only when a record is there, so a host without one asks nothing new.

unix_path() { if command -v cygpath >/dev/null 2>&1; then cygpath -u "$1"; else printf '%s' "$1"; fi; }
native_path() { if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else printf '%s' "$1"; fi; }

# Git Bash is Windows' stack; WSL is a host of its own.
case "${OSTYPE:-}" in
  msys*|cygwin*) STACK_RECORD="${LOCALAPPDATA:+$(unix_path "$LOCALAPPDATA")/aify/stack.json}" ;;
  *) STACK_RECORD="${XDG_DATA_HOME:-$HOME/.local/share}/aify/stack.json" ;;
esac
# No `dirname`: components.sh also answers with an empty PATH. Whoever sources this names it with its folder.
STACK_RECORD_READER="$(cd "${BASH_SOURCE[0]%/*}" && pwd)/stack-record.mjs"

# A dangling link is a record that cannot be read, not a host without one.
has_stack_record() { [ -n "$STACK_RECORD" ] && { [ -e "$STACK_RECORD" ] || [ -L "$STACK_RECORD" ]; }; }

# <verb> <command>: asks the reader about the file PATH finds for that command now.
stack_record() {
  local found
  hash -r
  found="$(command -v "$2" 2>/dev/null || true)"
  set -- "$1" "$(native_path "$STACK_RECORD")" "$2" "${found:+$(native_path "$found")}"
  node "$(native_path "$STACK_RECORD_READER")" "$@"
}
