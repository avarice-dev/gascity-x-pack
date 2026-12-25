# gc `<binding>` land

Usage: `gc <binding> land <branch> [--repo <path>] [--target <branch>] [--ff-only|--merge] [--push] [--json]`

Directly land a completed branch onto the target branch (default `main`)
without pull-request workflows. Defaults to `--ff-only` and does not push
unless `--push` is explicitly passed.
