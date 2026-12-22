#!/bin/bash
# stamp.sh — write service/_build_stamp.json from the host git checkout.
#
# Because the Dockerfile COPY's service/ into the image but .dockerignore
# excludes .git (the container has no git history of its own), the build SHA
# must be STAMPED into a file under service/ at build time. This script does
# that. Run it BEFORE `docker compose up -d --build` (redeploy.sh does so).
#
# Safe to run outside a git checkout: falls back to "unknown" (or the env
# GIT_SHA / GIT_BRANCH overrides). INSIDE one, it fails when git names no commit
# and leaves the stamp alone: the build would run as "unknown", or as clean, and
# nothing would say so (#109).

set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
OUT="$REPO_ROOT/service/_build_stamp.json"

# From inside, never `git -C <path>`: a shell with MSYS_NO_PATHCONV hands Windows programs `/c/...`, which they cannot read.
cd "$REPO_ROOT" || exit 1
checkout=false
if [ -e .git ]; then
  git rev-parse --verify HEAD >/dev/null || {
    echo "stamp.sh: git names no commit in $REPO_ROOT (its own words are above); nothing was stamped." >&2; exit 1; }
  checkout=true
fi

sha="unknown"
short="unknown"
branch="unknown"
version="0.0.0-dev"

# Release version comes from the repo-root VERSION file, the ONE place it is written
# (2026-08-03). Before that, four components each declared their own: the service said
# 0.1.0 (a stale SERVICE_VERSION in .env), its own default said 4.0.0, the bridge said
# 4.0.0 in seven hand-copied places, and the dashboard said 0.1.0 — while the actual
# releases were v0.1, v0.1.1, v0.1.2. None of them had ever been bumped by a release.
# Baking it into the stamp is the same trick already used for the sha: the container has
# no .git and no repo root, but service/ IS copied into the image.
if [ -n "${AIFY_VERSION:-}" ]; then
  version="$AIFY_VERSION"
elif [ -r "$REPO_ROOT/VERSION" ]; then
  # First non-empty, non-comment line; trailing CR stripped so a CRLF checkout on Windows
  # does not bake "0.1.2\r" into the stamp and out through the API.
  _v="$(grep -v '^[[:space:]]*#' "$REPO_ROOT/VERSION" | grep -v '^[[:space:]]*$' | head -1 | tr -d '\r' | xargs 2>/dev/null || echo "")"
  [ -n "$_v" ] && version="$_v"
fi

# Env overrides win (useful for CI where .git may be absent), then git. A supplied sha is RECORDED as
# one (`sha_from_env`), so the service reports it as an override and the doctor refuses to certify a
# value someone typed as the running build (v0.7 review).
sha_from_env="false"
if [ -n "${GIT_SHA:-}" ]; then
  sha="$GIT_SHA"
  short="${GIT_SHA:0:7}"
  sha_from_env="true"
elif $checkout; then
  sha="$(git rev-parse HEAD)"
  short="$(git rev-parse --short HEAD)"
fi

if [ -n "${GIT_BRANCH:-}" ]; then
  branch="$GIT_BRANCH"
elif $checkout; then
  branch="$(git rev-parse --abbrev-ref HEAD)"
fi

# DIRTY: uncommitted changes to code the image runs or serves (the same paths `aify-comms doctor`'s
# `service` check counts; mcp/stdio is served as the bridge manifest). A build from such a tree matches no commit, so reporting only HEAD's sha let the
# doctor say "serving HEAD" while the running code differed (v0.7 scan B19). Asked of the checkout
# whenever there is one, a supplied GIT_SHA included; a tree with no git reports false.
dirty="false"
if $checkout; then
  changed="$(git status --porcelain -- service mcp config Dockerfile \
    ':(exclude)service/tests' ':(exclude)service/**/*.test.mjs' 2>/dev/null)"
  if [ -n "$changed" ]; then
    dirty="true"
  fi
fi

built_at="$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || echo "")"

# Escape backslash + double-quote so a branch name containing them can't produce
# invalid JSON (git allows `"` and `\` in branch names; env overrides are unvalidated).
_json_escape() { printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'; }
sha="$(_json_escape "$sha")"
short="$(_json_escape "$short")"
branch="$(_json_escape "$branch")"
built_at="$(_json_escape "$built_at")"
version="$(_json_escape "$version")"

cat > "$OUT" <<EOF
{"sha":"$sha","short":"$short","branch":"$branch","built_at":"$built_at","version":"$version","dirty":$dirty,"sha_from_env":$sha_from_env}
EOF

echo "stamp.sh: wrote $OUT (version=$version sha=$short branch=$branch dirty=$dirty)"

# THE REGISTRATION SPEC served at /.well-known/aify-service (guided install S1), bound to this sha.
# The previous build's spec is removed FIRST, so a failed write leaves no spec rather than a stale one:
# the service answers 503 for a missing spec, and never serves one stamped for another build.
SPEC_OUT="$REPO_ROOT/service/_service_spec.json"
rm -f "$SPEC_OUT"
if printf '%s' "$sha" | grep -Eq '^[0-9a-f]{40}$' && command -v node >/dev/null 2>&1; then
  node mcp/stdio/service-spec-cli.mjs . "$sha" "$version" service/_service_spec.json \
    || echo "stamp.sh: no service spec written; /.well-known/aify-service will answer 503" >&2
else
  echo "stamp.sh: no service spec (no 40-hex sha or no node); /.well-known/aify-service will answer 503" >&2
fi
