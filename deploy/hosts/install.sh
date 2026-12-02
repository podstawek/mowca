#!/usr/bin/env bash
# install.sh — run on the Pi: give Mowca read-only access to a machine
# (deploy/hosts/README.md). Copies mowca_exec.py and setup-host.sh over your
# normal SSH login, runs setup-host.sh there with sudo (you type the password),
# then tests Mowca's own key.
#
#   deploy/hosts/install.sh HOST [setup-host.sh options]    # e.g. --read DIR --index DIR
#   deploy/hosts/install.sh pi [options]                    # this Pi itself
#   deploy/hosts/install.sh --test HOST [ACCOUNT]           # just the test
#
# HOST is an alias from ~/.ssh/config. Mowca's key: ~/.mowca/ssh/id_ed25519
# (made on first use; it never leaves the Pi — only its .pub goes to the host).
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
KEY="${MOWCA_DIR:-$HOME/.mowca}/ssh/id_ed25519"

test_host() {  # HOST ACCOUNT
    local target="$1"
    [ "$target" = pi ] && target=localhost
    echo "Testing Mowca's key: $2@$target mowca-info"
    ssh -i "$KEY" -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes \
        -o ControlMaster=no -l "$2" "$target" mowca-info
    echo
    echo "…and a refusal (expected):"
    ssh -i "$KEY" -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes \
        -o ControlMaster=no -l "$2" "$target" 'cat /etc/passwd' || true
}

if [ "${1:-}" = --test ]; then
    test_host "$2" "${3:-mowca}"
    exit 0
fi
[ $# -ge 1 ] || { sed -n '2,13p' "$0"; exit 2; }
HOST="$1"; shift

account=mowca sudo=sudo
for ((i = 1; i <= $#; i++)); do
    if [ "${!i}" = --existing-user ]; then
        j=$((i + 1)); account="${!j}"; sudo=""
    fi
done

if [ ! -f "$KEY" ]; then
    echo "Making Mowca's own SSH key: $KEY"
    mkdir -p "$(dirname "$KEY")" && chmod 700 "$(dirname "$KEY")"
    ssh-keygen -q -t ed25519 -N "" -C "mowca@$(hostname)" -f "$KEY"
fi
PUB=$(cat "$KEY.pub")

if [ "$HOST" = pi ]; then
    $sudo bash "$HERE/setup-host.sh" --key "$PUB" "$@"
else
    tmp=$(ssh "$HOST" 'mktemp -d /tmp/mowca-setup.XXXXXX')
    for f in mowca_exec.py setup-host.sh; do   # no scp: a NAS may have SFTP off
        ssh "$HOST" "cat > $tmp/$f" < "$HERE/$f"
    done
    args=$(printf ' %q' --key "$PUB" "$@")
    # rc, not status: the login shell may be zsh, where $status is read-only
    ssh -t "$HOST" "$sudo bash $tmp/setup-host.sh$args; rc=\$?; rm -rf $tmp; exit \$rc"
fi
case " $* " in *" --remove "*|*" --dry-run "*) exit 0 ;; esac
echo
test_host "$HOST" "$account"
