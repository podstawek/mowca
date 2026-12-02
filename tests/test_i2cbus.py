"""Freeing a stuck I2C bus (mowca/i2cbus.py)."""

from mowca import i2cbus


class Bus:
    """Pins as pinctrl sees them: a chip holding SDA low until `holds` SCL clocks."""

    def __init__(self, holds: int | None):
        self.holds, self.clocks, self.sda_driven_low = holds, 0, False
        self.funcs = {2: "a3", 3: "a3"}
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str) -> str:
        self.calls.append(args)
        if args[0] == "lev":
            free = self.holds is not None and self.clocks >= self.holds
            return "0\n" if self.sda_driven_low or not free else "1\n"
        _, pin, mode, *_ = args
        pin = int(pin)
        self.funcs[pin] = mode
        if pin == 3 and mode == "op":
            self.clocks += 1
        if pin == 2:
            self.sda_driven_low = mode == "op"
        return ""


def test_a_stuck_bus_is_clocked_free_and_given_back(monkeypatch):
    bus = Bus(holds=1)                                  # free after one clock
    monkeypatch.setattr(i2cbus, "_pinctrl", bus)
    monkeypatch.setattr(i2cbus, "available", lambda: True)
    logs = []
    assert i2cbus.recover(log=logs.append)
    assert bus.funcs == {2: "a3", 3: "a3"}
    assert "freed after 1 clock" in logs[-1]


def test_a_working_bus_is_never_touched(monkeypatch):
    bus = Bus(holds=0)
    monkeypatch.setattr(i2cbus, "_pinctrl", bus)
    monkeypatch.setattr(i2cbus, "available", lambda: True)
    assert not i2cbus.recover(log=lambda m: None)
    assert all(c[0] == "lev" for c in bus.calls)


def test_a_bus_that_stays_stuck_says_so_and_gives_the_pins_back(monkeypatch):
    bus = Bus(holds=None)
    monkeypatch.setattr(i2cbus, "_pinctrl", bus)
    monkeypatch.setattr(i2cbus, "available", lambda: True)
    logs = []
    assert not i2cbus.recover(log=logs.append)
    assert bus.clocks >= i2cbus.CLOCKS and bus.funcs == {2: "a3", 3: "a3"}
    assert "still stuck" in logs[-1]


def test_without_pinctrl_nothing_is_tried(monkeypatch):
    monkeypatch.setattr(i2cbus, "available", lambda: False)
    assert not i2cbus.stuck() and not i2cbus.recover(log=lambda m: None)
