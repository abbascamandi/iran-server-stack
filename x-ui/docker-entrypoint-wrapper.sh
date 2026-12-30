#!/bin/sh
# Preserve the upstream 3x-ui entrypoint while adapting IP SSL to Docker Alpine.
set -eu
upstream_entrypoint="/app/DockerEntrypoint.sh"
menu_script="/usr/bin/x-ui"

if [ ! -f "$upstream_entrypoint" ]; then
    echo "ERROR: expected upstream 3x-ui entrypoint not found: $upstream_entrypoint" >&2
    exit 1
fi

# OpenRC is absent in Docker Alpine. Skip only the upstream host-service branch.
if [ ! -f "$menu_script" ]; then
    echo "ERROR: expected 3x-ui menu script not found: $menu_script" >&2
    exit 1
fi

if grep -Fq 'ip_ssl_enable_openrc_cron() {' "$menu_script"; then
    if ! grep -Fq '# iran-server-stack Docker OpenRC bypass' "$menu_script"; then
        sed -i '/^ip_ssl_enable_openrc_cron() {/a\\
    # iran-server-stack Docker OpenRC bypass\\
    [[ "${IRAN_SERVER_STACK_DOCKER:-}" == "1" ]] && return 0' "$menu_script"
    fi
elif ! grep -Fq '# iran-server-stack Docker OpenRC bypass' "$menu_script"; then
    echo "ERROR: cannot identify the pinned 3x-ui Alpine cron hook; refusing unsafe IP-certificate setup" >&2
    exit 1
fi

expected='local reloadCmd="systemctl restart x-ui 2>/dev/null || rc-service x-ui restart 2>/dev/null"'
replacement='local reloadCmd="kill -HUP 1; sleep 1; kill -USR1 1" # iran-server-stack Docker reload'
if grep -Fq "$expected" "$menu_script"; then
    sed -i "s@local reloadCmd=\\"systemctl restart x-ui 2>/dev/null || rc-service x-ui restart 2>/dev/null\\"@$replacement@" "$menu_script"
elif ! grep -Fq "iran-server-stack Docker reload" "$menu_script"; then
    echo "ERROR: expected 3x-ui IP-certificate reload hook was not found; refusing unsafe setup" >&2
    exit 1
fi

# The stock entrypoint installs the acme.sh cron job and starts crond when ACME
# is already present. Before first issuance, start cron here; avoid a duplicate.
if [ ! -f /root/.acme.sh/acme.sh ]; then
    crond
fi

# Preserve upstream fail2ban and ACME setup behavior.
exec /bin/sh "$upstream_entrypoint" "$@"
