#!/usr/bin/env sh
# Thin shim forwarding to canonical materialized library in overlay/.gc-scripts/
# shellcheck source=../../overlay/.gc-scripts/lib-worker-env.sh
. "$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)/overlay/.gc-scripts/lib-worker-env.sh"
