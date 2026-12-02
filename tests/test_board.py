"""The XVF3800's settings at every start (mowca/board.py), against a fake USB device."""

from __future__ import annotations

import struct

from mowca import board


class FakeDevice:
    """Answers control requests like the board: reads return status 0 and the value."""

    def __init__(self, op_l=(8, 0), dts=0):
        self.values = {(35, 15): struct.pack("<BB", *op_l), (17, 31): struct.pack("<i", dts)}
        self.writes = []

    def ctrl_transfer(self, request_type, request, value, index, data_or_length, timeout):
        key = (index, value & 0x7F)
        if value & 0x80:                                   # a read
            return bytes([0]) + self.values[key]
        self.values[key] = bytes(data_or_length)
        self.writes.append(key)
        return len(data_or_length)


def fake_board(dev):
    return board.Board(find=lambda **kw: dev)


def test_the_asr_beam_and_double_talk_are_set_and_read_back():
    dev = FakeDevice()
    line = board.apply("asr", 13, fake_board(dev))
    assert line == "board: Mowca hears the ASR beam, double-talk 13"
    assert struct.unpack("<BB", dev.values[(35, 15)]) == (7, 3)
    assert struct.unpack("<i", dev.values[(17, 31)]) == (13,)
    dev.writes.clear()
    board.apply("asr", 13, fake_board(dev))
    assert dev.writes == []                                # already so: nothing written


def test_the_default_can_be_put_back_or_left_alone():
    dev = FakeDevice(op_l=(7, 3), dts=13)
    assert board.apply("processed", -1, fake_board(dev)) == \
        "board: Mowca hears the processed output"
    assert board.apply("", -1) == "board: left as it is"


def test_no_board_is_said_and_mowca_carries_on(monkeypatch):
    def missing(**kw):
        return None

    import usb.core

    monkeypatch.setattr(usb.core, "find", missing)
    line = board.apply("asr", 13)
    assert line.startswith("board: not set — the reSpeaker XVF3800") and "not on USB" in line
