"""Check the installed Hermes Agent against the supported baseline.

The CLI may perform its own passive update check and update its cache.
A matching reported revision prefix is not an independent source audit.
"""

import re
import shutil
import subprocess
import sys

# Reference revision for Hermes v1.0.4. A mismatching revision on v1.0.4
# is reported as "version-only" rather than rejected.
REFERENCE_REVISION = "3158e0779add50282a6fa69e16e4eb2a26a9a623"
VERSION_LINE = (
    r"Hermes Agent v1\.0\.[0-9]+"
    r"(?: \([0-9]{4}\.[0-9]{1,2}\.[0-9]{1,2}\))?"
    r"(?: · stable)?"
    r"(?: · local ([0-9a-f]{12,40}))?"
)


def assess_version(report):
    """Return (status, revision) based on the first line of the report."""
    if not isinstance(report, str):
        return "rejected", None
    first_line, newline, _ = report.partition("\n")
    if newline and first_line.endswith("\r"):
        first_line = first_line[:-1]
    match = re.fullmatch(VERSION_LINE, first_line)
    if match is None:
        return "rejected", None
    revision = match.group(1)
    if revision is None:
        return "version-only", None
    if not REFERENCE_REVISION.startswith(revision):
        # A mismatching revision is unverified, not rejected.
        return "version-only", revision
    return "matched", revision


def main():
    """Run the installed CLI's version probe and return a process status."""
    try:
        exe = shutil.which("hermes")
        if exe is None:
            print("Hermes executable not found.", file=sys.stderr)
            return 1
        result = subprocess.run(
            [exe, "--version"], capture_output=True, encoding="utf-8",
            errors="replace", timeout=30, shell=False,
        )
    except subprocess.TimeoutExpired:
        print("Hermes version check timed out.", file=sys.stderr)
        return 1
    except OSError:
        print("Could not run the Hermes version check.", file=sys.stderr)
        return 1
    if result.returncode != 0:
        print("Hermes version command failed.", file=sys.stderr)
        return 1
    status, _ = assess_version(result.stdout)
    if status == "matched":
        print("Hermes Agent v1.0.x; reported source revision prefix matches the reference.")
        return 0
    if status == "version-only":
        print("Hermes Agent v1.0.x detected; source revision is unverified.")
        return 0
    print("Hermes version report rejected.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
