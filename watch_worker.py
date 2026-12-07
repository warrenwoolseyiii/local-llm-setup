"""Launch the Hermes local-worker monitor from any working directory."""
import runpy
import sys
from pathlib import Path

if __name__ == '__main__':
    modules = Path(__file__).resolve().parent / 'coding-env-setup' / 'hermes-setup'
    sys.path.insert(0, str(modules))
    runpy.run_module('worker_monitor', run_name='__main__')
