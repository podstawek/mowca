"""Status display abstraction (docs/DISPLAY.md).

Backends: null, console, hub75 —
the Waveshare 64x32 RGB matrix driven by hzeller's rpi-rgb-led-matrix (Pi 5 via the
RP1) — and terminal: the same 64x32 picture pinned at the top of the terminal, for
--text over SSH. Several at once: "hub75,terminal". The picture itself is painted in
mowca/panel.py, so every backend shows the same pixels. Screen layout: the bottom
two rows (30-31) are reserved for the status strip (mowca/activity.py), always;
everything else gets 64x30.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import sys
from abc import ABC, abstractmethod
from enum import StrEnum

from mowca.panel import ANSWER_COLOUR, HEIGHT, SCREEN, STRIP_ROWS, WIDTH, Painter

__all__ = ["ANSWER_COLOUR", "HEIGHT", "SCREEN", "STRIP_ROWS", "WIDTH"]

FPS = 20
TERMINAL_FPS = 10              # over SSH: changed cells only, at most this often


class DisplayState(StrEnum):
    IDLE = "idle"            # asleep/at rest, nobody around
    LISTENING = "listening"  # user speech active (mic RMS / VAD)
    TRANSCRIBING = "transcribing"
    THINKING = "thinking"    # LLM generating
    SPEAKING = "speaking"    # TTS playback (matrix will VU-meter the frames)
    ERROR = "error"


class StatusDisplay(ABC):
    """Backend-agnostic status display. Implementations must be async-safe."""

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def set_state(self, state: DisplayState) -> None: ...

    async def set_hint(self, hint: str | None) -> None:  # noqa: B027 — optional, default: nothing
        """A standing hint beside the state, e.g. "thinking on the Spark (1)"; None
        clears it. On the matrix: a small corner icon — still to draw (docs/DISPLAY.md)."""

    async def set_battery(self, percent: float | None, charging: bool = False,  # noqa: B027
                          low: bool = False) -> None:
        """Optional, default: nothing. Mowca's battery gauge; percent None hides
        it. On the matrix (still to draw, docs/DISPLAY.md): battery.battery_bitmap() —
        outline, fill, a bolt when charging — in red when low."""


    def show_colour(self, name: str, rgb: tuple[int, int, int]) -> None:  # noqa: B027
        """Optional, default: nothing. A colour asked for (mowca/colours.py): a disc of it
        with its HTML code; until the next question or colours.SHOW_S."""

    def show_text(self, text: str, pixels: list[tuple[int, int]],  # noqa: B027
                  rgb: tuple[int, int, int] | None = None) -> None:
        """Optional, default: nothing. Writing asked for (mowca/glyphs.py): its lit pixels,
        drawn already, in rgb (an emoji's colour) or the usual white; until the next
        question or glyphs.SHOW_S."""

    def show_answer(self, text: str) -> None:  # noqa: B027 — optional, default: nothing
        """The answer, very short ("20:52", "86 days", "Floods"), for the screen
        (mowca/screen.py); shown until the next question or for 20 s."""

    def show_ticker(self, text: str, pixels) -> None:  # noqa: B027 — optional
        """Optional, default: nothing. The music's title (mowca/music.py) as a
        glyphs.Scrolling, run across once when nothing else is on — in place of the
        screensaver, without counting as anything going on."""

    def set_saver(self, provider, after_s: float) -> None:  # noqa: B027 — optional
        """The screensaver (mowca/saver.py): after after_s of quiet the time and, from
        provider() -> (temperature, sky words), the weather; None turns it off."""

    def set_brightness(self, percent: int, show: bool = True) -> None:  # noqa: B027 — optional
        """The matrix's brightness, changed while running (mowca/brightness.py); with
        show, the gauge of it — every level, the current one bright — for a moment."""

    def set_mouth(self, face) -> None:  # noqa: B027 — optional, default: nothing
        """The mouth (mowca/mouth.py): a Face, drawn whenever nothing else is on, and now
        and then over the screensaver."""

    def show_mood(self, expression: str | None) -> None:  # noqa: B027 — optional
        """The conversation's mood for the mouth (mouth.EXPRESSIONS; None: none)."""

    def set_timers(self, provider) -> None:  # noqa: B027 — optional, default: nothing
        """Timers and alarms (mowca/timers.py): provider() -> timers.View; a ringing one
        shown over everything, the soonest timer's countdown when nothing else is on,
        small marks on the screensaver while any are set."""

    def idle_seconds(self) -> float | None:
        """How long nothing has been on the screen and no turn open (the screensaver's
        clock; mowca/music.py plays after the same delay); None when this display cannot
        tell."""
        return None


class NullDisplay(StatusDisplay):
    """No display at all — the default until the LED matrix is wired up."""

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def set_state(self, state: DisplayState) -> None:
        pass


class ConsoleDisplay(StatusDisplay):
    """Prints state transitions — useful for debugging without hardware."""

    async def start(self) -> None:
        print("[display] started", flush=True)

    async def stop(self) -> None:
        print("[display] stopped", flush=True)

    async def set_state(self, state: DisplayState) -> None:
        print(f"[display] {state.value}", flush=True)

    async def set_hint(self, hint: str | None) -> None:
        print(f"[display] hint: {hint or 'cleared'}", flush=True)

    def show_answer(self, text: str) -> None:
        print(f"[display] answer: {text}", flush=True)

    def show_ticker(self, text: str, pixels) -> None:
        print(f"[display] ♪ {text}", flush=True)

    def show_text(self, text: str, pixels: list[tuple[int, int]],
                  rgb: tuple[int, int, int] | None = None) -> None:
        print(f"[display] text: {text}" + (" in #{:02X}{:02X}{:02X}".format(*rgb) if rgb else ""),
              flush=True)

    def show_colour(self, name: str, rgb: tuple[int, int, int]) -> None:
        r, g, b = rgb
        swatch = f"\033[48;2;{r};{g};{b}m      \033[0m"   # a true-colour block, if supported
        print(f"[display] colour: {swatch} {name} #{r:02X}{g:02X}{b:02X}", flush=True)

    def set_saver(self, provider, after_s: float) -> None:
        print(f"[display] screensaver: {'off' if provider is None else f'after {after_s:g} s'}",
              flush=True)

    def set_brightness(self, percent: int, show: bool = True) -> None:
        print(f"[display] brightness: {percent}%", flush=True)

    async def set_battery(self, percent: float | None, charging: bool = False,
                          low: bool = False) -> None:
        if percent is None:
            print("[display] battery: hidden", flush=True)
            return
        bars = round(percent / 20)
        print(f"[display] battery: [{'#' * bars}{'.' * (5 - bars)}] {percent:.0f}%"
              + (" charging" if charging else "") + (" LOW" if low else ""), flush=True)


class PanelDisplay(StatusDisplay):
    """A display showing the panel's picture (mowca/panel.py), redrawn by a loop."""

    fps = FPS

    def __init__(self, board) -> None:
        self._board = board
        self.painter = Painter(board)
        self._task: asyncio.Task | None = None
        self.state: DisplayState = DisplayState.IDLE
        self.hint: str | None = None
        self.battery: tuple[float | None, bool, bool] = (None, False, False)
        self.tick = True               # advance the status board (one display does)

    async def set_state(self, state: DisplayState) -> None:
        self.state = state

    async def set_hint(self, hint: str | None) -> None:
        self.hint = hint

    async def set_battery(self, percent: float | None, charging: bool = False,
                          low: bool = False) -> None:
        self.battery = (percent, charging, low)

    def show_answer(self, text: str) -> None:
        self.painter.show_answer(text)

    def show_colour(self, name: str, rgb: tuple[int, int, int]) -> None:
        self.painter.show_colour(rgb)

    def show_text(self, text: str, pixels: list[tuple[int, int]],
                  rgb: tuple[int, int, int] | None = None) -> None:
        self.painter.show_text(pixels, rgb)

    def show_ticker(self, text: str, pixels) -> None:
        self.painter.show_ticker(pixels)

    def set_saver(self, provider, after_s: float) -> None:
        self.painter.set_saver(provider, after_s)

    def set_timers(self, provider) -> None:
        self.painter.set_timers(provider)

    def set_mouth(self, face) -> None:
        self.painter.set_mouth(face)

    def show_mood(self, expression: str | None) -> None:
        self.painter.show_mood(expression)

    def idle_seconds(self) -> float | None:
        return self.painter.idle_seconds()

    def set_brightness(self, percent: int, show: bool = True) -> None:
        if show:
            self.painter.show_gauge(percent)

    def _start_loop(self) -> None:
        from mowca import panel, saver
        from mowca.screen import FONTS
        for name in {f[0] for f in FONTS} | {"5x7", "4x6", "10x20", "9x15B", "7x13B", "6x10",
                                             saver.TIME_FONT, saver.TEMP_FONT}:
            panel.font(name)                           # read now, not on the loop mid-turn
        self._task = asyncio.create_task(self._loop())

    async def _stop_loop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _loop(self) -> None:
        """Draw on a fixed beat, each frame due 1/fps after the last one was due — not
        1/fps after it finished drawing, which ran the panel at ~19.75 Hz and made text
        scrolling at 20 px/s jump 2 px once every ~4 s. Behind by more
        than a frame (a stall), the beat starts again from now instead of rushing."""
        failed = False
        loop = asyncio.get_running_loop()
        period = 1 / self.fps
        due = loop.time()
        while True:
            try:
                self.draw()
            except Exception:  # a drawing bug must not take Mowca down — said once
                if not failed:
                    from loguru import logger
                    logger.exception("display: drawing failed (keeps trying)")
                failed = True
            due += period
            now = loop.time()
            if now - due > period:
                due = now
            await asyncio.sleep(max(0.0, due - now))

    def draw(self) -> None:
        raise NotImplementedError


class Hub75Display(PanelDisplay):
    """The LED matrix: at 20 Hz the picture is painted and copied to the LEDs."""

    def __init__(self, board, brightness: int = 40, slowdown: int = 1,
                 pio: bool = False, rgb_order: str = "RGB") -> None:
        super().__init__(board)
        self._opts = (brightness, slowdown, pio, rgb_order)
        self._matrix = None
        self._last: list | None = None          # the picture on the panel now

    async def start(self) -> None:
        from rgbmatrix import RGBMatrix, RGBMatrixOptions

        brightness, slowdown, pio, rgb_order = self._opts
        o = RGBMatrixOptions()
        o.rows, o.cols, o.chain_length, o.parallel = HEIGHT, WIDTH, 1, 1
        o.hardware_mapping = "regular"      # docs/WIRING.md; E unused (1/16 scan)
        o.brightness, o.gpio_slowdown = brightness, slowdown
        o.led_rgb_sequence = rgb_order      # this panel: RBG (green and blue swapped)
        o.drop_privileges = False
        if pio:
            o.rp1_pio = True
        if os.geteuid() != 0:
            o.disable_hardware_pulsing = True
        self._matrix = RGBMatrix(options=o)
        self._matrix.Clear()
        self._start_loop()

    async def stop(self) -> None:
        await self._stop_loop()
        if self._matrix:
            self._matrix.Clear()

    def set_brightness(self, percent: int, show: bool = True) -> None:
        """The driver takes a new brightness while running, but applies it as pixels are
        written: the whole picture is sent again on the next draw."""
        super().set_brightness(percent, show)
        _, *rest = self._opts
        self._opts = (max(1, min(100, int(percent))), *rest)
        if self._matrix is not None:
            self._matrix.brightness = self._opts[0]
            self._last = None

    def draw(self) -> None:
        """Only the pixels that changed go to the panel, straight onto the picture it is
        refreshing — no SwapOnVSync. That waited for the panel's next refresh (~8 ms)
        on the event loop, which also carries the audio: at 20 Hz regardless, it held
        the loop up to half the time (ticks late by up to 19 ms); in a
        thread it still held Python's lock. Pixel by pixel there is no blank frame
        between pictures, so nothing flickers."""
        frame = self.painter.paint(tick=self.tick)
        pixels = frame.pixels
        last = self._last
        if pixels == last:
            return
        m = self._matrix
        for i, rgb in enumerate(pixels):
            if last is None or rgb != last[i]:
                x, y = i % WIDTH, i // WIDTH
                if rgb is None:
                    m.SetPixel(x, y, 0, 0, 0)
                else:
                    m.SetPixel(x, y, *rgb)
        self._last = list(pixels)


class TerminalDisplay(PanelDisplay):
    """The panel pinned at the top of the terminal (--text over SSH): its 64x32 pixels as
    64x16 half-block characters ("▀": the top pixel in the text colour, the bottom one
    in the background), in a frame; the chat scrolls in the region below it (an ANSI
    scroll region). Only the cells that changed are redrawn, at most 10 times a second.
    Too small a terminal, or output that is not one, and it stays off."""

    fps = TERMINAL_FPS
    LINES = HEIGHT // 2 + 2            # the pixels and the frame around them
    MIN_ROWS = LINES + 6               # room left for the chat

    def __init__(self, board, out=None) -> None:
        super().__init__(board)
        self._out = out or sys.stdout
        self._size: tuple[int, int] | None = None
        self._shown: list[str | None] = []
        self.active = False

    async def start(self) -> None:
        if not self._fits():
            return
        self.active = True
        self._out.write("\n" * self.LINES)          # push what is there above the panel
        self._setup(to_bottom=True)
        self._start_loop()

    def _fits(self) -> bool:
        if not getattr(self._out, "isatty", lambda: False)():
            return False
        cols, rows = shutil.get_terminal_size()
        return cols >= WIDTH + 2 and rows >= self.MIN_ROWS

    def _setup(self, to_bottom: bool = False) -> None:
        cols, rows = shutil.get_terminal_size()
        self._size = (cols, rows)
        self._shown = [None] * (WIDTH * (HEIGHT // 2))
        label = " Mowca 64x32 "
        top = "┌" + "─" * WIDTH + "┐"
        bottom = "└" + label + "─" * (WIDTH - len(label)) + "┘"
        out = ["\0337",                              # keep the chat's cursor
               f"\033[{self.LINES + 1};{rows}r",      # the chat scrolls below the panel
               f"\033[1;1H\033[2K{top}"]
        out += [f"\033[{2 + r};1H\033[2K│\033[{2 + r};{WIDTH + 2}H│" for r in range(HEIGHT // 2)]
        out += [f"\033[{self.LINES};1H\033[2K{bottom}", "\0338",
                f"\033[{rows};1H" if to_bottom else ""]   # the chat starts at the bottom
        self._out.write("".join(out))
        self._out.flush()

    def draw(self) -> None:
        if not self.active:
            return
        if shutil.get_terminal_size() != self._size:     # resized: set it all up again
            if not self._fits():
                self.active = False
                self._out.write("\0337\033[r\0338")
                self._out.flush()
                return
            self._setup()
        frame = self.painter.paint(tick=self.tick)
        out = []
        for row in range(HEIGHT // 2):
            for x in range(WIDTH):
                cell = self._cell(frame.get(x, 2 * row), frame.get(x, 2 * row + 1))
                i = row * WIDTH + x
                if self._shown[i] != cell:
                    self._shown[i] = cell
                    out.append(f"\033[{2 + row};{2 + x}H{cell}")
        if out:
            self._out.write("\0337" + "".join(out) + "\033[0m\0338")
            self._out.flush()

    @staticmethod
    def _cell(top, bottom) -> str:
        """Two pixels in one character: ▀ in the top pixel's colour over the bottom's
        background; an LED that is off shows the terminal's own background."""
        if top is None and bottom is None:
            return "\033[0m "
        if top is None:
            return "\033[0;38;2;{};{};{}m▄".format(*bottom)
        if bottom is None:
            return "\033[0;38;2;{};{};{}m▀".format(*top)
        return "\033[0;38;2;{};{};{};48;2;{};{};{}m▀".format(*top, *bottom)

    async def stop(self) -> None:
        await self._stop_loop()
        if self.active:
            rows = shutil.get_terminal_size().lines
            self._out.write(f"\0337\033[r\0338\033[{rows};1H\n")   # the whole screen scrolls again
            self._out.flush()
            self.active = False


class MultiDisplay(StatusDisplay):
    """Several displays at once ("hub75,terminal"); the first advances the status board."""

    def __init__(self, displays: list[StatusDisplay]) -> None:
        self.displays = displays
        for i, d in enumerate(displays):
            if isinstance(d, PanelDisplay):
                d.tick = not any(isinstance(e, PanelDisplay) for e in displays[:i])

    async def start(self) -> None:
        for d in self.displays:
            await d.start()

    async def stop(self) -> None:
        for d in reversed(self.displays):
            await d.stop()

    async def set_state(self, state: DisplayState) -> None:
        for d in self.displays:
            await d.set_state(state)

    async def set_hint(self, hint: str | None) -> None:
        for d in self.displays:
            await d.set_hint(hint)

    async def set_battery(self, percent: float | None, charging: bool = False,
                          low: bool = False) -> None:
        for d in self.displays:
            await d.set_battery(percent, charging, low)

    def show_answer(self, text: str) -> None:
        for d in self.displays:
            d.show_answer(text)

    def show_colour(self, name: str, rgb: tuple[int, int, int]) -> None:
        for d in self.displays:
            d.show_colour(name, rgb)

    def set_saver(self, provider, after_s: float) -> None:
        for d in self.displays:
            d.set_saver(provider, after_s)

    def set_timers(self, provider) -> None:
        for d in self.displays:
            d.set_timers(provider)

    def set_mouth(self, face) -> None:
        for d in self.displays:
            d.set_mouth(face)

    def show_mood(self, expression: str | None) -> None:
        for d in self.displays:
            d.show_mood(expression)

    def idle_seconds(self) -> float | None:
        return next((s for s in (d.idle_seconds() for d in self.displays) if s is not None),
                    None)

    def set_brightness(self, percent: int, show: bool = True) -> None:
        for d in self.displays:
            d.set_brightness(percent, show)

    def show_text(self, text: str, pixels: list[tuple[int, int]],
                  rgb: tuple[int, int, int] | None = None) -> None:
        for d in self.displays:
            d.show_text(text, pixels, rgb)

    def show_ticker(self, text: str, pixels) -> None:
        for d in self.displays:
            d.show_ticker(text, pixels)


def build_display(name: str, cfg: dict | None = None, board=None) -> StatusDisplay:
    names = [n.strip().lower() for n in (name or "null").split(",") if n.strip()]
    if len(names) > 1:
        return MultiDisplay([build_display(n, cfg, board) for n in names])
    from mowca.activity import BOARD

    match names[0] if names else "null":
        case "null":
            return NullDisplay()
        case "console":
            return ConsoleDisplay()
        case "terminal":
            return TerminalDisplay(board or BOARD)
        case "hub75":
            cfg = cfg or {}
            return Hub75Display(board or BOARD, int(cfg.get("brightness", 40)),
                                int(cfg.get("slowdown", 1)), bool(cfg.get("pio", False)),
                                str(cfg.get("rgb_order", "RGB")).upper())
        case unknown:
            msg = (f"Unknown display backend: {unknown!r} (expected: null, console, hub75, "
                   f"terminal, or several: hub75,terminal)")
            raise ValueError(msg)
