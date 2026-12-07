#!/usr/bin/env bash
set -eu
here=$(cd -- "$(dirname -- "$0")" && pwd)
if command -v cygpath >/dev/null 2>&1; then here=$(cygpath -m "$here"); fi
if command -v python3 >/dev/null 2>&1; then py=python3; else py=python; fi
if [ "${1:-}" = --hermes-worker ]; then
    shift
    exec "$py" "$here/hermes-setup/configure_worker.py" "$@"
fi
printf '%s\n' 'Project rules only; no software or hooks installed. For a Windows model host see llm-server-setup/windows-ollama-setup.md.'
exec "$py" "$here/project_rules.py" "$@"
