#!/usr/bin/env bash
# Validate the shipped mode files without temp files or a running editor.
set -eu
cd -- "$(dirname -- "$0")/../.."
if command -v python3 >/dev/null 2>&1; then py=python3; else py=python; fi
"$py" - <<'PY'
import json
from pathlib import Path
export = Path('coding-env-setup/zoo-modes-export')
live = json.loads(Path('.roomodes').read_text(encoding='utf-8'))
portable = json.loads((export/'code-supervisor-qwen-worker.roomodes.json').read_text(encoding='utf-8'))
assert live == portable, 'workspace modes differ from portable JSON'
assert {m['slug']: m['groups'] for m in live['customModes']} == {'code-supervisor': ['read'], 'qwen-worker': ['read', 'edit', 'command']}, 'unexpected mode capabilities'
rule = '10-route-implementation-to-code-supervisor.md'
assert (Path('.roo/rules-orchestrator') / rule).read_text(encoding='utf-8') == (export/'orchestrator-route'/rule).read_text(encoding='utf-8'), 'routing rules differ'
try:
    import yaml
except ImportError:
    print('SKIP: optional YAML comparison (PyYAML not installed)')
else:
    assert yaml.safe_load((export/'code-supervisor-qwen-worker.export.yaml').read_text(encoding='utf-8')) == live, 'YAML export differs'
    print('PASS: YAML export matches active modes')
print('PASS: workspace and portable modes, permissions and routing rule agree')
PY
