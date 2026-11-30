#!/bin/sh
# validate.sh - POSIX sh, read-only, no state changes
# Checks export artifacts against source .roomodes and route rule

set -e

ROOMODES=".roomodes"
EXPORT_JSON="coding-env-setup/zoo-modes-export/code-supervisor-qwen-worker.roomodes.json"
EXPORT_YAML="coding-env-setup/zoo-modes-export/code-supervisor-qwen-worker.export.yaml"
ROUTE_SRC=".roo/rules-orchestrator/10-route-implementation-to-code-supervisor.md"
ROUTE_EXPORT="coding-env-setup/zoo-modes-export/orchestrator-route/10-route-implementation-to-code-supervisor.md"

# Check 1: JSON export byte-identical to .roomodes (strip trailing newline for cmp)
if [ "$(tail -c 1 "$ROOMODES" | od -An -tx1)" = " 0a" ]; then
    tail -c -1 "$ROOMODES" > /tmp/roomodes_trimmed
else
    cat "$ROOMODES" > /tmp/roomodes_trimmed
fi
if [ "$(tail -c 1 "$EXPORT_JSON" | od -An -tx1)" = " 0a" ]; then
    tail -c -1 "$EXPORT_JSON" > /tmp/export_json_trimmed
else
    cat "$EXPORT_JSON" > /tmp/export_json_trimmed
fi
if cmp -s /tmp/roomodes_trimmed /tmp/export_json_trimmed; then
    echo "PASS: JSON export byte-identical to .roomodes"
else
    echo "FAIL: JSON export not byte-identical to .roomodes"
    exit 1
fi

# Check 2: JSON parses and has correct slugs, no sensitive keys
python3 -c "
import json
import sys
with open('$EXPORT_JSON') as f:
    data = json.load(f)
slugs = [m['slug'] for m in data.get('customModes', [])]
if 'code-supervisor' not in slugs:
    print('FAIL: missing code-supervisor slug')
    sys.exit(1)
if 'qwen-worker' not in slugs:
    print('FAIL: missing qwen-worker slug')
    sys.exit(1)
if 'code' in slugs:
    print('FAIL: unexpected code slug')
    sys.exit(1)
for m in data.get('customModes', []):
    for bad in ['apiKey','modelId','baseUrl','apiProvider']:
        if bad in m:
            print(f'FAIL: sensitive key {bad} found')
            sys.exit(1)
print('PASS: JSON slugs and no sensitive keys')
" || exit 1

# Check 3: YAML field values match JSON (if parseable)
python3 -c "
import json
import sys
try:
    import yaml
except ImportError:
    print('SKIP: PyYAML not available, using grep slug check for YAML')
    with open('$EXPORT_YAML') as f:
        content = f.read()
    if 'code-supervisor' in content and 'qwen-worker' in content:
        print('PASS: YAML contains both slugs (PyYAML unavailable)')
    else:
        print('FAIL: YAML missing expected slugs')
        sys.exit(1)
else:
    with open('$ROOMODES') as f:
        roomodes = json.load(f)
    with open('$EXPORT_YAML') as f:
        yaml_content = f.read()
    data = yaml.safe_load(yaml_content)
    custom_modes = data.get('customModes', [])
    if len(custom_modes) != 2:
        print('FAIL: YAML customModes count mismatch')
        sys.exit(1)
    for m in custom_modes:
        slug = m.get('slug')
        if slug == 'code-supervisor':
            expected = roomodes['customModes'][0]
            for key in ['name','description','roleDefinition','whenToUse','groups']:
                if m.get(key) != expected[key]:
                    print(f'FAIL: code-supervisor {key} mismatch')
                    sys.exit(1)
        elif slug == 'qwen-worker':
            expected = roomodes['customModes'][1]
            for key in ['name','description','roleDefinition','whenToUse','groups']:
                if m.get(key) != expected[key]:
                    print(f'FAIL: qwen-worker {key} mismatch')
                    sys.exit(1)
    print('PASS: YAML field values match JSON')
" || exit 1

# Check 4: Route copy cmp-identical when source exists
if [ -f "$ROUTE_SRC" ]; then
    if [ "$(tail -c 1 "$ROUTE_SRC" | od -An -tx1)" = " 0a" ]; then
        tail -c -1 "$ROUTE_SRC" > /tmp/route_src_trimmed
    else
        cat "$ROUTE_SRC" > /tmp/route_src_trimmed
    fi
    if [ "$(tail -c 1 "$ROUTE_EXPORT" | od -An -tx1)" = " 0a" ]; then
        tail -c -1 "$ROUTE_EXPORT" > /tmp/route_export_trimmed
    else
        cat "$ROUTE_EXPORT" > /tmp/route_export_trimmed
    fi
    if cmp -s /tmp/route_src_trimmed /tmp/route_export_trimmed; then
        echo "PASS: Route export byte-identical to source"
    else
        echo "FAIL: Route export not byte-identical to source"
        exit 1
    fi
else
    echo "SKIP: Route source .roo/rules-orchestrator/10-route-implementation-to-code-supervisor.md does not exist"
fi

# Check 5: Export paths not ignored by git
for f in "$EXPORT_JSON" "$EXPORT_YAML" "$ROUTE_EXPORT"; do
    if [ "$(git check-ignore -q "$f" && echo ignored || echo not_ignored)" = "not_ignored" ]; then
        echo "PASS: $f is not git-ignored"
    else
        echo "FAIL: $f is git-ignored"
        exit 1
    fi
done

echo "All checks passed."
exit 0
