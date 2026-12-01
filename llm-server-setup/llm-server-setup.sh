#!/usr/bin/env bash
# =============================================================================
# LLM Server Setup Script
# =============================================================================
# Automated setup for a local LLM inference server on Ubuntu Server 24.04 LTS.
#
# Usage:
#   sudo bash llm-server-setup.sh [--all | --phase <phase> ...] [--config <path>]
#
# Phases: system, nvidia, ollama, tailscale, security
#
# See llm-server-setup-README.md for full documentation.
# =============================================================================

set -euo pipefail

# --- Constants ---------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF_FILE="${SCRIPT_DIR}/llm-server.conf"
LOG_FILE="/var/log/llm-server-setup.log"
PROGRESS_FILE="/var/tmp/llm-server-setup-progress"
readonly -a SETUP_PHASES=(system nvidia ollama tailscale security)

# --- Colors ------------------------------------------------------------------
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color
BOLD='\033[1m'

# --- Logging -----------------------------------------------------------------
log() { echo -e "${GREEN}[✓]${NC} $*" | tee -a "$LOG_FILE"; }
warn() { echo -e "${YELLOW}[!]${NC} $*" | tee -a "$LOG_FILE"; }
err() { echo -e "${RED}[✗]${NC} $*" | tee -a "$LOG_FILE" >&2; }
info() { echo -e "${BLUE}[i]${NC} $*" | tee -a "$LOG_FILE"; }
header() {
    echo -e "\n${CYAN}${BOLD}═══════════════════════════════════════════════════════════${NC}" | tee -a "$LOG_FILE"
    echo -e "${CYAN}${BOLD}  $*${NC}" | tee -a "$LOG_FILE"
    echo -e "${CYAN}${BOLD}═══════════════════════════════════════════════════════════${NC}\n" | tee -a "$LOG_FILE"
}

# --- Prerequisites -----------------------------------------------------------
check_root() {
    if [[ $EUID -ne 0 ]]; then
        printf '%s\n' 'This operation must be run as root (use sudo).' >&2
        exit 1
    fi
}

check_ubuntu() {
    if ! grep -qi "ubuntu" /etc/os-release 2>/dev/null; then
        warn "This script is designed for Ubuntu. Proceeding anyway, but things may break."
    fi
}

# --- Config Loading ----------------------------------------------------------
load_config() {
    local config_path="$1"
    if [[ ! -f "$config_path" ]]; then
        err "Config file not found: $config_path"
        err "Edit the supplied llm-server.conf or pass --config <path>."
        exit 1
    fi
    info "Loading config from: $config_path"
    # shellcheck source=llm-server.conf
    source "$config_path"
}

# --- Progress Tracking -------------------------------------------------------
mark_phase_done() {
    echo "$1" >> "$PROGRESS_FILE"
    log "Phase '$1' completed and recorded."
}

is_phase_done() {
    [[ -f "$PROGRESS_FILE" ]] && grep -qx "$1" "$PROGRESS_FILE"
}

# --- Phase: System Setup -----------------------------------------------------
phase_system() {
    header "Phase 1: System Setup"

    if is_phase_done "system"; then
        warn "System setup already completed. Skipping. (Delete $PROGRESS_FILE to re-run)"
        return 0
    fi

    # Set hostname
    if [[ -n "${HOSTNAME:-}" && "$HOSTNAME" != "$(hostname)" ]]; then
        info "Setting hostname to: $HOSTNAME"
        hostnamectl set-hostname "$HOSTNAME"
        log "Hostname set to $HOSTNAME"
    fi

    # Update system
    info "Updating package lists and upgrading system..."
    apt-get update -y
    apt-get upgrade -y
    log "System updated."

    # Install essential packages
    info "Installing essential packages..."
    apt-get install -y \
        build-essential \
        git \
        curl \
        wget \
        htop \
        tmux \
        lm-sensors \
        net-tools \
        jq \
        unzip \
        pciutils \
        zstd \
        software-properties-common
    log "Essential packages installed."

    # Disable unnecessary services
    if [[ -n "${DISABLE_SERVICES:-}" ]]; then
        for svc in $DISABLE_SERVICES; do
            if systemctl is-enabled "$svc" &>/dev/null; then
                info "Disabling service: $svc"
                systemctl disable "$svc" --now 2>/dev/null || warn "Could not disable $svc"
            else
                info "Service $svc not found or already disabled."
            fi
        done
        log "Unnecessary services disabled."
    fi

    # Configure lid close behavior
    if [[ "${IGNORE_LID_CLOSE:-no}" == "yes" ]]; then
        info "Configuring lid close to do nothing..."
        local logind_conf="/etc/systemd/logind.conf"
        # Remove existing lid switch lines and add our config
        sed -i '/^HandleLidSwitch/d' "$logind_conf"
        sed -i '/^#HandleLidSwitch/d' "$logind_conf"
        cat >> "$logind_conf" <<EOF
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
HandleLidSwitchDocked=ignore
EOF
        systemctl restart systemd-logind
        log "Lid close configured to ignore."
    fi

    # Run sensors-detect non-interactively
    info "Detecting sensors..."
    yes "" | sensors-detect --auto &>/dev/null || true
    log "Sensor detection complete."

    mark_phase_done "system"
}

# --- Phase: NVIDIA Drivers ---------------------------------------------------
phase_nvidia() {
    header "Phase 2: NVIDIA GPU Drivers"

    if is_phase_done "nvidia"; then
        warn "NVIDIA setup already completed. Skipping."
        return 0
    fi

    # Check for NVIDIA GPU
    if ! command -v lspci &>/dev/null; then
        err "Cannot check for an NVIDIA GPU: install pciutils or run the system phase first."
        return 1
    fi
    if ! lspci | grep -i nvidia >/dev/null; then
        warn "No NVIDIA GPU detected. Skipping NVIDIA driver installation."
        mark_phase_done "nvidia"
        return 0
    fi

    # Check if driver is already installed and working
    if command -v nvidia-smi &>/dev/null && nvidia-smi &>/dev/null; then
        log "NVIDIA driver already installed and working."
        nvidia-smi | tee -a "$LOG_FILE"
        mark_phase_done "nvidia"
        return 0
    fi

    # Add NVIDIA PPA
    info "Adding NVIDIA drivers PPA..."
    add-apt-repository ppa:graphics-drivers/ppa -y
    apt-get update -y

    # Install driver
    if [[ "${NVIDIA_DRIVER:-auto}" == "auto" ]]; then
        info "Auto-detecting best NVIDIA driver..."
        apt-get install -y ubuntu-drivers-common
        ubuntu-drivers install
        log "NVIDIA driver auto-installed."
    else
        info "Installing NVIDIA driver version: $NVIDIA_DRIVER"
        apt-get install -y "nvidia-driver-${NVIDIA_DRIVER}"
        log "NVIDIA driver $NVIDIA_DRIVER installed."
    fi

    # Optional CUDA toolkit
    if [[ "${INSTALL_CUDA_TOOLKIT:-no}" == "yes" ]]; then
        info "Installing CUDA toolkit..."
        apt-get install -y nvidia-cuda-toolkit
        log "CUDA toolkit installed."
    fi

    mark_phase_done "nvidia"

    echo ""
    warn "╔══════════════════════════════════════════════════════════╗"
    warn "║  REBOOT REQUIRED for NVIDIA drivers to take effect.     ║"
    warn "║                                                         ║"
    warn "║  After reboot, re-run this script to resume setup:      ║"
    warn "║    sudo bash llm-server-setup.sh --all                  ║"
    warn "║                                                         ║"
    warn "║  The script will automatically skip completed phases.   ║"
    warn "╚══════════════════════════════════════════════════════════╝"
    echo ""

    read -rp "Reboot now? [Y/n]: " reboot_choice
    if [[ "${reboot_choice:-Y}" =~ ^[Yy]$ ]]; then
        log "Rebooting system..."
        reboot
    else
        warn "Remember to reboot before continuing setup!"
    fi
}

# --- Phase: Ollama -----------------------------------------------------------
phase_ollama() {
    header "Phase 3: Ollama LLM Runtime"

    if is_phase_done "ollama"; then
        warn "Ollama setup already completed. Skipping."
        return 0
    fi

    # Check NVIDIA driver is working
    if ! command -v nvidia-smi &>/dev/null || ! nvidia-smi &>/dev/null; then
        err "NVIDIA driver not detected. Please run the 'nvidia' phase first and reboot."
        exit 1
    fi

    # Install Ollama
    if command -v ollama &>/dev/null; then
        log "Ollama already installed."
    else
        info "Installing Ollama..."
        curl -fsSL https://ollama.com/install.sh | sh
        log "Ollama installed."
    fi

    # Configure Ollama to listen on all interfaces
    info "Configuring Ollama service..."
    local ollama_service="/etc/systemd/system/ollama.service.d"
    mkdir -p "$ollama_service"
    cat > "${ollama_service}/override.conf" <<EOF
[Service]
Environment="OLLAMA_HOST=${OLLAMA_HOST:-0.0.0.0}:${OLLAMA_PORT:-11434}"
EOF

    systemctl daemon-reload
    systemctl restart ollama
    systemctl enable ollama
    log "Ollama configured to listen on ${OLLAMA_HOST:-0.0.0.0}:${OLLAMA_PORT:-11434}"

    # Wait for Ollama to be ready
    info "Waiting for Ollama to start..."
    local retries=0
    while ! curl -s "http://localhost:${OLLAMA_PORT:-11434}/api/tags" &>/dev/null; do
        sleep 2
        retries=$((retries + 1))
        if [[ $retries -ge 15 ]]; then
            err "Ollama failed to start after 30 seconds."
            exit 1
        fi
    done
    log "Ollama is running."

    mark_phase_done "ollama"
}

# --- Phase: Tailscale --------------------------------------------------------
phase_tailscale() {
    header "Phase 4: Tailscale VPN"

    if is_phase_done "tailscale"; then
        warn "Tailscale setup already completed. Skipping."
        return 0
    fi

    if [[ "${INSTALL_TAILSCALE:-yes}" != "yes" ]]; then
        info "Tailscale not requested. Skipping."
        mark_phase_done "tailscale"
        return 0
    fi

    if command -v tailscale &>/dev/null; then
        log "Tailscale already installed."
    else
        info "Installing Tailscale..."
        curl -fsSL https://tailscale.com/install.sh | sh
        log "Tailscale installed."
    fi

    # Check if already connected
    if tailscale status &>/dev/null; then
        log "Tailscale is already connected."
        tailscale status | tee -a "$LOG_FILE"
    else
        info "Starting Tailscale authentication..."
        echo ""
        echo -e "${BOLD}A browser window or URL will appear to authenticate.${NC}"
        echo -e "${BOLD}If running headless, copy the URL and open it on another device.${NC}"
        echo ""
        tailscale up
        log "Tailscale connected."
        echo ""
        info "Your Tailscale IP:"
        tailscale ip -4 | tee -a "$LOG_FILE"
    fi

    mark_phase_done "tailscale"
}

# --- Phase: Security ---------------------------------------------------------
phase_security() {
    header "Phase 5: Security Hardening"

    if is_phase_done "security"; then
        warn "Security setup already completed. Skipping."
        return 0
    fi

    # UFW Firewall
    if [[ "${CONFIGURE_UFW:-yes}" == "yes" ]]; then
        info "Configuring UFW firewall..."
        apt-get install -y ufw

        ufw default deny incoming
        ufw default allow outgoing

        # Always allow SSH
        ufw allow ssh

        # Ollama has no API authentication. Never add a public fallback rule.
        local ollama_port="${OLLAMA_PORT:-11434}"
        if command -v tailscale &>/dev/null; then
            ufw allow in on tailscale0 to any port "$ollama_port" proto tcp
            info "UFW: Added a tailscale0 rule for Ollama TCP $ollama_port."
        else
            info "UFW: No Tailscale installation detected; no incoming Ollama rule added."
        fi

        ufw --force enable
        log "UFW firewall configured and enabled."
    fi

    # Fail2ban
    if [[ "${INSTALL_FAIL2BAN:-yes}" == "yes" ]]; then
        info "Installing fail2ban..."
        apt-get install -y fail2ban

        # Create local config
        cat > /etc/fail2ban/jail.local <<EOF
[DEFAULT]
bantime  = 1h
findtime = 10m
maxretry = 5

[sshd]
enabled = true
port    = ssh
logpath = %(sshd_log)s
backend = %(sshd_backend)s
EOF

        systemctl enable fail2ban
        systemctl restart fail2ban
        log "Fail2ban installed and configured."
    fi

    # SSH key-only authentication
    if [[ "${SSH_KEY_ONLY:-no}" == "yes" ]]; then
        warn "Disabling SSH password authentication (key-only mode)..."
        warn "Make sure you have SSH keys configured, or you may lock yourself out!"
        echo ""
        read -rp "Have you already set up SSH key authentication? [y/N]: " ssh_ready
        if [[ "${ssh_ready:-N}" =~ ^[Yy]$ ]]; then
            sed -i 's/^#*PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
            sed -i 's/^#*ChallengeResponseAuthentication.*/ChallengeResponseAuthentication no/' /etc/ssh/sshd_config
            systemctl restart sshd
            log "SSH password authentication disabled."
        else
            warn "Skipping SSH hardening. Set up keys first, then re-run with --phase security."
        fi
    fi

    mark_phase_done "security"
}

# --- Summary -----------------------------------------------------------------
print_summary() {
    header "Setup Complete! 🎉"

    echo -e "${BOLD}Machine:${NC}  $(hostname)"
    echo ""

    # NVIDIA info
    if command -v nvidia-smi &>/dev/null && nvidia-smi &>/dev/null; then
        echo -e "${BOLD}GPU:${NC}"
        nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader | while read -r line; do
            echo "  $line"
        done
        echo ""
    fi

    # Ollama status
    if command -v ollama &>/dev/null; then
        echo -e "${BOLD}Ollama:${NC}"
        echo "  API: http://localhost:${OLLAMA_PORT:-11434}"
        echo ""
    fi

    # Tailscale
    if command -v tailscale &>/dev/null && tailscale status &>/dev/null; then
        echo -e "${BOLD}Tailscale:${NC}"
        echo "  IP:   $(tailscale ip -4 2>/dev/null || echo 'N/A')"
        echo "  Name: $(tailscale status --self --json 2>/dev/null | jq -r '.Self.DNSName' 2>/dev/null | sed 's/\.$//' || echo 'N/A')"
        echo ""
    fi

    # Firewall
    if LC_ALL=C ufw status 2>/dev/null | grep -Fxq 'Status: active'; then
        echo -e "${BOLD}Firewall:${NC} Active"
        echo ""
    fi

    echo -e "${BOLD}Useful commands:${NC}"
    echo "  nvidia-smi                  # GPU status"
    echo "  ollama list                 # List installed models"
    echo "  ollama pull <model>         # Download a new model"
    echo "  ollama run <model>          # Chat with a model in terminal"
    echo "  tailscale status            # VPN status"
    echo "  sudo ufw status             # Firewall rules"
    echo "  sensors                     # CPU/GPU temperatures"
    echo ""
    echo -e "${BOLD}Next steps:${NC}"
    echo "  Check installed models with: ollama list"
    echo "  See ollama-usage/ for model selection guidance."
    echo ""
    echo -e "${BOLD}Log file:${NC} $LOG_FILE"
}

# --- Main --------------------------------------------------------------------
usage() {
    echo "Usage: sudo bash $0 [OPTIONS]"
    echo ""
    echo "Options:"
    echo "  --all              Run all phases in order"
    echo "  --phase <name>     Run a specific phase (can be repeated)"
    echo "  --config <path>    Path to trusted config (default: llm-server.conf beside the script)"
    echo "  --status           Show current setup progress"
    echo "  --reset            Clear only progress tracking (use this option alone)"
    echo "  --help             Show this help message"
    echo ""
    echo "Phases:"
    echo "  system     System setup (packages, hostname, lid close, services)"
    echo "  nvidia     NVIDIA GPU driver installation"
    echo "  ollama     Ollama LLM runtime installation and configuration"
    echo "  tailscale  Tailscale VPN setup"
    echo "  security   UFW firewall, fail2ban, SSH hardening"
    echo ""
    echo "Examples:"
    echo "  sudo bash $0 --all                        # Full setup"
    echo "  sudo bash $0 --phase system --phase nvidia # Only system + NVIDIA"
    echo "  sudo bash $0 --phase ollama               # Only Ollama setup"
    echo "  bash $0 --status                          # Check progress"
}

show_status() {
    printf 'Setup Progress\n'
    local phase
    for phase in "${SETUP_PHASES[@]}"; do
        if is_phase_done "$phase"; then
            echo -e "  ${GREEN}[✓]${NC} $phase"
        else
            echo -e "  ${RED}[ ]${NC} $phase"
        fi
    done
    echo ""
}

valid_phase() {
    local phase
    for phase in "${SETUP_PHASES[@]}"; do
        [[ $phase != "$1" ]] || return 0
    done
    return 1
}

main() {
    local phases=()
    local run_all=false
    local argc=$#
    local phase

    # Parse arguments
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --all)
                run_all=true
                shift
                ;;
            --phase)
                if [[ -z "${2:-}" ]]; then
                    printf '%s\n' '--phase requires a phase name.' >&2
                    exit 1
                fi
                if ! valid_phase "$2"; then
                    printf 'Unknown phase: %s\n' "$2" >&2
                    return 1
                fi
                phases+=("$2")
                shift 2
                ;;
            --config)
                if [[ -z "${2:-}" ]]; then
                    printf '%s\n' '--config requires a file path.' >&2
                    exit 1
                fi
                CONF_FILE="$2"
                shift 2
                ;;
            --status)
                show_status
                exit 0
                ;;
            --reset)
                if [[ $argc -ne 1 ]]; then
                    printf '%s\n' 'Use --reset alone to clear progress tracking.' >&2
                    return 1
                fi
                check_root
                rm -f "$PROGRESS_FILE"
                log "Progress tracking reset."
                exit 0
                ;;
            --help|-h)
                usage
                exit 0
                ;;
            *)
                printf 'Unknown option: %s\n' "$1" >&2
                usage >&2
                exit 1
                ;;
        esac
    done

    # Validate the selection before logging, sourcing config or changing the host.
    if $run_all; then
        if [[ ${#phases[@]} -gt 0 ]]; then
            printf '%s\n' 'Choose either --all or one or more --phase options.' >&2
            return 1
        fi
        phases=("${SETUP_PHASES[@]}")
    elif [[ ${#phases[@]} -eq 0 ]]; then
        printf '%s\n' 'No phases specified. Use --all or --phase <name>.' >&2
        usage >&2
        return 1
    fi

    # Must be root
    check_root
    check_ubuntu

    # Create log file
    touch "$LOG_FILE"

    header "LLM Server Setup"
    info "Timestamp: $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
    info "Script directory: $SCRIPT_DIR"

    # Load config
    load_config "$CONF_FILE"

    info "Phases to run: ${phases[*]}"
    echo ""

    # Run phases
    for phase in "${phases[@]}"; do
        "phase_$phase"
    done

    # Print summary
    print_summary
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    main "$@"
fi
