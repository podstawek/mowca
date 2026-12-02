"""mowca-exec, the policy on each machine (deploy/hosts/mowca_exec.py)."""

from __future__ import annotations

import importlib.util
import json
import os
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("mowca_exec",
                                               REPO / "deploy" / "hosts" / "mowca_exec.py")
mx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mx)


@pytest.fixture
def cfg(tmp_path):
    data = tmp_path / "data"
    (data / "books" / "poems").mkdir(parents=True)
    (data / "books" / "a.txt").write_text("alpha\nbeta\n")
    (data / "private").mkdir()
    (tmp_path / "secret.txt").write_text("key")
    (data / "escape").symlink_to(tmp_path)                 # a symlink out of the root
    return {"read": [str(data)], "deny": [str(data / "private")], "index": [str(data)],
            "index_dir": str(tmp_path / "index"), "index_depth": 3, "timeout_s": 5,
            "log": str(tmp_path / "exec.log")}


def ok(command, cfg):
    return mx.check(command, cfg)


def refused(command, cfg) -> str:
    with pytest.raises(mx.Refused) as exc:
        mx.check(command, cfg)
    return str(exc.value)


def test_every_fact_command_in_tools_toml_passes(cfg):
    facts = tomllib.loads((REPO / "tools.toml").read_text())["facts"]
    for fact in facts:
        if fact["command"].split()[0] in ("vcgencmd", "nvidia-smi", "zpool") and \
                not mx.which(fact["command"].split()[0]):
            mx.split(fact["command"])                        # not installed on this Pi
            continue
        ok(fact["command"], cfg)


@pytest.mark.parametrize("command", [
    "du -sk {d}/books", "ls -la {d}", "find {d} -name '*.txt' -size +1k | head -n 20",
    "grep -i -F .txt {d}/books/a.txt", "ps -eo pid,comm,%cpu --sort=-%cpu | head -n 6",
    "top -b -n 2 -d 1", "ping -c 3 -q 192.168.1.1", "cat /proc/loadavg",
    "ping -c 2 -W 1 gpubox", "ping -c 2 synology.local",
    "df -Pk /anything", "ip -br addr show", "ss -tulpn", "systemctl status ssh",
    "journalctl -u ssh -n 50", "du -sh {d}/b*", "ls {d} | grep -c .txt", "uptime",
    "ls {d} | sort -r | head -n 3", "date +%Y-%m-%d",
])
def test_read_only_commands_pass(command, cfg):
    ok(command.format(d=cfg["read"][0]), cfg)


@pytest.mark.parametrize(("command", "why"), [
    ("rm -rf /", "not one of the allowed"),
    ("ls {d}; rm -rf {d}", "';' is not allowed"),
    ("ls {d} && id", "'&&' is not allowed"),
    ("ls {d} > {d}/x", "'>' is not allowed"),
    ("ls $(id)", "is not allowed"),
    ("ls {d} | sh", "not one of the allowed"),
    ("ls {d} | du -sk {d}", "only filters"),
    ("/bin/ls {d}", "name the program"),
    ("cat /etc/shadow", "outside the folders"),
    ("cat {d}/../secret.txt", "outside the folders"),
    ("cat {d}/escape/secret.txt", "outside the folders"),       # symlink resolved
    ("ls {d}/private", "off limits"),
    ("cat /proc/1/environ", "off limits"),
    ("ls ~/", "absolute"),
    ("find {d} -delete", "-delete is not allowed"),
    ("find {d} -name x -exec rm {{}} +", "-exec is not allowed"),
    ("sort -o {d}/x {d}/books/a.txt", "-o is not allowed"),
    ("sort --compress-program=sh {d}/books/a.txt", "--compress-program"),
    ("tail -f {d}/books/a.txt", "-f is not allowed"),
    ("du -L -sk {d}", "-L is not allowed"),
    ("grep -R x {d}", "-R is not allowed"),
    ("ls {d} | grep x /etc/passwd", "take no paths"),
    ("uniq {d}/books/a.txt {d}/out", "only as a filter"),
    ("top -n 1", "needs -b"),
    ("top -b -n 100", "between 1 and 5"),
    ("ping 192.168.1.1", "must be given"),
    ("ping -f -c 3 192.168.1.1", "-f is not allowed"),
    ("nmap -sS 192.168.1.0/24", "only host discovery"),
    ("nmap -sn 8.8.8.0/24", "not on the LAN"),
    ("ping -c 2 api.wikipedia.org", "not a LAN name"),
    ("ping -c 2 8.8.8.8", "not on the LAN"),
    ("fping -c 1 example.com", "not a LAN name"),
    ("nmap -sn scanme.nmap.org", "not a LAN name"),
    ("nmap -sn -oN {d}/x 192.168.1.0/24", "not allowed"),
    ("ip netns exec x id", "netns is not allowed"),
    ("systemctl stop ssh", "only status"),
    ("journalctl --vacuum-size=1K", "--vacuum-size"),
    ("zfs destroy bigpool", "only list, get"),
    ("vmstat 1", "needs a count"),
    ("date -s 2020-01-01", "-s is not allowed"),
    ("hostname evil", "takes no name"),
    ("sysctl -w kern.x=1", "-w is not allowed"),
])
def test_anything_else_is_refused_with_a_reason(command, why, cfg):
    assert why in refused(command.format(d=cfg["read"][0]), cfg)


def test_runs_a_pipeline_without_a_shell(cfg):
    d = cfg["read"][0]
    code, out, _err = mx.run(mx.check(f"cat {d}/books/a.txt | grep -c a", cfg), 5, "/")
    assert code == 0 and out.strip() == b"2"
    code, out, _ = mx.run(mx.check("ls `id`", cfg), 5, "/")       # backticks are only text
    assert code != 0


def test_relative_names_mean_the_empty_index_folder(cfg, tmp_path):
    os.makedirs(cfg["index_dir"])
    code, out, _ = mx.run(mx.check("ls secret.txt", cfg), 5, cfg["index_dir"])
    assert code != 0 and out == b""                         # not tmp_path/secret.txt


def test_a_glob_skips_what_lies_outside(cfg):
    d = cfg["read"][0]
    stages = mx.check(f"du -sk {d}/*", cfg)
    assert f"{d}/books" in stages[0] and f"{d}/escape" not in stages[0]


def test_a_command_that_runs_too_long_is_stopped(cfg):
    code, _out, err = mx.run([["/bin/sleep", "5"]], 0.3, "/")
    assert code == 124 and b"stopped after" in err


def test_ssh_entry_point_logs_and_refuses(cfg, tmp_path, monkeypatch, capsys):
    path = tmp_path / "exec.json"
    path.write_text(json.dumps(cfg))
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "cat /etc/shadow")
    assert mx.main(["--config", str(path)]) == mx.REFUSED
    assert "outside the folders" in capsys.readouterr().err
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", f"ls {cfg['read'][0]}")
    assert mx.main(["--config", str(path)]) == 0
    assert "books" in capsys.readouterr().out
    log = [json.loads(line) for line in Path(cfg["log"]).read_text().splitlines()]
    assert [e["result"][:7] for e in log] == ["refused", "exit 0"]


def test_index_and_info(cfg, tmp_path, monkeypatch, capsys):
    os.chmod(Path(cfg["read"][0]) / "private", 0)
    try:
        assert mx.reindex(cfg) == 0
    finally:
        os.chmod(Path(cfg["read"][0]) / "private", 0o755)
    text = Path(mx.index_file(cfg, cfg["read"][0])).read_text()
    assert text.startswith(f"# root {cfg['read'][0]} at ")
    assert f"\t{cfg['read'][0]}/books/poems\n" in text
    if os.geteuid() != 0:
        assert f"! {cfg['read'][0]}/private" in text
    path = tmp_path / "exec.json"
    path.write_text(json.dumps(cfg))
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "mowca-info")
    capsys.readouterr()
    assert mx.main(["--config", str(path)]) == 0
    about = json.loads(capsys.readouterr().out)
    assert about["read"] == cfg["read"] and about["index"][0]["at"]
    assert "du" in about["programs"] and "rm" not in about["programs"]
