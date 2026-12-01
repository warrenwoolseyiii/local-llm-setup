"""Copy the three supported clients' project instructions. No global changes or installs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from contextlib import ExitStack
from tempfile import NamedTemporaryFile

SOURCE = Path(__file__).resolve().parents[1]
FILES = ('.hermes.md', '.roomodes', '.github/copilot-instructions.md',
         '.roo/rules/10-engineering.md', '.roo/rules-orchestrator/10-route-implementation-to-code-supervisor.md')
RECEIPT = '.local-llm-rules.json'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checked(root, name):
    path = root
    dest = root / name
    for part in Path(name).parts:
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError(f'Refusing link/reparse point: {path}')
        if path != dest and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f'Expected a directory: {path}')
    return dest


def shadowed_rules(root, missing):
    fallbacks = []
    if '.hermes.md' in missing:
        fallbacks += ['HERMES.md', 'AGENTS.override.md', 'AGENTS.md', 'agents.md', 'CLAUDE.md', 'claude.md', '.cursorrules', '.cursor/rules']
    if '.roo/rules/10-engineering.md' in missing:
        fallbacks += ['.roorules', '.clinerules']
    if '.roo/rules-orchestrator/10-route-implementation-to-code-supervisor.md' in missing:
        fallbacks += ['.roorules-orchestrator', '.clinerules-orchestrator']
    return sorted({name for name in fallbacks if os.path.lexists(root / name)})


def remove_if_same_file(path, original):
    # Do not unlink a replacement if another process renamed our file away.
    if path.exists() and os.path.samestat(path.lstat(), original):
        path.unlink()


def run(root, apply=False, remove=False):
    root = root.absolute()
    checked(Path(root.anchor), root.relative_to(root.anchor))
    if not root.is_dir():
        raise ValueError(f'Project directory does not exist: {root}')
    receipt = checked(root, RECEIPT)
    files = {name: checked(root, name) for name in FILES}
    owned = json.loads(receipt.read_text(encoding='utf-8')) if receipt.exists() else {}
    if not isinstance(owned, dict) or any(k not in FILES or not isinstance(v, str) or not re.fullmatch('[a-f0-9]{64}', v) for k, v in owned.items()):
        raise ValueError(f'Invalid install receipt: {receipt}; inspect manually.')
    if remove:
        for name, old in owned.items():
            target = files[name]
            if target.is_file() and digest(target.read_bytes()) == old:
                target.unlink()
                print(f'Removed {name}')
            elif target.exists():
                print(f'Kept modified {name}')
        if receipt.exists():
            receipt.unlink()
        return

    missing, conflicts = {}, []
    for name, target in files.items():
        source = (SOURCE / name).read_bytes()
        if not target.exists():
            missing[name] = source
            print(f'Add   {name}')
        elif target.is_file() and target.read_bytes() == source:
            print(f'Keep  {name}')
        else:
            conflicts.append(name)
    conflicts.extend(shadowed_rules(root, missing))
    if conflicts:
        raise ValueError('Nothing installed. Review/merge existing files manually: ' + ', '.join(conflicts))
    if not apply or not missing:
        return
    with ExitStack() as rollback:
        for name, data in missing.items():
            target = files[name]
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as f:
                rollback.callback(remove_if_same_file, target, os.fstat(f.fileno()))
                f.write(data)
            owned[name] = digest(data)
        with NamedTemporaryFile('w', encoding='utf-8', dir=root, prefix='.local-llm-', delete=False) as tmp:
            temp_path = Path(tmp.name)
            rollback.callback(remove_if_same_file, temp_path, os.fstat(tmp.fileno()))
            json.dump(owned, tmp, indent=2)
            tmp.write('\n')
        temp_path.replace(receipt)
        rollback.pop_all()


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=(__doc__ or '') + ' Default: preview.')
    p.add_argument('--project', type=Path, default=Path.cwd(), help='existing, approved project root')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true', help='copy missing files only')
    mode.add_argument('--remove', action='store_true', help='remove only unchanged files owned by this installation')
    args = p.parse_args()
    try:
        run(args.project, args.apply, args.remove)
    except (OSError, ValueError) as error:
        sys.exit(str(error))
