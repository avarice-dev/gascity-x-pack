#!/usr/bin/env sh
# Thin shim forwarding to canonical materialized script in overlay/.gc-scripts/
exec "$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)/overlay/.gc-scripts/guard-unclosed-bead.sh" "$@"
