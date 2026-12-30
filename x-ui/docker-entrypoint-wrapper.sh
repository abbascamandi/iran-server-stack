#!/bin/sh
# Keep the upstream 3x-ui entrypoint, but make its Alpine/Docker cron handling
# persistent and independent of OpenRC. This wrapper is mounted read-only.
set -eu

upstream_entrypoint="/app/DockerEntrypoint.sh"
menu_script="/usr/bin/x-ui"

if [ ! -x "$upstream_entrypoint" ]; then
    echo "ERROR: expected 3x-ui Docker entrypoint was not found: $upstream_entrypoint" >&2
    exit 1
fi

# The pinned 3x-ui menu tries to manage cron through OpenRC on Alpine even
# inside Docker, where OpenRC is absent. Skip only that host-service branch.
if [ -f "$menu_script" ] && grep -q '^ip_ssl_enable_openrc_cron() {' "$menu_script"; then
    if ! grep -Fq '[[ "\${running_in_docker}" == "true" ]] && return 0' "$menu_script"; then
        sed -i '/^ip_ssl_enable_openrc_cron() {/a\
    [[ "\${running_in_docker}" == "true" ]] && return 0' "$menu_script"
    fi
fi

# Start BusyBox cron even before acme.sh is first installed. The root crontab
# is bind-mounted from the host, so later ACME additions and the IP-renewal job
# survive container recreation. Prevent the upstream entrypoint from starting
# a second daemon when acme.sh is already present.
if grep -Eq '^[[:space:]]*crond[[:space:]]*$' "$upstream_entrypoint"; then
    sed -i -E 's/^[[:space:]]*crond[[:space:]]*$/    if ! ps | grep -q "[c]rond"; then crond; fi/' "$upstream_entrypoint"
fi

if ! ps | grep -q '[c]rond'; then
    crond
fi

exec "$upstream_entrypoint" "$@"
