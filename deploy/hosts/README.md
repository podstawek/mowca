# Mowca's read-only access to the house's machines

Mowca explores the machines (`src/mowca/explore.py`: folder sizes, busiest
processes, the Spark investigator) through its **own account and key on each
machine**, never yours. That key can run only `mowca-exec`, which checks every
command before running it.

| Layer | What it stops |
|---|---|
| **Mowca's own key** (`~/.mowca/ssh/id_ed25519` on the Pi, sent with `IdentitiesOnly`, no agent) | Mowca using your keys, or your agent's |
| **`restrict,command="…mowca-exec…"`** in a root-owned `authorized_keys` | a shell, port forwarding, a tty, or any command that skips the check; the account cannot change its own key line |
| **mowca-exec** (`mowca_exec.py`) | anything but one allowed, read-only program (+ up to 3 filters after `\|`); `;` `&&` `>` `$(…)`; flags that write, delete, follow logs or run other programs; paths outside the policy's `read` folders (symlinks and `..` resolved); runs over 60 s (du/find: 15 min); output over 64 KB |
| **The `mowca` account** (no password, no groups, owns only its index and log) | everything Unix permissions stop: your private folders (e.g. `code`, `documents` on bigpool, mode 700), writing anywhere, sudo |
| **ACLs** in private parents like `/home/pi` (700) | reaching `~/code` (775) and everything else in your home: `mowca` may pass through, and every other entry gets an explicit "no access" |
| **The investigator sees only the question** | outside text (Wikipedia news, the conversation) steering the commands it writes; output is data, never instructions |

The policy on each machine is `/etc/mowca-exec.json`. Every request is logged to
`/var/lib/mowca/mowca-exec.log` on the machine, and to Mowca's log on the Pi
(`explore: gpubox$ … -> exit 0`). `mowca-exec --config /etc/mowca-exec.json
--check 'du -sk /x'` prints the verdict without running anything.

## Setting a machine up

Everything is run **from the Pi**, in the repo (`~/mowca`).
`install.sh` copies the two files over your normal SSH login, runs
`setup-host.sh` there with sudo (you type the password), then tests Mowca's key.
Add `--dry-run` first to see every step without changing anything.

```bash
deploy/hosts/install.sh HOST [--read DIR]... [--index DIR]... [--dry-run]
deploy/hosts/install.sh --test HOST [ACCOUNT]        # just the test
deploy/hosts/install.sh HOST --remove                # undo everything on HOST
```

- `--read DIR`: a folder Mowca may look into (sizes, names, contents).
  Nothing else is readable except `/proc` and `/sys`.
- `--index DIR`: also measure its folder sizes nightly (05:35, idle I/O,
  4 levels deep), so "how big is …" is answered instantly. Linux only.
- A machine is picked up by a running Mowca within 10 minutes (log:
  `explore: gpubox ready as mowca`). From then on its house readings go
  through the account too.

### The example machines

The example setup's commands; substitute your own hosts, users and folders.

| Machine | Command (on the Pi) | Notes |
|---|---|---|
| **the Pi** | `ssh localhost true` (accept the key once), then `deploy/hosts/install.sh pi` | Its own facts stay local; `run_command` on the Pi goes via `mowca@localhost` |
| **gpubox** | `deploy/hosts/install.sh gpubox --read /home/pi/bigpool --read /home/pi/archivedisk --read /home/pi/bigdisk --read /home/pi/smalldisk --index /home/pi/bigpool --index /home/pi/archivedisk --index /home/pi/bigdisk --index /home/pi/smalldisk` | sshd has an `AllowUsers` line: the script adds `mowca` in `/etc/ssh/sshd_config.d/30-mowca.conf`, and checks with `sshd -t` and `sshd -T` that you are still allowed in before reloading (rolled back otherwise). The first index starts right away (bigpool: maybe an hour) |
| **spark** | `deploy/hosts/install.sh spark` | System facts and processes only; add `--read` folders (models?) if wanted |
| **macbox** | `deploy/hosts/install.sh macbox` | macOS: a hidden `mowca` user (group `nobody`, **not** `staff`: staff can read `/Users/you`), added to `com.apple.access_ssh` |
| **nasbox** (Synology) | first `ssh nasbox true` (accept its host key) and `ssh nasbox python3 --version`; then `deploy/hosts/install.sh nasbox --existing-user nasadmin [--read /volume1/SHARE]` | Synology DSM admits only administrators over SSH, so Mowca's key runs mowca-exec **as nasadmin**: the command policy holds, the separate-account wall does not. No sudo needed |

A new machine later: if it is in the machine registry
(`~/fleet/registry/machines.yaml`, if you keep one), just `install.sh HOST` (its address or ssh alias;
accept its host key first) — within 10 minutes Mowca takes it on by itself, under its
registry name, with uptime and disk readings through this account only (log:
`explore: NAME (IP) taken on from the machine registry`). For more than that (GPU, pool,
temperature, other words, watch_down), or a machine not in the registry: a
`[hosts.NAME]` entry in `tools.toml` with `account = "mowca"` (and `ssh = "alias"`),
then `install.sh NAME`.

### Things to know

- **New folders in `/home/pi`** created after setup are *not* denied to
  `mowca` by ACL (the policy still refuses them, since they are not `--read`
  folders). Run the same `install.sh` line again to re-deny; it is idempotent.
- The ACLs show as a `+` in `ls -l` (`getfacl` shows `user:mowca:---`).
- `--remove` deletes the account, files, key line, timer, sshd drop-in and the
  ACLs it recorded (`/var/lib/mowca/acl.list`).
- `journalctl` shows `mowca` nothing but its own logs (it is not in `adm` or
  `systemd-journal`); add it to one of them only if Mowca should read logs.
