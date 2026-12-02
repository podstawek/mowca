"""The fleet skills' machine registry, read by Mowca (mowca/inventory.py)."""

from __future__ import annotations

import asyncio
import json
import os
import time

from mowca import announce, explore, inventory

MACHINES = """
meta: {updated: 2026-11-23}
machines:
- name: gpubox
  aliases: [boschappl332BA, GZG47NF, localhost]
  kind: computer
  ip: 192.168.1.10
  connection: ethernet
  hardware: Kali tower (x86_64), main workstation/server
  os: Kali rolling
  status: active
  presence: always
  location: Desk
  ram: 32 GB
  last_seen: '2026-11-19'
- name: jetson
  aliases: [ABCD123]
  ram: 128 GB unified
  kind: computer
  ip: 192.168.1.41
  hardware: NVIDIA Jetson AGX Thor devkit
  os: Ubuntu 24.04.4 LTS
  status: active
  location: Attic
  last_seen: '2026-11-19'
  notes:
  - 'FIREWALL: custom iptables files, never retry ufw'
- name: raspberrypi-2
  aliases: [raspberrypi, pi-explorer]
  kind: computer
  ip: 192.168.1.42
  hardware: Raspberry Pi 4
  status: active
- name: router
  kind: infrastructure
  ip: 192.168.1.1
  hardware: Vodafone Speedbox
  status: active
- name: watch
  aliases: [Watch.station]
  kind: device
  status: unknown
"""


def registry(tmp_path, text: str = MACHINES) -> inventory.Inventory:
    (tmp_path / "fleet").mkdir(exist_ok=True)
    (tmp_path / "machines.yaml").write_text(text)
    (tmp_path / "fleet" / "facts.json").write_text(json.dumps({
        "v": 1, "generated_at": "2026-11-20T10:00:00",
        "machines": {"jetson": [{"skill": "fleet-health", "label": "health",
                                  "status": "warn", "text": "mem avail 9.6%"}]}}))
    return inventory.Inventory(tmp_path)


def test_a_machine_named_gets_its_record_and_the_skills_findings(tmp_path):
    inv = registry(tmp_path)
    note = inv.note("Do you see any machine named jetson?")
    assert note.startswith(inventory.MARKS[0])
    assert "NVIDIA Jetson AGX Thor devkit" in note and "Attic" in note
    assert "health: mem avail 9.6% (warn)" in note
    assert "only this registry" in note                       # no live readings from it
    assert "FIREWALL" not in note                             # operator notes stay out
    assert "Raspberry Pi 4" in inv.note("tell me about the raspberrypi 34")


def test_the_computers_listed_when_the_network_is_asked_about(tmp_path):
    note = registry(tmp_path).note("What computers are on my network?")
    assert "gpubox" in note and "jetson" in note and "raspberrypi-2" in note
    assert "2 other devices (device, infrastructure): router, watch" in note


def test_everyday_words_and_other_questions_are_not_machines(tmp_path):
    inv = registry(tmp_path)
    for said in ("Watch this.", "What's the weather like?", "Reset the router of thought",
                 "What time is it?"):
        assert inv.note(said) is None, said


def test_a_machine_mowca_reads_live_is_left_to_the_readings(tmp_path):
    inv = registry(tmp_path)
    inv.readable_ips = {"192.168.1.10"}
    assert inv.note("Is gpubox up?") is None                # the house readings answer
    assert "Kali tower" in inv.note("What is gpubox?")
    assert "takes live readings" in inv.note("What is gpubox?")


def test_read_again_when_the_registry_changes(tmp_path):
    inv = registry(tmp_path)
    assert inv.find("imac") is None
    later = MACHINES + """- name: imac
  aliases: [imac]
  kind: computer
  ip: 192.168.1.44
  hardware: iMac
  status: active
"""
    (tmp_path / "machines.yaml").write_text(later)
    stamp = time.time() + 5
    os.utime(tmp_path / "machines.yaml", (stamp, stamp))
    assert inv.find("imac")["hardware"] == "iMac"
    assert inv.names_by_ip()["192.168.1.44"] == "imac"


def test_a_broken_registry_keeps_the_last_good_one(tmp_path):
    inv = registry(tmp_path)
    assert len(inv.load()) == 5
    (tmp_path / "machines.yaml").write_text("machines: [unclosed")
    stamp = time.time() + 5
    os.utime(tmp_path / "machines.yaml", (stamp, stamp))
    assert len(inv.load()) == 5


def test_a_new_computer_is_told_once_and_those_there_at_first_never(tmp_path):
    inv = registry(tmp_path)
    teller = inventory.NewComputers(inv, announce.Announced(tmp_path / "told.json"))
    assert teller.unannounced(0) == []                        # all there at the start: known
    (tmp_path / "machines.yaml").write_text(MACHINES + """- name: newbox
  kind: computer
  ip: 192.168.1.46
  hardware: a new mini PC
  status: active
""")
    stamp = time.time() + 5
    os.utime(tmp_path / "machines.yaml", (stamp, stamp))
    items = teller.unannounced(0)
    assert [k for k, _ in items] == ["inventory/newbox"]
    assert "a new mini PC" in items[0][1]
    teller.mark_announced([k for k, _ in items])
    assert teller.unannounced(0) == []


def test_the_tool_lists_and_finds(tmp_path):
    run = inventory.tool(registry(tmp_path)).run
    assert "jetson" in run() and "router" not in run().split("Besides")[0]
    assert "Vodafone Speedbox" in run(which="all")
    assert "Jetson" in run(name="ABCD123")
    assert run(name="nosuchbox").startswith("no machine called 'nosuchbox'")


def test_no_registry_no_rule(tmp_path):
    inv = inventory.Inventory(tmp_path / "missing")
    assert not inv.available() and inv.note("What computers are on my network?") is None


def test_sweeps_name_the_registry_machines(tmp_path):
    class Store:
        def __init__(self):
            self.hosts = {}
    ex = explore.Explorer(Store(), log=lambda m: None,
                          pinger=lambda targets, count=3: _pongs(targets))
    ex.inventory = registry(tmp_path)

    async def sweep():
        return ["192.168.1.41", "192.168.1.1"]
    ex._sweep = sweep
    text = asyncio.run(ex.ping_hosts("lan"))
    assert "jetson (192.168.1.41)" in text and "router (192.168.1.1)" in text


async def _pongs(targets):
    return {t: {"avg": 1.0, "loss": 0} for t in targets}


# -- taken on from the registry once Mowca's account answers (explore.adopt) ----------

def _explorer(tmp_path, answers: dict[str, str]):
    from mowca import house
    store = house.HouseStore({}, [], tmp_path / "announced.json")
    asked = []

    async def runner(host, command, timeout=10.0):
        asked.append((host.ssh, host.account, command))
        out = answers.get(host.ssh)
        return (0, out, "") if out else (255, "", "Host key verification failed.")
    ex = explore.Explorer(store, log=lambda m: None, runner=runner)
    ex.inventory = registry(tmp_path)
    return ex, store, asked


def test_a_registry_machine_is_taken_on_once_its_account_answers(tmp_path):
    ex, store, asked = _explorer(tmp_path, {"192.168.1.41": json.dumps({"os": "Linux"})})
    taken = asyncio.run(ex.adopt())
    assert taken == ["jetson"]
    host = store.hosts["jetson"]
    assert host.auto and host.exec_ready and host.account == "mowca" and host.ssh == "192.168.1.41"
    assert {f.name for f in store.facts} == {"jetson.up", "jetson.disk"}
    assert next(f for f in store.facts if f.name == "jetson.disk").command.startswith("df -Pkl")
    assert store.select("how full is jetson's disk?")[0].name == "jetson.disk"
    assert ex.inventory.readable("192.168.1.41")
    # only Mowca's account was asked, only mowca-info, only the computers
    assert {(a, c) for _, a, c in asked} == {("mowca", "mowca-info")}
    assert {ip for ip, _, _ in asked} == {"192.168.1.10", "192.168.1.41", "192.168.1.42"}
    assert asyncio.run(ex.adopt()) == []                     # not asked again so soon


def test_a_mac_gets_its_data_volume_and_the_tools_know_the_names_early(tmp_path):
    ex, store, _ = _explorer(tmp_path, {"192.168.1.42": json.dumps({"os": "Darwin"})})
    asyncio.run(ex.adopt())
    disk = next(f for f in store.facts if f.name == "raspberrypi-2.disk")
    assert disk.command == "df -Pk /System/Volumes/Data"
    assert {"jetson", "gpubox", "raspberrypi-2"} <= set(ex.host_names())


def test_a_tools_toml_machine_is_not_taken_on_twice(tmp_path):
    from mowca import house
    ex, store, asked = _explorer(tmp_path, {"192.168.1.10": json.dumps({"os": "Linux"})})
    store.add(house.Host("gpubox", "gpubox", None), [])     # already listed
    asyncio.run(ex.adopt())
    assert "192.168.1.10" not in {ip for ip, _, _ in asked}


def test_an_adopted_machine_never_runs_with_another_login(tmp_path):
    from mowca import house
    host = house.Host("jetson", "jetson", "192.168.1.41", account="mowca", auto=True)
    code, out = asyncio.run(house.run_command(host, "uptime"))
    assert code == house.UNREACHABLE and "account on jetson does not answer" in out


def test_the_memory_of_the_machine_just_talked_of(tmp_path):
    """17:30: "What's the RAM memory though?" after macbox's disk got
    "128 gigabytes" — and "the note says 128", with no note. It has 64."""
    inv = registry(tmp_path)
    inv.readable_ips = {"192.168.1.10"}                 # read live: uptime and disk only
    earlier = ["Gpubox has 1.5 TB free — the disk is 14% used.", "What's on gpubox?"]
    note = inv.note("No, but what's the RAM memory though?", earlier)
    assert "ram: 32 GB" in note and note.index("gpubox") < note.index("ram: 32 GB")
    assert "a figure it does not give, you do not know" in note
    assert "ram: 32 GB" in inv.note("How much RAM does gpubox have?")
    assert inv.note("Is gpubox up?") is None           # still the readings'
    assert inv.note("How much memory do you have?") is None   # no machine in sight
