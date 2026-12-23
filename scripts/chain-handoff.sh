#!/usr/bin/env bash
# Hand a plain `install.sh --client <runtime> [url]` to aify-env's guided-install chain (plan guided-install S2).
#
#   chain-handoff.sh <client> <server-url> <this install.sh>
#
# THE CHAIN IS ENTERED ONCE. install.sh calls this only with neither `--acquire-only` nor `--assets-only` and with no
# AIFY_INSTALL_CHAIN mark, and the chain calls install.sh back only in those two modes. So the chain runs once.
#
# PRE-KEY REFUSALS. Options the chain does not carry (`--with-hook`, `--env-endpoint`; install.sh passes them as
# WITH_HOOK and ENV_ENDPOINT_GIVEN) are refused first, then the places the install writes to. The aify-env that runs the
# chain must be new enough and say yes to both abilities (stack-record.mjs) before the key resolver runs.
#
# WHERE THE CHAIN COMES FROM: `aify-env install`, run as its module, never through the `aify-env` command. An old one
# could read an argument as a start, which supersedes the running environment. aify-env's own install keeps a copy of
# Node, the packages and the commands, and writes what it did to `stack.json` (aify-env docs/STACK-INSTALL-v1.md).
#   A record whose aify-env can run this install: that one, with the recorded Node. When its files are not those of the
#     aify-env aify-comms is pinned to, it asks whether to bring the pinned one, and changes nothing without a yes.
#   No record, or a recorded aify-env that is too old or has files missing: the one aify-comms is pinned to, or
#     AIFY_INSTALL_ENV_SOURCE, is installed into a temporary folder. Its install step runs, and the folder is deleted.
#     The recorded Node and npm bring it when they work, so a Node version switch never moves the stack to another Node.
#   A linked checkout that is too old, or one that `npm link` put on PATH while there is no record: never replaced. It
#     stops and names what to run.
# A record that cannot be used is refused, never read as none. npm's global folder is never asked, checked or written.
# After the install PATH must find the recorded `aify-env` first; if not, this ends with 79 and names both. The install
# step says 79 for the same reason, and then has said so itself.
#
# APPROVAL is the operator's: an artifact tuple the catalogue does not hold needs `--approve <digest>`, which an
# unattended run passes as AIFY_INSTALL_APPROVE (digests separated by spaces), exactly as the refusal printed them.
# The pinned aify-env's hash among them is the yes to bringing it. After a no, or with nobody to ask, the last lines say
# which aify-env stayed and how to bring the pinned one.
#
# THE CHAIN'S KEY INPUT is never a temporary file, argv or the chain's environment: resolved by the installer's resolver
# (api-key-for-install.sh, beside this script), it reaches the chain on stdin (`--secret-stdin`). The chain and every installer it runs start without this service's
# key variables, so a later registration can only name the published reference.
#
# Exit: the chain's status; 64 for options the chain does not carry; 78 when the stack's folders cannot be written,
# aify-env here may not be replaced or could not be brought, or a stack record cannot be used; 79 when everything is
# installed and connected and only PATH is left to the user; 1 when the key cannot be resolved.
set -uo pipefail

CLIENT="${1:?client}"
URL="${2:?server url}"
INSTALLER="${3:?installer path}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

uncarried=""
[ "${WITH_HOOK:-false}" = true ] && uncarried="$uncarried --with-hook"
[ "${ENV_ENDPOINT_GIVEN:-false}" = true ] && uncarried="$uncarried --env-endpoint"
if [ -n "$uncarried" ]; then
  echo "install.sh:$uncarried: not carried by the guided-install chain yet, so nothing was written." >&2
  echo "  Rerun with --standalone to apply them on this installer's full path." >&2
  exit 64
fi

command -v node >/dev/null 2>&1 || {
  echo "No node was found on PATH, and this installer needs one to start; nothing was installed." >&2
  echo "  Switch your version manager to any Node, or install Node 24.11 or later within 24, then rerun this." >&2
  exit 78
}

source "$HERE/stack-record.sh"
[ -n "$STACK_RECORD" ] || {
  echo "The home folder is unknown, so whether this host has a stack record is unknown too; nothing was installed." >&2; exit 78; }

without_keys() { env -u AIFY_API_KEY -u CLAUDE_MCP_API_KEY "$@"; }

# Every folder the install writes to exists and is writable, or its nearest existing parent is. This creates nothing.
can_be_written() {
  local dir="$1" parent
  while [ ! -e "$dir" ] && [ ! -L "$dir" ]; do
    parent="$(dirname "$dir")" && [ "$parent" != "$dir" ] || return 1
    dir="$parent"
  done
  [ -d "$dir" ] && [ -w "$dir" ] && [ -x "$dir" ]
}
for folder in "$(dirname "$STACK_RECORD")" "$STACK_COMMANDS"; do
  can_be_written "$folder" || { echo "The stack's folder is not writable: $folder; nothing was installed." >&2; exit 78; }
done

# The checkout that `npm link`, or npm's install of a folder, put behind the aify-env on PATH. Read, never asked of npm.
npm_linked_checkout() {
  local on_path folder found
  on_path="$(command -v aify-env 2>/dev/null)" && [ -n "$on_path" ] || return 1
  folder="$(dirname "$(unix_path "$on_path")")"
  for found in "$folder/node_modules/aify-env" "$folder/../lib/node_modules/aify-env"; do
    [ -L "$found" ] || [ -e "$found/.git" ] || continue
    realpath "$found" 2>/dev/null || printf '%s\n' "$found"
    return 0
  done
  return 1
}

# <node> <npm-cli.js>, or two empty words for the Node and npm on PATH: brings aify-env into a temporary folder and sets
# CHAIN and CHAIN_NODE to that copy's, or refuses.
bring_env() {
  # The recorded npm's packages build with the recorded Node, so its folder comes first on PATH for them.
  local source npm=(env "PATH=$(dirname "$1"):$PATH" "$1" "$2")
  source="${AIFY_INSTALL_ENV_SOURCE:-$(node -p 'require(process.argv[1]).dependencies["aify-env"]' "$(native_path "$HERE/../mcp/stdio/package.json")")}" && [ -n "$source" ] || {
    echo "Which aify-env this aify-comms needs could not be read; nothing was installed." >&2; exit 78; }
  CHAIN_NODE="$1"
  # The `node` on PATH may be a version manager's script, so it is asked which program it runs.
  [ -n "$1" ] || { CHAIN_NODE="$(unix_path "$(node -p process.execPath)")"; npm=(npm); }
  FRESH="$(mktemp -d)" && [ -n "$FRESH" ] || { echo "No temporary folder could be made; nothing was installed." >&2; exit 78; }
  trap 'rm -rf "${FRESH:?}"' EXIT
  echo "Bringing aify-env ($source) into a temporary folder to run its install..." >&2
  # --install-links: npm only links a folder it is given, and the copy that is deleted below must never be a link.
  # npm 12 refuses Git dependencies and skips install scripts unless told otherwise. Older versions ignore both flags.
  without_keys "${npm[@]}" install -g --prefix "$(native_path "$FRESH")" --install-links --no-audit --no-fund \
    --allow-git=all --allow-scripts=node-pty,koffi "$source" || {
    echo "aify-env could not be brought from $source; nothing was installed. npm's own message is above." >&2; exit 78; }
  CHAIN="$(node "$(native_path "$STACK_RECORD_READER")" fresh "$(native_path "$CHAIN_NODE")" "$(native_path "$FRESH")" "$source")" || exit 78
  CHAIN="${CHAIN//$'\r'/}"
}

# Asks about a recorded aify-env that is not the pinned one, and brings the pinned one after a yes. Otherwise STAYED holds
# the last lines of this install. A source given by AIFY_INSTALL_ENV_SOURCE is not the pinned one, so nothing is offered.
STAYED=
offer_pinned_env() {
  local answer installed source digest node npm checkout reply="" found="" kept="" word
  [ -z "${AIFY_INSTALL_ENV_SOURCE:-}" ] || return 0
  answer="$(stack_record other aify-env)" || exit 78
  [ -n "$answer" ] || return 0
  { IFS= read -r installed; IFS= read -r source; IFS= read -r digest; IFS= read -r node; IFS= read -r npm; IFS= read -r checkout; } <<< "${answer//$'\r'/}"
  if [ -n "$checkout" ]; then
    STAYED="aify-env is a linked checkout and is never replaced: $checkout ($installed). This aify-comms was tested with $source."
    return 0
  fi
  for word in ${AIFY_INSTALL_APPROVE:-}; do
    if [ "$word" = "$digest" ]; then found=yes; else kept="$kept $word"; fi
  done
  AIFY_INSTALL_APPROVE="${kept# }"
  if [ -z "$found" ] && [ -t 0 ]; then
    { echo "The installed aify-env is not the one this aify-comms was tested with."
      echo "  installed: $installed"
      echo "  tested:    $source"
      printf 'Bring the tested aify-env and its aify-wrapper? That can also go back a version. [y/N] '; } >&2
    IFS= read -r reply || reply=
  fi
  case "$found$reply" in
    [yY]|[yY][eE][sS]) bring_env "${node:+$(unix_path "$node")}" "$npm" ;;
    *) STAYED="aify-env and aify-wrapper were not changed. This install kept $installed.
This aify-comms was tested with $source.
To bring that one and its aify-wrapper, which can also go back a version, run in Bash:
  AIFY_INSTALL_APPROVE=\"${AIFY_INSTALL_APPROVE:+$AIFY_INSTALL_APPROVE }$digest\" bash \"$INSTALLER\" --client $CLIENT $URL" ;;
  esac
}

if has_stack_record; then
  take_over=
  [ "${TAKE_OVER:-false}" = true ] && take_over=take-over
  answer="$(stack_record runnable aify-env "$take_over")" || exit 78
  { IFS= read -r how; IFS= read -r node; IFS= read -r file; IFS= read -r why; } <<< "${answer//$'\r'/}"
  case "$how" in
    run) CHAIN_NODE="$(unix_path "$node")"; CHAIN="$file"; offer_pinned_env ;;
    replace) echo "The recorded aify-env cannot run this install: $why." >&2
      bring_env "${node:+$(unix_path "$node")}" "$file" ;;
    *) echo "The stack record $STACK_RECORD could not be read; nothing was installed." >&2; exit 78 ;;
  esac
elif checkout="$(npm_linked_checkout)"; then
  echo "The aify-env on PATH is a linked checkout, and it is never replaced: $(native_path "$checkout"); nothing was installed." >&2
  echo "  Update it (git pull) and run its ./install.sh, then rerun this." >&2
  exit 78
else
  bring_env "" ""
fi

[ "${WITH_API_KEY:-false}" = true ] && KEY_MODE=--generate || KEY_MODE=
KEY="$(bash "$HERE/api-key-for-install.sh" $KEY_MODE)" || exit 1

args=(--connect "aify-comms=$URL" --client "$CLIENT" --installer "aify-comms=$INSTALLER")
[ -t 0 ] || args+=(--no-prompt)
[ "${TAKE_OVER:-false}" = true ] && args+=(--take-over-commands)
for digest in ${AIFY_INSTALL_APPROVE:-}; do args+=(--approve "$digest"); done
if [ -n "$KEY" ]; then
  args+=(--secret-stdin aify-comms.credentialRef)
  printf '%s' "$KEY" | without_keys "$CHAIN_NODE" "$CHAIN" "${args[@]}"
else
  without_keys "$CHAIN_NODE" "$CHAIN" "${args[@]}"
fi
status=$?
# An install that ended well while PATH still finds another aify-env would hide that the old one runs.
if [ "$status" -eq 0 ]; then
  has_stack_record || { echo "The install ended, but it left no stack record at $STACK_RECORD, so what it installed is unknown." >&2; exit 78; }
  stack_record on-path aify-env || status=$?
fi
case "$status" in 0|79) [ -z "$STAYED" ] || printf '%s\n' "$STAYED" >&2 ;; esac
exit "$status"
