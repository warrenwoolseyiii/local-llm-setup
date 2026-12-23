#!/bin/sh
# setup-git-hooks.sh: configure git filters and hooks for gateway IP protection
# Usage: sh scripts/setup-git-hooks.sh [IP]
# If IP not provided and .gateway-ip.local absent and stdin is TTY, prompt.

set -e

TOPLEVEL=$(git rev-parse --show-toplevel)
cd "$TOPLEVEL"

IP_FILE=".gateway-ip.local"

# Determine the IP
IP="${1:-}"
if [ -z "$IP" ]; then
    if [ -f "$IP_FILE" ] && [ -s "$IP_FILE" ]; then
        IP=$(cat "$IP_FILE" | tr -d '\r\n')
    elif [ -t 0 ]; then
        printf 'Enter gateway IP: '
        read IP
    fi
fi

if [ -z "$IP" ]; then
    echo "ERROR: No IP provided and no existing $IP_FILE." >&2
    exit 1
fi

# Write .gateway-ip.local
printf '%s\n' "$IP" > "$IP_FILE"

# Configure git filter
git config filter.gatewayip.clean "sh scripts/git-filters/gateway-ip-clean"
git config filter.gatewayip.smudge "sh scripts/git-filters/gateway-ip-smudge"
git config filter.gatewayip.required true

# Configure hooks path
git config core.hooksPath .githooks

echo "Gateway IP filter configured."
echo "  filter.gatewayip.clean: sh scripts/git-filters/gateway-ip-clean"
echo "  filter.gatewayip.smudge: sh scripts/git-filters/gateway-ip-smudge"
echo "  core.hooksPath: .githooks"
