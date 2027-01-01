#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$project_root"

if [[ -x "$project_root/.venv/bin/python" ]]; then
    python="$project_root/.venv/bin/python"
else
    python="${PYTHON:-python3}"
fi

PYTHONPATH="$project_root${PYTHONPATH:+:$PYTHONPATH}" \
    exec "$python" "$project_root/src/main.py" "$@"
