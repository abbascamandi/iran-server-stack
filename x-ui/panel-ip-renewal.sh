#!/bin/sh
# Apply the Docker-safe 3x-ui reload command before every managed IP renewal.
# The cert state directory and renew-v1 are created by the 3x-ui SSL menu.
set -eu

state_dir="/root/cert/ip/.xui-ip-ssl"
config="$state_dir/current/config"
renew="$state_dir/renew-v1"

# No IP certificate has been configured yet.
if [ ! -f "$config" ]; then
    exit 0
fi
if [ ! -x "$renew" ]; then
    echo "ERROR: IP certificate state exists but renew-v1 is missing or not executable: $renew" >&2
    exit 1
fi

temporary="$(mktemp "$config.tmp.XXXXXX")"
cleanup() {
    rm -f "$temporary"
}
trap cleanup EXIT HUP INT TERM

if ! awk '
BEGIN { count = 0 }
/^managed_reload=/ {
    count++
    print "managed_reload=kill\\ -HUP\\ 1\\;\\ sleep\\ 1\\;\\ kill\\ -USR1\\ 1"
    next
}
{ print }
END {
    if (count > 1) exit 42
    if (count == 0) print "managed_reload=kill\\ -HUP\\ 1\\;\\ sleep\\ 1\\;\\ kill\\ -USR1\\ 1"
}
' "$config" > "$temporary"; then
    echo "ERROR: invalid or duplicate managed_reload setting in IP certificate config" >&2
    exit 1
fi

chmod 600 "$temporary"
mv -f "$temporary" "$config"
trap - EXIT HUP INT TERM

exec "$renew"
