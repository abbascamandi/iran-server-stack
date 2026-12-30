#!/usr/bin/env bash
set -Eeuo pipefail
umask 022

readonly SCRIPT_NAME="install-prerequisites.sh"
readonly DOCKER_KEYRING="/etc/apt/keyrings/docker.asc"
readonly DOCKER_SOURCE="/etc/apt/sources.list.d/docker.sources"
readonly REPORT_DIR="/var/lib/iran-server-stack"
readonly REPORT_FILE="${REPORT_DIR}/bootstrap-report.txt"

log() { printf '[%s] %s\n' "$SCRIPT_NAME" "$*"; }
fail() { printf '[%s] ERROR: %s\n' "$SCRIPT_NAME" "$*" >&2; exit 1; }

usage() {
  cat <<'USAGE'
Usage:
  sudo bash bootstrap/install-prerequisites.sh --check
  sudo bash bootstrap/install-prerequisites.sh --install

--check    Read-only check of OS and required tools. Does not install or change anything.
--install  Install base tools and Docker Engine; use Docker's official APT repository first, then Ubuntu packages if its key endpoint is blocked.

The --install mode is intended for a fresh Ubuntu server without Docker already installed.
It deliberately refuses to remove conflicting packages or modify an existing Docker host.
USAGE
}

OS_ID=""
OS_VERSION=""
OS_CODENAME=""

load_os_release() {
  [[ -r /etc/os-release ]] || fail "/etc/os-release is not readable."
  # shellcheck disable=SC1091
  . /etc/os-release
  OS_ID="${ID:-unknown}"
  OS_VERSION="${VERSION_ID:-unknown}"
  OS_CODENAME="${UBUNTU_CODENAME:-${VERSION_CODENAME:-unknown}}"

  [[ "$OS_ID" == "ubuntu" ]] || fail "Only Ubuntu is supported (detected: ${OS_ID})."
  case "$OS_VERSION" in
    22.04|24.04) ;;
    *) fail "Supported Ubuntu versions are 22.04 and 24.04 (detected: ${OS_VERSION})." ;;
  esac
  [[ "$OS_CODENAME" != "unknown" ]] || fail "Could not determine Ubuntu codename."
}

check_command() {
  local name="$1"
  if command -v "$name" >/dev/null 2>&1; then
    printf 'OK      %s: %s\n' "$name" "$(command -v "$name")"
    return 0
  fi
  printf 'MISSING %s\n' "$name"
  return 1
}

run_check() {
  local missing=0
  load_os_release
  log "OS: Ubuntu ${OS_VERSION} (${OS_CODENAME}), architecture: $(dpkg --print-architecture)"
  for cmd in curl git python3 jq unzip ufw; do
    check_command "$cmd" || missing=1
  done
  if dpkg-query -W -f='${Status}\n' ca-certificates 2>/dev/null | grep -q 'install ok installed'; then
    printf 'OK      package: ca-certificates\n'
  else
    printf 'MISSING package: ca-certificates\n'
    missing=1
  fi
  if dpkg-query -W -f='${Status}\n' python3-venv 2>/dev/null | grep -q 'install ok installed'; then
    printf 'OK      package: python3-venv\n'
  else
    printf 'MISSING package: python3-venv\n'
    missing=1
  fi
  if command -v docker >/dev/null 2>&1; then
    docker --version
    if docker compose version >/dev/null 2>&1; then
      docker compose version
    else
      printf 'MISSING Docker Compose plugin\n'
      missing=1
    fi
    if docker info >/dev/null 2>&1; then
      printf 'OK      Docker daemon is reachable\n'
    else
      printf 'WARNING Docker daemon is not reachable for the current user\n'
    fi
  else
    printf 'MISSING docker\n'
    missing=1
  fi
  if (( missing )); then
    log "Check completed: one or more prerequisites are missing."
    return 2
  fi
  log "Check completed: all prerequisites are available."
}

is_package_installed() {
  local package="$1"
  dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null | grep -qx 'installed'
}

configure_docker_hub_mirror() {
  local config_file="/etc/docker/daemon.json"
  local config_tmp
  install -d -m 0755 /etc/docker

  if [[ -e "$config_file" ]]; then
    jq -e 'type == "object"' "$config_file" >/dev/null || fail "$config_file is not a valid JSON object; refusing to overwrite it."
  else
    printf '{}\n' > "$config_file"
    chmod 0644 "$config_file"
  fi

  config_tmp="$(mktemp "${config_file}.XXXXXX")"
  if ! jq '
    (.["registry-mirrors"] // []) as $existing
    | if ($existing | type) != "array" then
        error("registry-mirrors must be a JSON array")
      else
        .["registry-mirrors"] = (
          ["https://docker.1ms.run"]
          + [$existing[] | select(. != "https://docker.1ms.run" and . != "https://docker.1ms.run/")]
        )
      end
  ' "$config_file" > "$config_tmp"; then
    rm -f "$config_tmp"
    fail "Could not safely merge the default Docker Hub mirror into $config_file."
  fi

  chmod 0644 "$config_tmp"
  mv -f "$config_tmp" "$config_file"
  log "Configured https://docker.1ms.run as the first Docker Hub registry mirror."
}

install_prerequisites() {
  [[ "$(id -u)" -eq 0 ]] || fail "Run --install as root, for example: sudo bash ${SCRIPT_NAME} --install"
  load_os_release
  local use_docker_hub_mirror=0

  if command -v docker >/dev/null 2>&1 || is_package_installed docker-ce || is_package_installed docker.io; then
    fail "A Docker installation already exists. No changes were made; use --check instead. This installer does not upgrade or replace an existing Docker host."
  fi

  local conflicts=(docker.io docker-compose docker-compose-v2 docker-doc docker-buildx podman-docker containerd runc)
  local found_conflicts=()
  local package
  for package in "${conflicts[@]}"; do
    if is_package_installed "$package"; then
      found_conflicts+=("$package")
    fi
  done
  if ((${#found_conflicts[@]})); then
    fail "Conflicting packages are installed: ${found_conflicts[*]}. They were not removed. Resolve them manually after reviewing Docker's official instructions, then rerun this installer."
  fi

  log "Installing base packages on Ubuntu ${OS_VERSION} (${OS_CODENAME})."
  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  apt-get install -y ca-certificates curl git python3 python3-venv jq unzip ufw

  if [[ -e "$DOCKER_KEYRING" || -e "$DOCKER_SOURCE" ]]; then
    fail "Docker APT repository configuration already exists at $DOCKER_KEYRING or $DOCKER_SOURCE. Review it manually; refusing to overwrite or remove existing configuration."
  fi

  log "Adding Docker's official stable APT repository."
  install -m 0755 -d /etc/apt/keyrings
  local key_tmp
  key_tmp="$(mktemp "${DOCKER_KEYRING}.XXXXXX")"
  if curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o "$key_tmp"; then
    install -m 0644 "$key_tmp" "$DOCKER_KEYRING"
    rm -f "$key_tmp"

    cat > "$DOCKER_SOURCE" <<SOURCES
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: ${OS_CODENAME}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: ${DOCKER_KEYRING}
SOURCES

    if apt-get update; then
      log "Installing Docker Engine from Docker's official stable APT repository."
      apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    else
      log "Docker's official APT repository could not be refreshed."
      rm -f "$DOCKER_SOURCE" "$DOCKER_KEYRING"
      log "Falling back to Ubuntu-signed Docker packages from the configured Ubuntu APT mirrors."
      apt-get update
      apt-get install -y docker.io docker-compose-v2 docker-buildx
      use_docker_hub_mirror=1
    fi
  else
    rm -f "$key_tmp"
    log "Docker's official repository key could not be downloaded (network restriction or HTTP error)."
    log "Falling back to Ubuntu-signed Docker packages from the configured Ubuntu APT mirrors."
    apt-get update
    apt-get install -y docker.io docker-compose-v2 docker-buildx
    use_docker_hub_mirror=1
  fi

  if (( use_docker_hub_mirror )); then
    configure_docker_hub_mirror
  fi

  systemctl enable --now docker
  if (( use_docker_hub_mirror )); then
    systemctl restart docker
  fi
  docker info >/dev/null || fail "Docker was installed, but the daemon is not responding. Check: systemctl status docker"

  local compose_version compose_major compose_minor
  compose_version="$(docker compose version 2>/dev/null || true)"
  [[ "$compose_version" =~ ([0-9]+)\.([0-9]+) ]] || fail "Docker Compose plugin is missing or its version could not be read."
  compose_major="${BASH_REMATCH[1]}"
  compose_minor="${BASH_REMATCH[2]}"
  if (( compose_major < 2 || (compose_major == 2 && compose_minor < 24) )); then
    fail "Docker Compose >= 2.24 is required; detected: ${compose_version}"
  fi
  docker buildx version >/dev/null 2>&1 || fail "Docker Buildx is missing or unavailable."

  install -d -m 0755 "$REPORT_DIR"
  {
    printf 'Bootstrap date (UTC): %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
    printf 'Ubuntu: %s (%s)\n' "$OS_VERSION" "$OS_CODENAME"
    printf 'Architecture: %s\n' "$(dpkg --print-architecture)"
    printf 'Docker: %s\n' "$(docker --version)"
    printf 'Docker Compose: %s\n' "$(docker compose version)"
    printf 'Docker Buildx: %s\n' "$(docker buildx version)"
    printf 'Git: %s\n' "$(git --version)"
    printf 'Python: %s\n' "$(python3 --version)"
  } > "$REPORT_FILE"
  chmod 0644 "$REPORT_FILE"

  log "Installation completed successfully. Versions recorded in ${REPORT_FILE}."
  log "No firewall, SSH, user-group, application, or server-stack settings were changed."
  log "Review Docker's firewall behavior before deploying published ports; Docker networking can interact with UFW rules."
}

main() {
  local mode="${1:---check}"
  case "$mode" in
    --check)
      run_check
      ;;
    --install)
      install_prerequisites
      ;;
    -h|--help)
      usage
      ;;
    *)
      usage >&2
      fail "Unknown option: ${mode}"
      ;;
  esac
}

main "$@"
