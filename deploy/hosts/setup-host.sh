#!/usr/bin/env bash
# setup-host.sh — give Mowca a read-only way into this machine (deploy/hosts/README.md).
#
# Normally run from the Pi by deploy/hosts/install.sh, which copies this and
# mowca_exec.py over and runs it here with sudo:
#
#   sudo bash setup-host.sh --key "ssh-ed25519 AAAA… mowca@pi" [--read DIR]… [--index DIR]…
#   bash setup-host.sh --existing-user nasadmin --key "…" [--read DIR]…   # Synology: no sudo
#   … --dry-run      print what would be done, change nothing
#   … --remove       undo everything this script did
#
# What it does (root mode, Linux or macOS):
#   - an account `mowca`: no password, no groups beyond its own, home /var/lib/mowca
#     (macOS: /var/mowca, hidden, in com.apple.access_ssh), owning nothing but
#     its index folder and log;
#   - /usr/local/bin/mowca-exec + /etc/mowca-exec.json (the policy; --read folders);
#   - authorized_keys (root-owned, so the account cannot change it):
#       restrict,command="python3 /usr/local/bin/mowca-exec --config …" <the Pi's key>
#     -> that key can run nothing but mowca-exec: no shell, no forwarding, no tty;
#   - passage to each --read folder: where a parent folder is private (like
#     /home/pi, 700) the account gets search (x) on it, and every *other*
#     entry in it an explicit "no access" ACL — so ~/code stays out of reach
#     even though it is 775. Folders created there later: run this again;
#   - sshd: only if it already has AllowUsers (adding one where none exists
#     would lock everyone else out), `AllowUsers mowca` in
#     /etc/ssh/sshd_config.d/30-mowca.conf — validated with `sshd -t` and
#     `sshd -T` (you and mowca both allowed) before the reload, else rolled back;
#   - --index: a nightly systemd timer (05:35, idle I/O) writing folder sizes.
#
# --existing-user (a Synology NAS, where only administrators may log in over
# SSH): the same mowca-exec under ~/.mowca-exec of that user, and the key line in its
# authorized_keys. The policy holds; the Unix-permission wall does not (it runs
# as that user) — say so to whoever reads its answers.
set -euo pipefail

ACCOUNT=mowca EXISTING="" KEY="" DRY=0 REMOVE=0
READ=() INDEX=()
while [ $# -gt 0 ]; do
    case "$1" in
        --key) KEY="$2"; shift 2 ;;
        --read) READ+=("${2%/}"); shift 2 ;;
        --index) INDEX+=("${2%/}"); shift 2 ;;
        --existing-user) EXISTING="$2"; ACCOUNT="$2"; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        --remove) REMOVE=1; shift ;;
        -h|--help) sed -n '2,33p' "$0"; exit 0 ;;
        *) echo "setup-host: unknown option $1" >&2; exit 2 ;;
    esac
done

say() { printf '\033[1m%s\033[0m\n' "$*"; }
run() { echo "  + $*"; [ "$DRY" = 1 ] || "$@"; }
die() { echo "setup-host: $*" >&2; exit 1; }

HERE=$(cd "$(dirname "$0")" && pwd)
OS=$(uname -s)
PY=$(command -v python3 || true)
[ -n "$PY" ] || die "python3 is not installed here"
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 8))' || die "python3 is older than 3.8"
MARK="mowca-exec"   # every authorized_keys line we write names it

if [ -n "$EXISTING" ]; then
    [ "$(id -un)" = "$EXISTING" ] || die "--existing-user $EXISTING: run it as $EXISTING"
    BASE="$HOME/.mowca-exec" EXEC="$HOME/.mowca-exec/mowca-exec" CONF="$HOME/.mowca-exec/policy.json"
    KEYS="$HOME/.ssh/authorized_keys"
else
    [ "$(id -u)" = 0 ] || die "run with sudo (or --existing-user USER on a NAS)"
    EXEC=/usr/local/bin/mowca-exec CONF=/etc/mowca-exec.json
    if [ "$OS" = Darwin ]; then BASE=/var/mowca; else BASE=/var/lib/mowca; fi
    KEYS="$BASE/.ssh/authorized_keys"
fi
INDEX_DIR="$BASE/index" LOG="$BASE/mowca-exec.log" ACL_LIST="$BASE/acl.list"
DROPIN=/etc/ssh/sshd_config.d/30-mowca.conf
ME="${SUDO_USER:-$(id -un)}"

reload_sshd() {
    if [ "$OS" = Linux ]; then
        run systemctl reload ssh 2>/dev/null || run systemctl reload sshd
    fi
}

# ------------------------------------------------------------------ remove ----
if [ "$REMOVE" = 1 ]; then
    say "Removing Mowca's access ($ACCOUNT)"
    if [ -f "$KEYS" ]; then
        run sed -i.bak "/$MARK/d" "$KEYS"
    fi
    if [ -z "$EXISTING" ]; then
        if [ -f "$ACL_LIST" ]; then
            while read -r path; do
                if [ "$OS" = Darwin ]; then
                    run chmod -a "$ACCOUNT allow search" "$path" 2>/dev/null || true
                    run chmod -a "$ACCOUNT deny read,search,list" "$path" 2>/dev/null || true
                else
                    run setfacl -x "u:$ACCOUNT" "$path" 2>/dev/null || true
                fi
            done < "$ACL_LIST"
        fi
        if [ -f "$DROPIN" ]; then run rm -f "$DROPIN"; reload_sshd; fi
        if [ "$OS" = Linux ]; then
            run systemctl disable --now mowca-index.timer 2>/dev/null || true
            run rm -f /etc/systemd/system/mowca-index.service /etc/systemd/system/mowca-index.timer
            run systemctl daemon-reload
            if id "$ACCOUNT" >/dev/null 2>&1; then run userdel "$ACCOUNT"; fi
        elif id "$ACCOUNT" >/dev/null 2>&1; then
            run dseditgroup -o edit -d "$ACCOUNT" -t user com.apple.access_ssh 2>/dev/null || true
            run dscl . -delete "/Users/$ACCOUNT"
        fi
    fi
    run rm -rf "$BASE" "$EXEC" "$CONF"
    say "Done."
    exit 0
fi

# ------------------------------------------------------------------ checks ----
[[ "$KEY" =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-[a-z0-9]+)\ [A-Za-z0-9+/=]+(\ .*)?$ ]] \
    || die "--key must be one public key line (ssh-ed25519 AAAA… comment)"
for dir in ${READ[@]+"${READ[@]}"} ${INDEX[@]+"${INDEX[@]}"}; do
    [[ "$dir" = /* ]] || die "$dir: folders must be absolute"
    [ -d "$dir" ] || die "$dir: no such folder"
done
for dir in ${INDEX[@]+"${INDEX[@]}"}; do
    [[ " ${READ[*]-} " = *" $dir "* ]] || die "--index $dir must also be a --read folder"
done
if [ -z "$EXISTING" ] && [ "$OS" = Linux ] && [ ${#READ[@]} -gt 0 ]; then
    command -v setfacl >/dev/null || die "setfacl is missing: sudo apt install acl"
fi
[ "$OS" = Linux ] || [ ${#INDEX[@]} -eq 0 ] || die "--index is Linux-only for now"

say "Mowca's read-only access on $(hostname) ($OS) — account $ACCOUNT"
[ "$DRY" = 1 ] && say "(dry run: nothing is changed)"

# ----------------------------------------------------------------- account ----
if [ -z "$EXISTING" ]; then
    if ! id "$ACCOUNT" >/dev/null 2>&1; then
        say "Creating the account $ACCOUNT"
        if [ "$OS" = Darwin ]; then
            uid=$(dscl . -list /Users UniqueID | awk '{print $2}' | sort -n |
                  awk 'BEGIN{u=480} $1==u{u++} END{print u}')
            run dscl . -create "/Users/$ACCOUNT"
            run dscl . -create "/Users/$ACCOUNT" UniqueID "$uid"
            run dscl . -create "/Users/$ACCOUNT" PrimaryGroupID -2      # nobody: not staff
            run dscl . -create "/Users/$ACCOUNT" UserShell /bin/sh
            run dscl . -create "/Users/$ACCOUNT" RealName "Mowca (read-only)"
            run dscl . -create "/Users/$ACCOUNT" NFSHomeDirectory "$BASE"
            run dscl . -create "/Users/$ACCOUNT" Password "*"
            run dscl . -create "/Users/$ACCOUNT" IsHidden 1
        else
            run useradd --system --user-group --no-create-home --home-dir "$BASE" \
                --shell /bin/sh --comment "Mowca voice assistant (read-only)" "$ACCOUNT"
            run usermod -p '*' "$ACCOUNT"     # no password, but not "locked" for sshd
        fi
    fi
    if [ "$OS" = Darwin ] && dscl . -read /Groups/com.apple.access_ssh >/dev/null 2>&1; then
        run dseditgroup -o edit -a "$ACCOUNT" -t user com.apple.access_ssh
    fi
    group=$(id -gn "$ACCOUNT" 2>/dev/null || echo nogroup)
    run install -d -o root -m 755 "$BASE" "$BASE/.ssh"
    run install -d -o "$ACCOUNT" -g "$group" -m 755 "$INDEX_DIR"
    [ -e "$LOG" ] || run touch "$LOG"
    run chown "$ACCOUNT" "$LOG"
    run chmod 640 "$LOG"
    run install -d -m 755 /usr/local/bin
    run install -o root -m 755 "$HERE/mowca_exec.py" "$EXEC"
else
    run mkdir -p "$BASE" "$HOME/.ssh" "$INDEX_DIR"      # a NAS may lack install(1)
    run chmod 700 "$BASE" "$HOME/.ssh"
    run cp "$HERE/mowca_exec.py" "$EXEC"
    run chmod 700 "$EXEC"
fi

# ------------------------------------------------------------------ policy ----
say "Writing the policy $CONF"
policy=$("$PY" - "$INDEX_DIR" "$LOG" "${#READ[@]}" ${READ[@]+"${READ[@]}"} \
         ${INDEX[@]+"${INDEX[@]}"} <<'PY'
import json, sys
index_dir, log, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
read, index = sys.argv[4:4 + n], sys.argv[4 + n:]
print(json.dumps({"read": read, "deny": [], "index": index, "index_dir": index_dir,
                  "index_depth": 4, "timeout_s": 60, "long_timeout_s": 900, "log": log},
                 indent=2))
PY
)
echo "$policy" | sed 's/^/    /'
if [ "$DRY" = 0 ]; then
    printf '%s\n' "$policy" > "$CONF"
    chmod 644 "$CONF"
fi

# ------------------------------------------------------------------ the key ----
say "Allowing the Pi's key to run mowca-exec only ($KEYS)"
line="restrict,command=\"$PY $EXEC --config $CONF\" $KEY"
echo "    $line" | cut -c1-150
if [ "$DRY" = 0 ]; then
    touch "$KEYS"
    grep -v "$MARK" "$KEYS" > "$KEYS.new" || true
    printf '%s\n' "$line" >> "$KEYS.new"
    mv "$KEYS.new" "$KEYS"
    if [ -z "$EXISTING" ]; then chown root "$KEYS"; chmod 644 "$KEYS"; else chmod 600 "$KEYS"; fi
fi

# ---------------------------------------------------------- read passage ----
# Parents on the way to each --read folder that others cannot enter: search for
# mowca there, and an explicit "no access" on everything else inside them.
if [ -z "$EXISTING" ] && [ ${#READ[@]} -gt 0 ]; then
    say "Passage to the read folders"
    ACL_NEW=$(mktemp)          # not in $BASE: a dry run creates nothing there
    for dir in "${READ[@]}"; do
        parent=$(dirname "$dir")
        while [ "$parent" != / ]; do
            if [ "$OS" = Darwin ]; then mode=$(stat -f %Lp "$parent")
            else mode=$(stat -c %a "$parent"); fi
            if (( (8#$mode & 1) == 0 )); then               # others: no search here
                if [ "$OS" = Darwin ]; then
                    run chmod +a "$ACCOUNT allow search" "$parent"
                else
                    run setfacl -m "u:$ACCOUNT:x" "$parent"
                fi
                echo "$parent" >> "$ACL_NEW"
                for entry in "$parent"/* "$parent"/.[!.]* "$parent"/..?*; do
                    [ -e "$entry" ] && [ ! -L "$entry" ] || continue
                    keep=0
                    for r in "${READ[@]}"; do
                        [[ "$r" = "$entry" || "$r" = "$entry"/* ]] && keep=1
                    done
                    [ "$keep" = 1 ] && continue
                    if [ "$OS" = Darwin ]; then
                        run chmod +a "$ACCOUNT deny read,search,list" "$entry"
                    else
                        run setfacl -m "u:$ACCOUNT:---" "$entry"
                    fi
                    echo "$entry" >> "$ACL_NEW"
                done
            fi
            parent=$(dirname "$parent")
        done
        if [ "$OS" = Darwin ]; then mode=$(stat -f %Lp "$dir"); else mode=$(stat -c %a "$dir"); fi
        (( (8#$mode & 5) == 5 )) || echo "  ! $dir is not readable by others: Mowca will not see inside"
    done
    if [ "$DRY" = 1 ]; then
        echo "  (would record $(wc -l < "$ACL_NEW" | tr -d ' ') ACL entries in $ACL_LIST)"
        rm -f "$ACL_NEW"
    else
        install -m 644 "$ACL_NEW" "$ACL_LIST"
        rm -f "$ACL_NEW"
    fi
fi

# ------------------------------------------------------------------- sshd ----
if [ -z "$EXISTING" ] && [ "$OS" = Linux ]; then
    SSHD=$(command -v sshd || echo /usr/sbin/sshd)
    allow=$("$SSHD" -T 2>/dev/null | awk 'tolower($1)=="allowusers"{print $2}' | tr '\n' ' ')
    groups_rule=$("$SSHD" -T 2>/dev/null | awk 'tolower($1)=="allowgroups"{print $2}' | tr '\n' ' ')
    if [ -n "$groups_rule" ]; then
        echo "  ! sshd has AllowGroups ($groups_rule): add $ACCOUNT to one of them yourself"
    fi
    if [ -n "$allow" ] && [[ " $allow " != *" $ACCOUNT "* ]]; then
        say "sshd admits only: $allow — adding $ACCOUNT ($DROPIN)"
        if [ "$DRY" = 0 ]; then
            printf '# Mowca (deploy/hosts/setup-host.sh): its read-only account may log in.\n'\
'AllowUsers %s\n' "$ACCOUNT" > "$DROPIN"
            after=$("$SSHD" -T -C "user=$ME,host=localhost,addr=127.0.0.1" 2>/dev/null |
                    awk 'tolower($1)=="allowusers"{print $2}' | tr '\n' ' ')
            if ! "$SSHD" -t || [[ " $after " != *" $ME "* ]] || [[ " $after " != *" $ACCOUNT "* ]]
            then
                rm -f "$DROPIN"
                die "sshd would not admit both $ME and $ACCOUNT (got: $after) — rolled back; "\
"add $ACCOUNT to AllowUsers yourself"
            fi
            echo "    sshd now admits: $after"
            reload_sshd
        else
            echo "  + (would write $DROPIN, check sshd -t / sshd -T, reload)"
        fi
    fi
fi

# ------------------------------------------------------------------ index ----
if [ ${#INDEX[@]} -gt 0 ] && [ -z "$EXISTING" ]; then
    say "Nightly folder sizes: ${INDEX[*]}"
    if [ "$DRY" = 0 ]; then
        cat > /etc/systemd/system/mowca-index.service <<EOF
[Unit]
Description=Mowca: folder sizes for its answers (du, read-only)

[Service]
Type=oneshot
User=$ACCOUNT
Nice=19
IOSchedulingClass=idle
ExecStart=$PY $EXEC --config $CONF --reindex
EOF
        cat > /etc/systemd/system/mowca-index.timer <<EOF
[Unit]
Description=Mowca: nightly folder sizes

[Timer]
OnCalendar=*-*-* 05:35
Persistent=true

[Install]
WantedBy=timers.target
EOF
    fi
    run systemctl daemon-reload
    run systemctl enable --now mowca-index.timer
    run systemctl start --no-block mowca-index.service   # the first index, now
fi

say "Done. From the Pi: deploy/hosts/install.sh --test <this host>"
