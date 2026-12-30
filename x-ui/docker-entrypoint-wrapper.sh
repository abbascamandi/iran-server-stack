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
upstream_entrypoint="$(readlink -f "$upstream_entrypoint")"
if [ -f "$menu_script" ]; then
    menu_script="$(readlink -f "$menu_script")"
fi

# The pinned 3x-ui menu tries to manage cron through OpenRC on Alpine even
# inside Docker, where OpenRC is absent. Skip only that host-service branch.
# Route the upstream IP-renewal schedule through our Docker-safe wrapper so
# the original renew-v1 is never invoked without the validated reload setting.
if [ -f "$menu_script" ]; then
    # IP-certificate management was introduced after the older baseline image
    # used by the upgrade/rollback test. Patch only versions that ship it.
    if grep -Fq 'ip_ssl_schedule' "$menu_script" && grep -Fq 'renew-v1' "$menu_script"; then
        # Fix the initial issuance/reload command, not only scheduled renewals.
        if grep -Fq 'local reloadCmd="systemctl restart x-ui 2>/dev/null || rc-service x-ui restart 2>/dev/null"' "$menu_script"; then
            sed -i 's@local reloadCmd="systemctl restart x-ui 2>/dev/null || rc-service x-ui restart 2>/dev/null"@local reloadCmd="kill -HUP 1; sleep 1; kill -USR1 1" # iran-server-stack Docker reload command@' "$menu_script"
        elif ! grep -Fq '# iran-server-stack Docker reload command' "$menu_script"; then
            echo "ERROR: 3x-ui IP certificate reload command was not found; refusing unsafe Docker certificate setup" >&2
            exit 1
        fi

        if ! grep -Fq '# iran-server-stack Docker renewal wrapper' "$menu_script"; then
            sed -i '/^[[:space:]]*command=.*renew-v1.*$/c\
    command="/bin/sh /usr/local/sbin/panel-ip-renewal.sh" # iran-server-stack Docker renewal wrapper' "$menu_script"
        fi
    fi

    if grep -q '^ip_ssl_enable_openrc_cron() {' "$menu_script"; then
        if ! grep -Fq '# iran-server-stack Docker OpenRC bypass' "$menu_script"; then
            sed -i '/^ip_ssl_enable_openrc_cron() {/a\
    # iran-server-stack Docker OpenRC bypass\
    return 0' "$menu_script"
        fi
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
