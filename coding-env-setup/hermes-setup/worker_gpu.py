"""Optional device-wide NVIDIA utilization. Never probe a remote target's client GPU."""
import csv
import io
import shutil
import subprocess


def parse_gpus(text):
    result = []
    for row in csv.reader(io.StringIO(text), skipinitialspace=True):
        if len(row) != 3:
            continue
        try:
            idx, name, util = int(row[0]), row[1].strip(), int(row[2])
        except ValueError:
            continue
        if idx >= 0 and name and name.isprintable() and 0 <= util <= 100:
            result.append((idx, name, util))
    return result


def sample_gpus(local):
    exe = shutil.which('nvidia-smi') if local else None
    if not exe:
        return []
    try:
        p = subprocess.run([exe, '--query-gpu=index,name,utilization.gpu', '--format=csv,noheader,nounits'],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=2, check=True,
                           encoding='utf-8', errors='replace', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return parse_gpus(p.stdout)
    except (OSError, csv.Error, subprocess.SubprocessError):
        return []
