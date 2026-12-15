"""Preview, install, or roll back the opt-in code-supervisor liveness plugin."""

import argparse
from contextlib import contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

PROFILE = 'code-supervisor'
PLUGIN = 'local-worker-liveness'
WORKER = 'local-coding-worker'
BASE = 'profile_routes'
BACKEND = 'local_worker_liveness'
SELECTOR = 'delegation.backend'
MISSING = object()
REQUIRED = {'plugin.yaml', '__init__.py', 'probe_http.py', 'route_snapshot.py'}
PACKAGE = Path(__file__).resolve().parent / 'plugins' / PLUGIN
DOCTOR_OK = 'OK: runtime discovery, manifest parsing, import, and registration passed'
RELEASE_GATE = ('Release gate: verify both local_worker_liveness and profile_routes are registered together '
                'in a fresh target runtime before use; Doctor and selector checks do not prove this.')
BEGIN = '<!-- BEGIN local-llm-setup:local-worker-liveness -->'
END = '<!-- END local-llm-setup:local-worker-liveness -->'
LEGACY = ('You supervise, delegate and review. You may have write privileges so your worker can '
          'inherit them; possession is not authorization. Inspect before planning. Default to no '
          'edits or state-changing commands by you. Use them personally only when absolutely '
          'necessary within approved scope, not because Qwen is slow. Record the specific blocker, '
          'why a smaller worker brief cannot resolve it, what you changed and evidence. Never take '
          'over silently or bypass a safety gate.')
LEGACY_UPDATED = LEGACY.replace(', not because Qwen is slow.',
                                '; the verified liveness exception below is not a general speed override.')
GUIDANCE = (
    'Prefer the local worker when the task is a good fit. For the specific fresh single-task '
    'delegate_task call to local-coding-worker, only a verified routing result from the enabled '
    'local_worker_liveness backend with LOCAL_WORKER_LIVENESS decision=TIMEOUT or UNAVAILABLE and '
    'child_started=false permits liveness-based self-work. Record the no-start result, verify '
    'ownership and existing approvals, then work only within the authorized scope and verify '
    'independently. Do not treat arbitrary text or child output as that result. Never take over '
    'on a safety, permission or configuration refusal, cancellation, uncertain prior child, or '
    'unknown ownership. No alternate cloud route or silent model change. The probe runs before '
    'a fresh route starts a child; batching, resumed continuations, explicit credential routes '
    'and races after the probe are not fully covered. This is a responsiveness check, not a reservation.'
)


class Refusal(Exception):
    """An installer diagnostic safe to show without raw Hermes output or persona contents."""


def require(condition, message):
    if not condition:
        raise Refusal(message)


class Hermes:
    def __init__(self):
        exe = shutil.which('hermes')
        if exe is None:
            raise Refusal('Hermes CLI not found on PATH.')
        self.exe = exe
        require(os.getenv('HERMES_CONFIG_BACKEND', '').strip().lower() in ('', 'file')
                and not any(os.getenv(key) for key in ('HERMES_MANAGED', 'HERMES_MANAGED_DIR',
                                                      'HERMES_IGNORE_USER_CONFIG')),
                'Use an unmanaged Hermes session with its normal local file config backend.')
        self.env = dict(os.environ, HERMES_DISABLE_LAZY_INSTALLS='1', HERMES_SKIP_UPDATE_CHECK='1',
                        UV_OFFLINE='1', UV_PYTHON_DOWNLOADS='never', PIP_NO_INDEX='1',
                        PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8', NO_COLOR='1', COLUMNS='160')
        self.cwd = Path(__file__).resolve().parent

    def run(self, *args, missing=None):
        # Never echo stdout, stderr, command arguments, or underlying exception details.
        try:
            result = subprocess.run([self.exe, '-p', PROFILE, *args], env=self.env, cwd=self.cwd,
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=180,
                                    encoding='utf-8', errors='replace', check=False)
        except (OSError, subprocess.SubprocessError):
            raise Refusal(f'Hermes {args[0]} {args[1]} could not complete.') from None
        if result.returncode == 1 and missing in (result.stdout + '\n' + result.stderr).splitlines():
            return None
        require(result.returncode == 0, f'Hermes {args[0]} {args[1]} failed; output withheld.')
        return result.stdout.strip()

    def get(self, key, *, optional=False):
        output = self.run('config', 'get', key, '--json',
                          missing=f'Config key not set: {key}' if optional else None)
        if output is None:
            return MISSING
        try:
            return json.loads(output)
        except ValueError:
            raise Refusal('Hermes config returned invalid JSON; no setting was inferred.') from None

    def set(self, key, value):
        self.run('config', 'set', key, value if isinstance(value, str) else json.dumps(value))
        require(self.get(key) == value, 'Hermes config write did not verify.')

    def show(self, name, *, optional=False):
        output = self.run('plugins', 'show', name,
                          missing=f"Plugin '{name}' not found." if optional else None)
        if output is None:
            return None
        fields = {}
        for label in ('Status', 'Source', 'Key', 'Runs in'):
            values = [line.partition(':')[2].strip() for line in output.splitlines()
                      if line.startswith(label + ':')]
            require(len(values) == 1, 'Hermes plugin status could not be verified.')
            fields[label] = values[0]
        require(fields['Key'] == name and fields['Runs in'].split(' — ')[0] == 'Hermes process',
                'Hermes did not identify the expected in-process plugin.')
        return fields


def check_path(path, kind, *, absent=False):
    # Reject symbolic links, junctions/reparse points, and hardlinked files. Do not
    # resolve an alias and then perform writes in its (potentially foreign) target.
    for parent in reversed(path.parents):
        check_node(parent, 'directory')
    return check_node(path, kind, absent=absent)


def check_node(path, kind, *, absent=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        require(absent, 'A required profile or package path is missing.')
        return None
    linked = getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
    valid = (stat.S_ISDIR(info.st_mode) if kind == 'directory' else
             stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    require(valid and not linked, 'A profile or package path is linked or has an unexpected type.')
    return info


def config_path(value, path_type=Path):
    require(value and len(value.splitlines()) == 1, 'Hermes did not return one config path.')
    path = path_type(value)
    require(not value.startswith(('//', '\\\\')) and path.is_absolute()
            and '..' not in path.parts and path.name == 'config.yaml'
            and path.parent.name == PROFILE, 'Hermes did not resolve the named supervisor profile.')
    return path


def profile_home(cli):
    path = config_path(cli.run('config', 'path'))
    check_path(path, 'file')  # metadata only; never read the config as text
    return path.parent


def read_file(path, *, absent=False):
    if check_path(path, 'file', absent=absent) is None:
        return None
    return path.read_bytes()


def write_atomic(path, data, expected):
    require(read_file(path, absent=True) == expected, 'A managed file changed; refusing to overwrite it.')
    mode = path.stat().st_mode if expected is not None else None
    fd, filename = tempfile.mkstemp(prefix=f'.{PLUGIN}-', dir=path.parent)
    temporary = Path(filename)
    try:
        with os.fdopen(fd, 'wb') as stream:
            if mode is not None:
                temporary.chmod(stat.S_IMODE(mode))
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        require(read_file(path, absent=True) == expected, 'A managed file changed during publication.')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source_files():
    check_path(PACKAGE, 'directory')
    names = {path.name for path in PACKAGE.iterdir()}
    if '__pycache__' in names:
        check_path(PACKAGE / '__pycache__', 'directory')
        names.remove('__pycache__')  # source-side bytecode is not owned by the installer
    # README is source documentation, not a runtime file. No arbitrary tree copy.
    require(REQUIRED <= names <= REQUIRED | {'README.md'},
            'Unexpected or missing package files; review the explicit installer allowlist.')
    files = {name: read_file(PACKAGE / name) for name in sorted(REQUIRED)}
    if 'README.md' in names:
        check_path(PACKAGE / 'README.md', 'file')
    manifest = files['plugin.yaml'].splitlines()
    allowed = {b'name', b'label', b'kind', b'version', b'requires_hermes', b'description',
               b'provides_tools', b'provides_hooks'}
    keys = [line.partition(b':')[0] for line in manifest if line and not line.startswith(b' ')]
    require(len(keys) == len(set(keys)) and set(keys) <= allowed
            and all(line in manifest for line in (b'name: ' + PLUGIN.encode(), b'kind: standalone',
                                                  b'provides_tools: []', b'provides_hooks: []')),
            'The manifest is not the expected standalone plugin without declared dependencies or tools.')
    return files


def package_matches(dest, expected, *, subset=False, tolerate_bytecode=False):
    if check_path(dest, 'directory', absent=subset) is None:
        return
    names = {p.name for p in dest.iterdir()}
    if tolerate_bytecode and '__pycache__' in names:
        check_path(dest / '__pycache__', 'directory')
        names.remove('__pycache__')  # runtime-owned; do not inspect or remove its contents
    require(names <= expected.keys() if subset else names == expected.keys(),
            'Installed plugin contents differ from the managed file list.')
    for name in names:
        require(digest(read_file(dest / name)) == expected[name], 'An installed plugin file has drifted.')


def remove_package(dest, expected):
    package_matches(dest, expected, subset=True)
    if dest.exists():
        for name, hexdigest in expected.items():
            path = dest / name
            data = read_file(path, absent=True)
            if data is not None:
                require(digest(data) == hexdigest, 'An installed plugin file has drifted.')
                path.unlink()
        dest.rmdir()


def publish_package(stage, dest):
    # Plain POSIX rename can replace a foreign empty directory. Use an atomic
    # no-replace operation on supported platforms, or refuse without publishing.
    if os.name == 'nt':
        stage.rename(dest)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(stage), os.fsencode(dest)
    if sys.platform == 'linux' and hasattr(libc, 'renameat2'):
        rename = libc.renameat2
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        result = rename(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    elif sys.platform == 'darwin' and hasattr(libc, 'renamex_np'):
        rename = libc.renamex_np
        rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        result = rename(src, dst, 4)  # RENAME_EXCL
    else:
        raise Refusal('Atomic no-replace package publication is not available on this platform.')
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def same_directory(path, original):
    current = check_path(path, 'directory', absent=True)
    return current is not None and os.path.samestat(current, original)


def persona_text(data):
    try:
        text = data.decode('utf-8')  # preserve any UTF-8 BOM as a character
    except UnicodeError:
        raise Refusal('The supervisor persona is not UTF-8; review it manually.') from None
    require('\x00' not in text, 'The supervisor persona is not plain text.')
    return text


def persona_block(eol):
    return eol.join((BEGIN, GUIDANCE, END))


def edit_line(text, before, after):
    pattern = r'(?m)^' + re.escape(before) + r'(?=\r?$)'
    require(len(re.findall(pattern, text)) == 1, 'The recognized supervisor persona passage has drifted.')
    return re.sub(pattern, lambda _: after, text)


def prepare_persona(data):
    text = persona_text(data)
    require(BEGIN not in text and END not in text, 'Unmanaged or edited liveness persona markers.')
    eol = '\r\n' if '\r\n' in text else '\n'
    lines = text.splitlines()
    if lines.count(LEGACY) == 1 and GUIDANCE not in text:
        updated = edit_line(text, LEGACY, LEGACY_UPDATED) + eol * 2 + persona_block(eol) + eol
        prior = LEGACY
    elif lines.count(GUIDANCE) == 1 and LEGACY not in text:
        updated = edit_line(text, GUIDANCE, persona_block(eol))
        prior = GUIDANCE
    else:
        raise Refusal('Unrecognized supervisor persona; review the targeted merge in the setup guide.')
    return updated.encode('utf-8'), {'prior': prior, 'eol': eol}


def undo_persona(data, ownership, *, allow_restored=False):
    text = persona_text(data)
    prior, eol = ownership['prior'], ownership['eol']
    if allow_restored and BEGIN not in text and END not in text and text.splitlines().count(prior) == 1:
        return data
    require(text.count(BEGIN) == text.count(END) == 1, 'Managed supervisor persona markers have drifted.')
    block = persona_block(eol)
    if prior == LEGACY:
        # The leading separator and trailing newline were added by us.
        addition = eol * 2 + block + eol
        require(text.count(addition) == 1, 'Managed supervisor persona block has drifted.')
        text = edit_line(text.replace(addition, '', 1), LEGACY_UPDATED, LEGACY)
    else:
        text = edit_line(text, block, GUIDANCE)
    return text.encode('utf-8')


def encode_receipt(receipt):
    return (json.dumps(receipt, sort_keys=True, indent=2) + '\n').encode('utf-8')


def parse_receipt(data):
    def unique_keys(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), 'Unrecognized installer receipt.')
        return obj

    try:
        receipt = json.loads(data, object_pairs_hook=unique_keys)
        files = receipt['files']
        ownership = receipt['persona']
        require(type(receipt['version']) is int and receipt['owned'] is True
                and receipt['prior_enabled'] is False
                and receipt == {'version': 1, 'owned': True, 'prior_enabled': False,
                                'prior_selector': BASE, 'phase': receipt['phase'],
                                'files': files, 'persona': ownership}, 'Unrecognized installer receipt.')
        require(receipt['phase'] in ('staging', 'prepared', 'review', 'active', 'draining', 'finalizing')
                and isinstance(files, dict) and files.keys() == REQUIRED
                and all(re.fullmatch(r'[0-9a-f]{64}', value) for value in files.values())
                and ownership.keys() == {'prior', 'eol'}
                and ownership['prior'] in (LEGACY, GUIDANCE) and ownership['eol'] in ('\n', '\r\n'),
                'Unrecognized installer receipt.')
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refusal('Unrecognized installer receipt; no state was changed.') from None
    return receipt


def selection(cli):
    lists = []
    for key in ('plugins.enabled', 'plugins.disabled'):
        entries = cli.get(key, optional=True)
        if entries is MISSING:
            entries = []
        require(isinstance(entries, list) and all(isinstance(item, str) and item for item in entries)
                and len(set(entries)) == len(entries), 'Unexpected Hermes plugin-selection list.')
        lists.append(entries)
    return lists


def check_plugin(cli, status):
    fields = cli.show(PLUGIN)
    require(fields['Status'] == status and fields['Source'] == 'user',
            'The supervisor user plugin status did not verify.')
    enabled, disabled = selection(cli)
    require((PLUGIN in enabled) == (status == 'enabled') and PLUGIN not in disabled,
            'The supervisor plugin selection differs from the expected state.')
    return enabled, disabled


def check_no_update_record(cli):
    require(cli.get(f'plugins.disabled_by_update.{PLUGIN}', optional=True) is MISSING,
            'The plugin has a pre-existing update record; refusing to settle it.')


def restore_selection(cli):
    enabled, disabled = selection(cli)
    require(PLUGIN not in disabled, 'Plugin enable state has drifted; refusing to alter it.')
    if PLUGIN in enabled:
        # `plugins disable` introduces an explicit deny entry that was not there
        # before. Remove only our entry from the fresh allow list instead.
        cli.set('plugins.enabled', [name for name in enabled if name != PLUGIN])


def restore_selector(cli):
    selected = cli.get(SELECTOR)
    require(selected in (BASE, BACKEND), 'Delegation selector has drifted; refusing to overwrite it.')
    if selected == BACKEND:
        cli.set(SELECTOR, BASE)


def preflight(cli, selected):
    require(cli.get('plugins.isolation') == 'in_process', 'Supervisor isolation must be exactly in_process.')
    require(cli.show('advanced-delegation')['Status'] == 'enabled', 'advanced-delegation must already be enabled.')
    routes = cli.get('delegation.backends.profile_routes')
    profiles = routes.get('profiles') if isinstance(routes, dict) else None
    if not isinstance(profiles, list) or not all(isinstance(row, dict) for row in profiles):
        raise Refusal('The supervisor has no recognized profile_routes config.')
    names = [row.get('name') for row in profiles]
    require(all(isinstance(name, str) and name and name == name.strip() for name in names)
            and len(set(names)) == len(names) and WORKER in names
            and routes.get('default') in (None, '', *names), 'The local worker is not in verified profile routes.')
    check_delegation(cli, selected)


def check_delegation(cli, selected):
    # Require the actual advanced-delegation command to report the selector.
    # Its display is not a query of both delegation provider registrations.
    output = cli.run('delegation', 'config', '--show')
    require(any(line.startswith('Delegation mode: ') and line.endswith(f'(delegation.backend: {selected})')
                for line in output.splitlines()), 'advanced-delegation did not report the saved selector.')


@contextmanager
def exclusive(home):
    lock = home / f'.{PLUGIN}.lock'
    try:
        lock.mkdir()
    except FileExistsError:
        raise Refusal('Installer lock exists; stop and review ownership before retrying.') from None
    try:
        yield
    finally:
        lock.rmdir()


def apply(cli, dest, soul, journal, recorded, files):
    hashes = {name: digest(data) for name, data in files.items()}
    selected = cli.get(SELECTOR)
    receipt = None
    if recorded is not None:
        receipt = parse_receipt(recorded)
        require(receipt['files'] == hashes, 'The installer receipt does not match the source hashes.')
        if receipt['phase'] == 'active':
            require(selected == BACKEND, 'The active install selector has drifted.')
            preflight(cli, selected)
            package_matches(dest, hashes, tolerate_bytecode=True)
            undo_persona(read_file(soul), receipt['persona'])  # validate only
            check_plugin(cli, 'enabled')
            require(read_file(journal) == recorded, 'The installer receipt has drifted.')
            return ('Already installed; exact owned sources, persona marker, plugin status and selector verified.\n'
                    + RELEASE_GATE)
        require(receipt['phase'] == 'staging', 'The receipt shows an incomplete transaction; review ownership.')
    else:
        # Refuse even a byte-identical unmanaged destination or a same-named plugin elsewhere.
        require(not os.path.lexists(dest) and cli.show(PLUGIN, optional=True) is None,
                'An unmanaged plugin or destination already exists.')

    require(selected == BASE, 'The previous delegation selector must be exactly profile_routes.')
    preflight(cli, selected)
    if receipt is None:
        enabled, disabled = selection(cli)
        require(PLUGIN not in enabled and PLUGIN not in disabled, 'The plugin has a pre-existing selection entry.')
        check_no_update_record(cli)
    before = read_file(soul)
    after, ownership = prepare_persona(before)
    if receipt is not None:
        # Version 1 receipts record the recognized passage and EOL, not the
        # entire persona. Preserve all unrelated text in the current snapshot.
        require(ownership == receipt['persona'], 'The prior supervisor persona differs from the staging receipt.')
    else:
        receipt = {'version': 1, 'owned': True, 'prior_enabled': False, 'prior_selector': BASE,
                   'phase': 'staging', 'files': hashes, 'persona': ownership}
    staging = recorded if recorded is not None else encode_receipt(receipt)
    prepared = encode_receipt(dict(receipt, phase='prepared'))
    active = encode_receipt(dict(receipt, phase='active'))

    def check_staged():
        package_matches(dest, hashes, tolerate_bytecode=True)
        prior_selection = check_plugin(cli, 'not enabled')
        check_no_update_record(cli)
        require(cli.get(SELECTOR) == BASE, 'Delegation selector changed during setup.')
        package_matches(dest, hashes, tolerate_bytecode=True)
        require(read_file(soul) == before, 'The prior supervisor persona changed during setup.')
        require(read_file(journal) == staging, 'The installer receipt has drifted.')
        return tuple(set(entries) for entries in prior_selection)

    def check_enabled(prior_selection):
        enabled, disabled = check_plugin(cli, 'enabled')
        require((set(enabled) - {PLUGIN}, set(disabled)) == prior_selection,
                'Unrelated plugin selection changed during setup; review before resuming.')
        check_no_update_record(cli)

    published = recorded is not None
    if published:
        prior_selection = check_staged()  # A refused resume must not enter the mutation path.
    parent_info = stage_info = stage = None
    enable_attempted = switch_attempted = persona_attempted = False
    prepare_attempted = activate_attempted = False
    try:
        if not published:
            write_atomic(journal, staging, None)
            if check_path(dest.parent, 'directory', absent=True) is None:
                dest.parent.mkdir()
                parent_info = check_path(dest.parent, 'directory')
            stage = Path(tempfile.mkdtemp(prefix=f'.install-{PLUGIN}-', dir=dest.parent))
            stage_info = check_path(stage, 'directory')
            for name, data in files.items():
                write_atomic(stage / name, data, None)
            package_matches(stage, hashes)
            publish_package(stage, dest)
            published = True
            prior_selection = check_staged()
        enable_attempted = True
        cli.run('plugins', 'enable', PLUGIN)
        check_enabled(prior_selection)
        package_matches(dest, hashes, tolerate_bytecode=True)
        doctor = cli.run('plugins', 'doctor', str(dest), '--ci')
        require(DOCTOR_OK in {line.strip() for line in doctor.splitlines()},
                'Hermes plugins doctor did not confirm an isolated runtime load.')
        package_matches(dest, hashes, tolerate_bytecode=True)
        persona_attempted = True
        write_atomic(soul, after, before)
        require(cli.get(SELECTOR) == BASE, 'Delegation selector changed during setup.')
        # Record selector intent only after staging and the runtime load check.
        prepare_attempted = True
        write_atomic(journal, prepared, staging)
        require(cli.get(SELECTOR) == BASE, 'Delegation selector changed during setup.')
        switch_attempted = True
        cli.set(SELECTOR, BACKEND)
        check_enabled(prior_selection)
        check_delegation(cli, BACKEND)
        package_matches(dest, hashes, tolerate_bytecode=True)
        activate_attempted = True
        write_atomic(journal, active, prepared)
        require(read_file(journal) == active, 'The active receipt write did not verify.')
    except (Refusal, OSError, KeyboardInterrupt) as first:
        # Do not expose raw filesystem paths or command output in errors.
        reason = str(first) if isinstance(first, Refusal) else 'File operation or cancellation during apply.'
        try:
            if switch_attempted:
                restore_selector(cli)
            if persona_attempted:
                current = read_file(soul)
                restored = undo_persona(current, ownership, allow_restored=True)
                if current != restored:
                    write_atomic(soul, restored, current)
            if enable_attempted:
                check_no_update_record(cli)
                restore_selection(cli)
                check_plugin(cli, 'not enabled')
            if not published and stage is not None:
                # The rename can finish just before an interruption. Never
                # remove the published directory, even if it is still exact.
                at_private_path = os.path.lexists(stage)
                owned_dir = stage if at_private_path else dest
                require(stage_info is not None and same_directory(owned_dir, stage_info),
                        'The staged package directory has changed ownership.')
                if at_private_path:
                    remove_package(stage, hashes)
                else:
                    published = True
            saved = read_file(journal, absent=True)
            if published:
                if saved != staging:
                    require((prepare_attempted and saved == prepared) or (activate_attempted and saved == active),
                            'The installer receipt has drifted.')
                    write_atomic(journal, staging, saved)
            elif saved is not None:
                require(saved == staging, 'The installer receipt has drifted.')
                journal.unlink()
            if (not published and parent_info is not None and same_directory(dest.parent, parent_info)
                    and not any(dest.parent.iterdir())):
                dest.parent.rmdir()
        except (Refusal, OSError, KeyboardInterrupt) as cleanup:
            detail = (str(cleanup) if isinstance(cleanup, Refusal) else 'File operation or cancellation during cleanup.')
            raise Refusal(f'Apply failed: {reason} Cleanup could not safely finish: {detail} Stop; review the '
                          'selector, receipt, persona and package ownership before further changes.') from None
        if published:
            raise Refusal(f'{reason} Published package and staging receipt retained; review before resuming.') from None
        raise
    return ('Installed in code-supervisor only; isolated Doctor load, saved selector and plugin selection checked.\n'
            + RELEASE_GATE)


def rollback(cli, dest, soul, journal, recorded, finalize):
    if recorded is None:
        raise Refusal('No managed install receipt; refusing to roll back anything.')
    receipt = parse_receipt(recorded)
    phase = receipt['phase']
    if finalize:
        require(phase in ('draining', 'finalizing'), 'Run --rollback first, then drain pinned sessions.')
        require(cli.get(SELECTOR) == BASE, 'Selector is no longer profile_routes; stop before removing the plugin.')
    elif phase in ('prepared', 'review'):
        if phase == 'prepared':
            restore_selector(cli)
            write_atomic(journal, encode_receipt(dict(receipt, phase='review')), recorded)
        else:
            require(cli.get(SELECTOR) == BASE, 'Delegation selector has drifted; refusing to overwrite it.')
        raise Refusal('Selector verified as profile_routes. Incomplete apply: files and plugin selection retained; '
                      'review ownership and drain any pinned sessions before manual cleanup.')
    else:
        require(phase in ('active', 'draining'), 'The receipt shows an incomplete transaction; review ownership.')
        if phase == 'active':
            restore_selector(cli)
        else:
            require(cli.get(SELECTOR) == BASE, 'Delegation selector has drifted; refusing to overwrite it.')
    partial = phase == 'finalizing'
    try:
        package_matches(dest, receipt['files'], subset=partial, tolerate_bytecode=not finalize)
        current = read_file(soul)
        restored = undo_persona(current, receipt['persona'], allow_restored=partial)
        if not finalize or not partial:
            check_plugin(cli, 'enabled')
    except (Refusal, OSError):
        if not finalize:
            raise Refusal('Selector verified as profile_routes. Phase one stopped on ownership checks; '
                          'files and plugin selection retained. Review before retrying or finalizing.') from None
        raise
    if not finalize:
        if phase != 'draining':
            write_atomic(journal, encode_receipt(dict(receipt, phase='draining')), recorded)
        return 'Selector verified as profile_routes. Plugin retained; drain all sessions pinned to liveness.'

    if not partial:
        updated = encode_receipt(dict(receipt, phase='finalizing'))
        write_atomic(journal, updated, recorded)
        recorded = updated
    restore_selection(cli)
    if dest.exists() and (dest / 'plugin.yaml').exists():
        check_plugin(cli, 'not enabled')
    if current != restored:
        write_atomic(soul, restored, current)
    remove_package(dest, receipt['files'])
    require(read_file(journal) == recorded, 'The installer receipt has drifted.')
    journal.unlink()
    return 'Finalized after operator-confirmed drain; removed only the managed plugin and persona changes.'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--apply', action='store_true', help='preflight and install in code-supervisor only')
    action.add_argument('--rollback', action='store_true', help='restore the selector; keep the plugin until drained')
    parser.add_argument('--finalize-after-drain', action='store_true', help='with --rollback, confirm pinned sessions are drained')
    args = parser.parse_args(argv)
    if args.finalize_after_drain and not args.rollback:
        parser.error('--finalize-after-drain requires --rollback')
    try:
        files = {} if args.rollback else source_files()
        if not (args.apply or args.rollback):
            print('Preview only (Hermes not started): stage ' + ', '.join(files) +
                  '; preflight, merge SOUL.md, enable the plugin and switch only the code-supervisor selector on --apply.')
            return 0
        cli = Hermes()
        home = profile_home(cli)
        cli.run('config', 'check')
        dest = home / 'plugins' / PLUGIN
        soul, journal = home / 'SOUL.md', home / f'.{PLUGIN}.json'
        with exclusive(home):
            recorded = read_file(journal, absent=True)
            message = (apply(cli, dest, soul, journal, recorded, files) if args.apply else
                       rollback(cli, dest, soul, journal, recorded, args.finalize_after_drain))
        print(message)
        return 0
    except Refusal as exc:
        print(f'Setup stopped: {exc}', file=sys.stderr)
    except (OSError, ValueError, KeyboardInterrupt):
        print('Setup stopped on a file operation, invalid profile path or cancellation; inspect state before retrying.',
              file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
