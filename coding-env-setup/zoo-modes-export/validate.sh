#!/bin/sh
# validate.sh - POSIX sh + python3, read-only, no state changes
# Checks export artifacts against source .roomodes and route rule,
# plus the permission superset rule (supervisor groups >= each worker's).
# Paths can be overridden via env vars (used to test against temp copies).

set -e

ROOMODES="${ROOMODES:-.roomodes}"
EXPORT_JSON="${EXPORT_JSON:-coding-env-setup/zoo-modes-export/code-supervisor-qwen-worker.roomodes.json}"
EXPORT_YAML="${EXPORT_YAML:-coding-env-setup/zoo-modes-export/code-supervisor-qwen-worker.export.yaml}"
ROUTE_SRC="${ROUTE_SRC:-.roo/rules-orchestrator/10-route-implementation-to-code-supervisor.md}"
ROUTE_EXPORT="${ROUTE_EXPORT:-coding-env-setup/zoo-modes-export/orchestrator-route/10-route-implementation-to-code-supervisor.md}"
TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT

# Check 1: JSON export byte-identical to .roomodes (strip trailing newline for cmp)
if [ -f "$ROOMODES" ]; then
    if [ "$(tail -c 1 "$ROOMODES" | od -An -tx1)" = " 0a" ]; then
        tail -c -1 "$ROOMODES" > "$TMPD/roomodes_trimmed"
    else
        cat "$ROOMODES" > "$TMPD/roomodes_trimmed"
    fi
    if [ "$(tail -c 1 "$EXPORT_JSON" | od -An -tx1)" = " 0a" ]; then
        tail -c -1 "$EXPORT_JSON" > "$TMPD/export_json_trimmed"
    else
        cat "$EXPORT_JSON" > "$TMPD/export_json_trimmed"
    fi
    if cmp -s "$TMPD/roomodes_trimmed" "$TMPD/export_json_trimmed"; then
        echo "PASS: JSON export byte-identical to .roomodes"
    else
        echo "FAIL: JSON export not byte-identical to .roomodes"
        exit 1
    fi
else
    echo "SKIP: $ROOMODES does not exist (byte-identity check not run)"
fi

# Check 2: JSON slugs (exactly 3), no sensitive keys, permission superset, markers
EXPORT_JSON="$EXPORT_JSON" python3 -c "
import json, os, sys

def fail(msg):
    print('FAIL: ' + msg)
    sys.exit(1)

def norm(groups):
    out = {}
    for g in groups:
        if isinstance(g, str):
            out[g] = {}
        else:
            out[g[0]] = dict(g[1]) if len(g) > 1 and g[1] else {}
    return out

with open(os.environ['EXPORT_JSON'], encoding='utf-8') as f:
    data = json.load(f)
modes = data.get('customModes', [])
if len(modes) != 3:
    fail('expected exactly 3 modes, found %d' % len(modes))
by = {m['slug']: m for m in modes}
if len(by) != 3:
    fail('duplicate slugs')
for s in ['code-supervisor', 'qwen-worker', 'cloud-worker']:
    if s not in by:
        fail('missing ' + s + ' slug')
if 'code' in by:
    fail('unexpected code slug')
for m in modes:
    for bad in ['apiKey', 'modelId', 'baseUrl', 'apiProvider']:
        if bad in m:
            fail('sensitive key ' + bad + ' found')
print('PASS: JSON has exactly 3 modes (by slug) and no sensitive keys')

sup = norm(by['code-supervisor']['groups'])
workers = ['qwen-worker', 'cloud-worker']
wg = {w: norm(by[w]['groups']) for w in workers}
for w in workers:
    for g in wg[w]:
        if g not in sup:
            fail('supervisor missing group %s for %s' % (g, w))
    if 'edit' in sup and sup['edit'].get('fileRegex') is not None:
        if sup['edit'].get('fileRegex') != wg[w].get('edit', {}).get('fileRegex'):
            fail('edit fileRegex mismatch between supervisor and ' + w)
    if wg[w].get('edit', {}).get('fileRegex') is not None:
        if sup.get('edit', {}).get('fileRegex') != wg[w]['edit']['fileRegex']:
            fail('edit fileRegex mismatch between supervisor and ' + w)
union = set()
for w in workers:
    union |= set(wg[w])
extra = set(sup) - union
if extra:
    fail('supervisor has group(s) no worker has: ' + ', '.join(sorted(extra)))
if set(wg['qwen-worker']) != set(wg['cloud-worker']):
    print('WARN: qwen-worker and cloud-worker groups differ')
print('PASS: supervisor groups ' + str(sorted(sup)) + ' cover each worker, no extra groups, fileRegex consistent')

if 'Delegate-only' not in by['code-supervisor'].get('customInstructions', ''):
    fail('supervisor instructions missing Delegate-only marker')
for w in workers:
    if 'never use new_task' not in by[w].get('customInstructions', ''):
        fail(w + ' instructions missing \"never use new_task\"')
print('PASS: instruction markers present')
" || exit 1

# Check 3: YAML field values match JSON for all 3 modes (matched by slug)
EXPORT_JSON="$EXPORT_JSON" EXPORT_YAML="$EXPORT_YAML" python3 -c "
import json, os, sys

def fail(msg):
    print('FAIL: ' + msg)
    sys.exit(1)

def norm(groups):
    out = {}
    for g in groups:
        if isinstance(g, str):
            out[g] = {}
        else:
            out[g[0]] = dict(g[1]) if len(g) > 1 and g[1] else {}
    return out

try:
    import yaml
except ImportError:
    print('SKIP: PyYAML not available, using slug check for YAML')
    with open(os.environ['EXPORT_YAML'], encoding='utf-8') as f:
        content = f.read()
    for s in ['code-supervisor', 'qwen-worker', 'cloud-worker']:
        if 'slug: ' + s not in content:
            fail('YAML missing slug ' + s)
    print('PASS: YAML contains all 3 slugs (PyYAML unavailable)')
else:
    with open(os.environ['EXPORT_JSON'], encoding='utf-8') as f:
        jmodes = {m['slug']: m for m in json.load(f)['customModes']}
    with open(os.environ['EXPORT_YAML'], encoding='utf-8') as f:
        ymodes_list = yaml.safe_load(f).get('customModes', [])
    if len(ymodes_list) != 3:
        fail('YAML customModes count mismatch (expected 3, found %d)' % len(ymodes_list))
    ymodes = {m.get('slug'): m for m in ymodes_list}
    if set(ymodes) != set(jmodes):
        fail('YAML/JSON slug sets differ')
    for slug, j in jmodes.items():
        y = ymodes[slug]
        for key in ['name', 'description', 'roleDefinition', 'whenToUse']:
            if y.get(key) != j.get(key):
                fail('%s %s mismatch' % (slug, key))
        if norm(y.get('groups', [])) != norm(j.get('groups', [])):
            fail('%s groups mismatch' % slug)
        if (y.get('customInstructions') or '').strip() != (j.get('customInstructions') or '').strip():
            fail('%s customInstructions mismatch' % slug)
    print('PASS: YAML field values match JSON for all 3 modes')
" || exit 1

# Check 4: Route copy cmp-identical when source exists
if [ -f "$ROUTE_SRC" ]; then
    if [ "$(tail -c 1 "$ROUTE_SRC" | od -An -tx1)" = " 0a" ]; then
        tail -c -1 "$ROUTE_SRC" > "$TMPD/route_src_trimmed"
    else
        cat "$ROUTE_SRC" > "$TMPD/route_src_trimmed"
    fi
    if [ "$(tail -c 1 "$ROUTE_EXPORT" | od -An -tx1)" = " 0a" ]; then
        tail -c -1 "$ROUTE_EXPORT" > "$TMPD/route_export_trimmed"
    else
        cat "$ROUTE_EXPORT" > "$TMPD/route_export_trimmed"
    fi
    if cmp -s "$TMPD/route_src_trimmed" "$TMPD/route_export_trimmed"; then
        echo "PASS: Route export byte-identical to source"
    else
        echo "FAIL: Route export not byte-identical to source"
        exit 1
    fi
else
    echo "SKIP: Route source $ROUTE_SRC does not exist"
fi

# Check 5: Export paths not ignored by git (skipped for overridden paths outside a repo)
for f in "$EXPORT_JSON" "$EXPORT_YAML" "$ROUTE_EXPORT"; do
    if git check-ignore -q "$f" 2>/dev/null; then
        echo "FAIL: $f is git-ignored"
        exit 1
    else
        echo "PASS: $f is not git-ignored"
    fi
done

echo "All checks passed."
exit 0
