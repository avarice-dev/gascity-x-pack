# shellcheck shell=bash
# Resolve this pack's persistent sessions by backing template (see pack_binding.py).
# Callers set CITY and GC_BIN.

pack_session_lookup() {
    local pack_dir
    pack_dir="${GC_PACK_DIR:-${PACK_DIR:-$(CDPATH= cd -- "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}}"
    GC_BIN="$GC_BIN" PYTHONDONTWRITEBYTECODE=1 \
        uv run --no-project python "$pack_dir/assets/pack_binding.py" "$1" "$CITY" "$pack_dir"
}

# Set RECIPIENT once, keeping an explicit override.  Fails instead of guessing.
ensure_mayor_recipient() {
    [ -n "$RECIPIENT" ] && return 0
    RECIPIENT="$(pack_session_lookup mayor)" && [ -n "$RECIPIENT" ]
}
