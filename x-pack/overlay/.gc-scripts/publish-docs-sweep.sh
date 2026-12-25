#!/usr/bin/env sh
# Thin wrapper over `gc_ops.py publish`. Exit 0 published, 75 transient (rerun is safe), 1 refused.
exec env PYTHONDONTWRITEBYTECODE=1 python3 "$(dirname -- "$0")/gc_ops.py" publish --kind docs-sweep "$@"
