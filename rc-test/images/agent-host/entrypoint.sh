#!/bin/sh
# Every container gets its own host identity (machine-id) and host keys, like a separate machine.
set -e
: "${ROOT_PASSWORD:?set ROOT_PASSWORD}"
echo "root:${ROOT_PASSWORD}" | chpasswd
if [ -n "${MACHINE_ID:-}" ]; then
    echo "$MACHINE_ID" > /etc/machine-id
elif [ ! -s /etc/machine-id ]; then
    cat /proc/sys/kernel/random/uuid | tr -d '-' > /etc/machine-id
fi
ssh-keygen -A >/dev/null
echo "agent-host: machine-id $(cut -c1-8 /etc/machine-id)..., sshd starting"
exec /usr/sbin/sshd -D -e
