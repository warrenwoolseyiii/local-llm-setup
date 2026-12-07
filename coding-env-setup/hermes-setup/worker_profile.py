"""Access only the named Hermes worker through the installed CLI, never edit YAML."""
import json
import shutil
import subprocess

WORKER = 'local-coding-worker'


def worker_config(*args):
    exe = shutil.which('hermes')
    if not exe:
        raise ValueError('Hermes CLI not found; configure the worker or specify both --model and --ollama-base')
    try:
        result = subprocess.run([exe, '-p', WORKER, 'config', *args], capture_output=True,
                                encoding='utf-8', errors='replace', timeout=30, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f'Hermes config {args[0]} failed for {WORKER} ({type(exc).__name__})') from exc
    return result.stdout.strip()


def read_worker_model():
    model = json.loads(worker_config('get', 'model', '--json'))
    if not isinstance(model, dict):
        raise ValueError('worker has no model configuration; run configure_worker.py first')
    return {key: model.get(key) for key in ('provider', 'default', 'base_url', 'api_mode')}
