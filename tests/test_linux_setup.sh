#!/usr/bin/env bash
# Offline checks only; never run installer phases against the host.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
script=llm-server-setup/llm-server-setup.sh
expected='system nvidia ollama tailscale security'

# Public entry point: help must not need sudo or a config file.
help=$(bash "$script" --config /nonexistent/setup-test.conf --help)
phases=$(awk '/^Phases:/{p=1; next} /^$/{p=0} p{print $1}' <<< "$help" | paste -sd ' ' -)
[[ $phases == "$expected" ]] || { printf 'Unexpected help phases: %s\n' "$phases" >&2; exit 1; }
printf 'PASS: public help lists exactly %s\n' "$phases"

source "$script"
source "$CONF_FILE"
PROGRESS_FILE=/dev/null
[[ $OLLAMA_PORT == 11434 && $INSTALL_TAILSCALE == yes && $CONFIGURE_UFW == yes ]]
status=$(show_status | awk '/^  /{print $NF}' | paste -sd ' ' -)
[[ $status == "$expected" ]] || { printf 'Unexpected status phases: %s\n' "$status" >&2; exit 1; }
functions=$(compgen -A function phase_ | sort | paste -sd ' ' -)
[[ $functions == 'phase_nvidia phase_ollama phase_security phase_system phase_tailscale' ]] || { printf 'Unexpected installers: %s\n' "$functions" >&2; exit 1; }
printf 'PASS: status and available installers match help\n'

# Exercise the dispatcher, never its installers. An empty PATH blocks external
# commands, and both setup paths point to /dev/null, not the host's log/state.
(
    PATH=/dev/null LOG_FILE=/dev/null PROGRESS_FILE=/dev/null
    check_root() { :; }; check_ubuntu() { :; }; touch() { :; }; date() { :; }
    header() { :; }; info() { :; }; print_summary() { :; }
    err() { printf '%s\n' "$*" >&2; }
    phase_system() { echo system; }; phase_nvidia() { echo nvidia; }
    phase_ollama() { echo ollama; }; phase_tailscale() { echo tailscale; }; phase_security() { echo security; }
    result=$(main --all)
    [[ $result == $'\nsystem\nnvidia\nollama\ntailscale\nsecurity' ]]
    result=$(main --phase ollama --phase security)
    [[ $result == $'\nollama\nsecurity' ]]
    if result=$(main --phase system --phase nonexistent 2>&1); then exit 1; fi
    [[ $result == *'Unknown phase: nonexistent'* && $result != *$'\nsystem\n'* ]] || { printf 'Invalid input started a phase: %s\n' "$result" >&2; exit 1; }
    if main --phase system --all >/dev/null 2>&1; then echo 'Mixed phase selectors accepted' >&2; exit 1; fi
    rm() { echo 'unexpected reset'; }; log() { :; }
    if result=$(main --reset --phase ollama 2>&1); then echo 'Mixed reset accepted' >&2; exit 1; fi
    [[ $result != *'unexpected reset'* ]]
)
printf 'PASS: all, selected, and invalid dispatch\n'

# Test only UFW argument construction. Programs below are Bash functions;
# PATH is empty and the other security features are disabled.
(
    PATH=/dev/null LOG_FILE=/dev/null PROGRESS_FILE=/dev/null
    CONFIGURE_UFW=yes INSTALL_FAIL2BAN=no SSH_KEY_ONLY=no OLLAMA_PORT=12345
    header() { :; }; info() { :; }; log() { :; }; warn() { :; }
    mark_phase_done() { :; }; apt-get() { :; }; ufw() { printf '%s\n' "$*"; }
    common=$'default deny incoming\ndefault allow outgoing\nallow ssh'
    tailscale() { :; }
    rules=$(phase_security)
    [[ $rules == "$common"$'\nallow in on tailscale0 to any port 12345 proto tcp\n--force enable' ]] || { printf 'Unexpected tailnet rules: %s\n' "$rules" >&2; exit 1; }
    unset -f tailscale
    rules=$(phase_security)
    [[ $rules == "$common"$'\n--force enable' ]] || { printf 'Unexpected non-tailnet rules: %s\n' "$rules" >&2; exit 1; }
)
printf 'PASS: firewall scopes the configured API port to the tailnet; no public fallback\n'
