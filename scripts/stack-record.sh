#!/usr/bin/env bash
# Where this host's stack record is, and one way to ask about it. Sourced by chain-handoff.sh and components.sh.
# The record is aify-env's (its docs/STACK-INSTALL-v1.md); stack-record.mjs, beside this file, reads it.
#
# STACK_RECORD is its path whether or not it exists; empty only when the home folder is unknown too. STACK_COMMANDS is
# the folder the commands go to, empty when the home folder is unknown. A LOCALAPPDATA or
# XDG_DATA_HOME that is not an absolute path is ignored, as aify-env's install ignores it.
# Node runs only when a record is there, so a host without one asks nothing new.

unix_path() { if command -v cygpath >/dev/null 2>&1; then cygpath -u "$1"; else printf '%s' "$1"; fi; }
native_path() { if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else printf '%s' "$1"; fi; }

# Git Bash is Windows' stack; WSL is a host of its own.
case "${OSTYPE:-}" in
  msys*|cygwin*)
    home="${USERPROFILE:-${HOME:-}}"
    case "${LOCALAPPDATA:-}" in
      [A-Za-z]:[\\/]*|[\\/]*) data="$LOCALAPPDATA" ;;
      *) data="${home:+$home/AppData/Local}" ;;
    esac
    STACK_RECORD="${data:+$(unix_path "$data")/aify/stack.json}" ;;
  *)
    home="${HOME:-}"
    case "${XDG_DATA_HOME:-}" in
      /*) data="$XDG_DATA_HOME" ;;
      *) data="${home:+$home/.local/share}" ;;
    esac
    STACK_RECORD="${data:+$data/aify/stack.json}" ;;
esac
STACK_COMMANDS="${home:+$(unix_path "$home")/.local/bin}"
unset home data
# No `dirname`: components.sh also answers with an empty PATH. Whoever sources this names it with its folder.
STACK_RECORD_READER="$(cd "${BASH_SOURCE[0]%/*}" && pwd)/stack-record.mjs"

# A dangling link is a record that cannot be read, not a host without one.
has_stack_record() { [ -n "$STACK_RECORD" ] && { [ -e "$STACK_RECORD" ] || [ -L "$STACK_RECORD" ]; }; }

# <verb> <command> [take-over]: asks the reader about the file PATH finds for that command now.
stack_record() {
  local found extra="${3:-}"
  hash -r
  found="$(command -v "$2" 2>/dev/null || true)"
  set -- "$1" "$(native_path "$STACK_RECORD")" "$2" "${found:+$(native_path "$found")}" $extra
  node "$(native_path "$STACK_RECORD_READER")" "$@"
}
