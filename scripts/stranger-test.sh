#!/usr/bin/env bash
# stranger-test.sh -- clean-container stranger install validation.
#
# Runs INSIDE a clean container (CUDA base, e.g.
# nvidia/cuda:12.9.1-devel-ubuntu24.04 with git, curl, python3). It clones
# the engine repo at a pinned ref, installs the reviewed linux-release
# closure from public sources only (no GH_TOKEN, no staged wheels), and
# bootstraps pytest to prove the environment imports. Intended for CI on a
# GPU box with open resources; it downloads gigabytes (cu129 torch) and
# must NOT run as part of a normal checkout workflow.
#
# Knobs (environment):
#   ENGINE_REPO   public clone URL (default below; https, no token)
#   ENGINE_REF    branch, tag, or full SHA (default: master)
#   PROFILE       services extra under test (default: linux-release;
#                 only linux-release and its vendor-free tts-python-core
#                 slice are accepted -- vendor-bearing profiles are
#                 refused, see below)
#   WORK_DIR      scratch parent (default: mktemp under /tmp)
#   KEEP_WORK=1   keep the scratch tree for inspection
#   STRANGER_SMOKE=1  also execute services/tests/test_service_bootstrap.py
#
# Output: a timing receipt JSON, path printed on completion. Recording that
# receipt in the hub is a separate, owner-side step.
set -Eeuo pipefail

ENGINE_REPO="${ENGINE_REPO:-https://github.com/Capsize-Games/airunner.git}"
ENGINE_REF="${ENGINE_REF:-master}"
PROFILE="${PROFILE:-linux-release}"
WORK_DIR="${WORK_DIR:-$(mktemp -d /tmp/airunner-stranger.XXXXXX)}"
OUTPUT_FILE="${OUTPUT_FILE:-$PWD/stranger-receipt.json}"

# Reviewed public sources (release-planning/services/input-reviews/).
LOCK_REL="package/constraints-linux-nvidia-cu129-linux-release.txt"
# airunner-common 6.1.8 ships on PyPI now; the lock pin resolves
# from the public index (hash recorded in the lock itself).
COMMON_SHA="c93e956d75b14e7cd1e1bc66d29b516fb676b83c8e810ca04131eda430734f3a"
TORCH_INDEX="https://download.pytorch.org/whl/cu129"
PYTHON_REV="3.13.5"

# Every extra that pulls the deferred airunner-tts-vendor (upstream
# #2413), matched as exact comma-delimited tokens. Underscore variants
# (openvoice_cn, all_native, ...) are listed explicitly: a bare
# *,openvoice,* / *,all,* pattern does not match them, while a loose
# substring would wrongly refuse the vendor-free tts-python-core slice.
case ",${PROFILE}," in
    *,tts-python,*|*,headless,*|*,desktop,*|*,all,*|*,all_dev,*|*,all_native,*|*,all_dev_native,*|*,windows,*|*,openvoice,*|*,melotts,*|*,openvoice_cn,*|*,openvoice_jp,*|*,openvoice_kr,*|*,openvoice_tw,*|*,gruut_support,*)
        echo "ERROR: PROFILE='${PROFILE}' pulls the deferred airunner-tts-vendor (upstream #2413)." >&2
        echo "Use PROFILE=linux-release while OpenVoice/Melo remain deferred." >&2
        exit 1
        ;;
esac
# The only reviewed lock is the linux-release closure, so PROFILE cannot
# select a different install. Accept the release profile itself plus its
# vendor-free tts-python-core slice (covered by the same closure);
# refuse anything else rather than recording a misleading receipt.
case "${PROFILE}" in
    linux-release|tts-python-core) ;;
    *)
        echo "ERROR: PROFILE='${PROFILE}' is not validated by this script." >&2
        echo "Only linux-release (or its vendor-free tts-python-core slice," >&2
        echo "covered by the same closure) can be tested until per-profile locks exist." >&2
        exit 1
        ;;
esac
for cmd in git curl python3; do
    command -v "$cmd" >/dev/null || { echo "ERROR: missing ${cmd}" >&2; exit 1; }
done

started_all=$SECONDS
mkdir -p "$WORK_DIR"
if [ "${KEEP_WORK:-0}" != "1" ]; then
    trap 'rm -rf "$WORK_DIR"' EXIT
fi

log() { printf '[stranger %ss] %s\n' "$((SECONDS - started_all))" "$*"; }

log "cloning ${ENGINE_REPO}@${ENGINE_REF}"
git clone --quiet "$ENGINE_REPO" "$WORK_DIR/src"
git -C "$WORK_DIR/src" checkout --quiet "$ENGINE_REF"
cd "$WORK_DIR/src"
test -f "$LOCK_REL" || { echo "ERROR: lock ${LOCK_REL} missing" >&2; exit 1; }

LOCK_SHA="$(sha256sum "$LOCK_REL" | cut -d' ' -f1)"
# airunner-common 6.1.8 now ships on PyPI; the lock pin resolves
# from the public index directly (the former GitHub-URL rewrite
# is retired).
# docopt is the one pin resolved from the in-clone reviewed wheel:
# PyPI carries only the sdist, whose bytes differ from the recorded
# wheel hash, so the wheel is used hash-verified (same precedent as
# the retired common-wheel rewrite).
DOCOPT_WHEEL="$WORK_DIR/src/package/wheelhouse/docopt-0.6.2-py2.py3-none-any.whl"
DOCOPT_SHA="8423591f153f451e5ef653763edd922b9298e06071e0bcdfbc42bec8181a0d06"
test -f "$DOCOPT_WHEEL" || { echo "ERROR: documented wheel $DOCOPT_WHEEL missing" >&2; exit 1; }
DOCOPT_WHEEL_SHA="$(sha256sum "$DOCOPT_WHEEL" | cut -d' ' -f1)"
[ "$DOCOPT_WHEEL_SHA" = "$DOCOPT_SHA" ] || { echo "ERROR: docopt wheel hash drifted" >&2; exit 1; }
DOCOPT_URL="file://$DOCOPT_WHEEL"
DOCOPT_URL="$DOCOPT_URL" python3 - "$LOCK_REL" "$WORK_DIR/lock-public.txt" <<'PY'
import os
import sys

src, dst = sys.argv[1], sys.argv[2]
url = os.environ["DOCOPT_URL"]
lines = open(src, encoding="utf-8").read().splitlines(keepends=True)
out, swapped, i = [], False, 0
while i < len(lines):
    if not swapped and lines[i].startswith("docopt=="):
        assert "8423591f" in lines[i + 1], "docopt lock hash drifted; refusing to rewrite"
        # Bare path, not file:// : uv's direct-URL parser rejects a
        # file:// path carrying the continuation backslash. The hash
        # line stays for --require-hashes verification of the bytes.
        out.append(f"docopt @ {url.removeprefix('file://')} \\\n")
        i += 1  # keep the hash line: the wheel bytes verify against it
        swapped = True
        continue
    out.append(lines[i])
    i += 1
assert swapped, "docopt pin not found in lock"
open(dst, "w", encoding="utf-8").write("".join(out))
PY

# llama-cpp-python is the second pin resolved from public sources:
# the reviewed OSS build ships as a CI-built wheel (Actions artifact
# for staging), but PyPI carries only the sdist, so the stranger
# resolves the public version and builds it. Hash-guarded: refuses
# unless the committed lock matches the reviewed wheel first.
LLAMA_SHA="533636e23953d1efcf16ddf5862d963405e4bc0bccfc04ba90e9ee7afefefa75"
LLAMA_SHA="$LLAMA_SHA" python3 - "$WORK_DIR/lock-public.txt" "$WORK_DIR/lock-public-final.txt" <<'PY'
import os
import sys

src, dst = sys.argv[1], sys.argv[2]
sha = os.environ["LLAMA_SHA"]
lines = open(src, encoding="utf-8").read().splitlines(keepends=True)
out, swapped, i = [], False, 0
while i < len(lines):
    if not swapped and lines[i].startswith("llama-cpp-python=="):
        assert "ae7e4d77" in lines[i + 1], "llama lock hash drifted; refusing to rewrite"
        out.append("llama-cpp-python==0.3.21 \\\n")
        out.append(f"    --hash=sha256:{sha}\n")
        i += 2  # consume pin line and its single hash line
        swapped = True
        continue
    out.append(lines[i])
    i += 1
assert swapped, "llama-cpp-python pin not found in lock"
open(dst, "w", encoding="utf-8").write("".join(out))
PY
mv "$WORK_DIR/lock-public-final.txt" "$WORK_DIR/lock-public.txt"


log "creating venv (python ${PYTHON_REV})"
if ! command -v uv >/dev/null; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
fi
uv python install --quiet "$PYTHON_REV"
uv venv --quiet --python "$PYTHON_REV" "$WORK_DIR/venv"
VPY="$WORK_DIR/venv/bin/python"

if [ "$PROFILE" != "linux-release" ]; then
    log "PROFILE=${PROFILE} is a slice of the linux-release closure; installing the full closure"
fi
log "installing reviewed closure (public indexes only)"
# unsafe-best-match: certifi and friends are PyPI-only; with
# first-index-wins uv never reaches PyPI for them. Hashes still
# verify what gets installed, so best-match is safe here.
# shellcheck disable=SC2086
uv pip install --quiet --python "$VPY" --require-hashes \
    --index-strategy unsafe-best-match \
    --index-url https://pypi.org/simple --extra-index-url "$TORCH_INDEX" \
    -r "$WORK_DIR/lock-public.txt"

log "installing local services+native (no re-resolve)"
uv pip install --quiet --python "$VPY" --no-deps -e ./services -e ./native

log "bootstrapping pytest"
uv pip install --quiet --python "$VPY" pytest pytest-timeout
collect_started=$SECONDS
"$VPY" -m pytest --collect-only -q services/tests
collect_secs=$((SECONDS - collect_started))

smoke_status="skipped"
if [ "${STRANGER_SMOKE:-0}" = "1" ]; then
    if "$VPY" -m pytest -q services/tests/test_service_bootstrap.py; then
        smoke_status="passed"
    else
        smoke_status="failed"
    fi
fi

total_secs=$((SECONDS - started_all))
REF_SHA="$(git rev-parse HEAD)"
"$VPY" - "$OUTPUT_FILE" <<PY
import json, sys
json.dump({
    "engine_repo": "$ENGINE_REPO",
    "engine_ref": "$ENGINE_REF",
    "engine_sha": "$REF_SHA",
    "profile": "$PROFILE",
    "lock_profile": "linux-release",
    "profile_scope": "full linux-release closure installed; PROFILE is the label under test, not a separate lock",
    "lock": "$LOCK_REL",
    "lock_sha256": "$LOCK_SHA",
    "common_wheel_sha256": "$COMMON_SHA",
    "collect_only": "passed",
    "smoke": "$smoke_status",
    "durations": {"total_s": $total_secs, "collect_s": $collect_secs},
}, open(sys.argv[1], "w"), indent=2)
PY

log "done in ${total_secs}s (collect ${collect_secs}s, smoke ${smoke_status}); receipt: ${OUTPUT_FILE}"
