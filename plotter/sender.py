"""Stream a validated job to a GRBL-style controller, one line at a time.

Protocol: send one line, wait for `ok`, then send the next. The PC holds the
whole job, so the Arduino only ever needs a line buffer and GRBL's small
planner queue.

Progress is written as plotter-event-v1 JSONL, which the existing Monitor/GUI
already understands. GRBL's `ok` means "accepted into the planner", not
"executed", so the executed prefix reported while running is a conservative
lower bound. Completion is reported only after the controller says it is idle.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from .gcode import Job, load_job
from .geometry import Point
from .progress import ExecutionEvent

LOG = logging.getLogger(__name__)

MAX_LINE_BYTES = 80  # GRBL's line buffer is 80 characters
PLANNER_LOOKAHEAD = 0  # Firmware phản hồi 'ok' sau khi chạy xong từng nét
LINE_TIMEOUT = 60.0  # seconds to wait for `ok` (a full planner blocks until a move ends)
DRAIN_TIMEOUT = 600.0  # seconds to wait for the last queued moves to finish
HEARTBEAT_SECONDS = 1.0  # keeps the monitor's no-feedback watchdog quiet while waiting
PROGRESS_SECONDS = 0.25
STARTUP_PAUSE = 2.5  # opening the port resets an Arduino UNO
WAKE_PAUSE = 1.0


class Stopped(Exception):
    """The caller asked the job to stop."""


class EventLog:
    """Append-only plotter-event-v1 file, read by JsonlSource."""

    def __init__(self, path: Path, job_id: str, echo: bool = False):
        self.job_id, self.echo = job_id, echo
        self.sequence = 0
        self.terminal = False
        path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = path.open("w", encoding="utf-8", newline="\n", buffering=1)

    def emit(
        self,
        kind: str,
        confirmed: int | None = None,
        message: str = "",
        position: Point | None = None,
    ) -> None:
        if self.terminal:  # the monitor rejects anything after completed/error
            return
        self.sequence += 1
        event = ExecutionEvent(
            self.job_id, self.sequence, kind, False, confirmed, position, message[:1000]
        )
        self.stream.write(json.dumps(event.to_dict()) + "\n")
        self.terminal = kind in {"completed", "error"}
        if self.echo:
            pos_str = f" | Pos: ({position.x:.2f}, {position.y:.2f}) mm" if position else ""
            if kind == "progress":
                print(f"\r{message}{pos_str}", end="", flush=True)
            elif kind != "heartbeat":
                print(f"\n{kind}: {message}{pos_str}", flush=True)

    def close(self) -> None:
        self.stream.close()


def job_lines(job: Job) -> list[str]:
    """One cleaned line per instruction (empty string = nothing to send)."""
    lines = []
    for item in job.instructions:
        line = item.text.split(";", 1)[0].strip()
        if line and (not line.isascii() or len(line) > MAX_LINE_BYTES):
            raise ValueError(f"Instruction cannot be sent to GRBL: {item.text!r}")
        lines.append(line)
    return lines


class GrblSender:
    def __init__(
        self,
        job: Job,
        port: str,
        baud: int,
        log: EventLog,
        stop: threading.Event,
        zero_here: bool = False,
    ):
        self.job, self.port, self.baud = job, port, baud
        self.log, self.stop, self.zero_here = log, stop, zero_here
        self.lines = job_lines(job)
        self.ser = None
        self.error = ""
        self._last_beat = 0.0

    # --- low-level helpers -------------------------------------------------

    def _beat(self) -> None:
        now = time.monotonic()
        if now - self._last_beat >= HEARTBEAT_SECONDS:
            self._last_beat = now
            self.log.emit("heartbeat", message="Waiting for controller")

    def _pause(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.stop.wait(0.1):
                raise Stopped
            self._beat()

    def _readline(self) -> str:
        return self.ser.readline().decode("ascii", errors="replace").strip()

    def _send(self, line: str, check_stop: bool = True) -> None:
        """Send one line and wait for its `ok`. A stop never interrupts a line in flight."""
        if check_stop and self.stop.is_set():
            raise Stopped
        self.ser.write(line.encode("ascii") + b"\n")
        deadline = time.monotonic() + LINE_TIMEOUT
        while time.monotonic() < deadline:
            reply = self._readline()
            if reply == "ok":
                return
            if reply.startswith(("error", "ALARM")):
                raise RuntimeError(f"Controller replied {reply!r} to {line!r}")
            if reply.startswith("Grbl"):
                raise RuntimeError("Controller reset during the job")
            self._beat()
        raise RuntimeError(f"No reply to {line!r} within {LINE_TIMEOUT:.0f} s")

    def _wait_idle(self, timeout: float) -> None:
        """Poll GRBL's status (`?`) until it reports Idle."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.ser.write(b"?")
            reply_deadline = time.monotonic() + 0.5
            while time.monotonic() < reply_deadline:
                reply = self._readline()
                if not reply.startswith("<"):
                    continue
                state = reply[1:].split("|", 1)[0].split(":", 1)[0]
                if state == "Idle":
                    return
                if state == "Alarm":
                    raise RuntimeError(
                        "Controller is in Alarm state; clear it ($X) or home it ($H) first"
                    )
                break
            self._beat()
            time.sleep(0.1)
        raise RuntimeError("Controller did not become idle")

    # --- job ---------------------------------------------------------------

    def _session(self) -> None:
        self._pause(STARTUP_PAUSE)
        self.ser.reset_input_buffer()
        self.ser.write(b"\r\n\r\n")  # wake GRBL
        self._pause(WAKE_PAUSE)
        self.ser.reset_input_buffer()
        self._wait_idle(10.0)
        total = len(self.lines)
        current_pos = Point(0.0, 0.0)
        self.log.emit("running", 0, "Connected; streaming one line at a time", position=current_pos)
        if self.zero_here:
            self._send("G92 X0 Y0")
        last = 0.0
        for index, line in enumerate(self.lines):
            if line:
                self._send(line)
            instr = self.job.instructions[index]
            if instr.end is not None:
                current_pos = instr.end
            accepted = index + 1
            now = time.monotonic()
            if now - last >= PROGRESS_SECONDS:
                last = now
                self.log.emit(
                    "progress",
                    max(0, accepted - PLANNER_LOOKAHEAD),
                    f"{accepted}/{total} lines executed",
                    position=current_pos,
                )
        self._wait_idle(DRAIN_TIMEOUT)
        self.log.emit("completed", total, "Controller reports idle", position=current_pos)

    def _lift_pen(self) -> None:
        """Best effort after a failure: let queued moves finish, then raise the pen."""
        try:
            self._wait_idle(30.0)
            for command in self.job.profile.pen_up:
                self._send(command, check_stop=False)
        except Exception as exc:
            LOG.warning("Could not lift the pen automatically: %s", exc)

    def _fail(self, message: str) -> bool:
        self.error = message
        self.log.emit("error", None, message)
        return False

    def run(self) -> bool:
        """Stream the job. Returns True only if the controller reported it finished."""
        try:
            import serial
        except ImportError:
            return self._fail("pyserial is missing; run: pip install pyserial")
        try:
            with serial.Serial(self.port, self.baud, timeout=0.2, write_timeout=5) as ser:
                self.ser = ser
                try:
                    self._session()
                    return True
                except Stopped:
                    message = "Stopped by user"
                except Exception as exc:
                    LOG.exception("Job streaming failed")
                    message = str(exc)
                self._lift_pen()
                return self._fail(f"{message}. Check the pen and machine manually.")
        except Exception as exc:  # port cannot be opened, cable unplugged, ...
            LOG.exception("Serial connection failed")
            return self._fail(f"Serial connection failed: {exc}")


def run_send(
    job_path: Path,
    port: str,
    baud: int = 115200,
    events_path: Path | None = None,
    show_monitor: bool = True,
    zero_here: bool = False,
    assume_yes: bool = False,
    stale_seconds: float = 10.0,
) -> bool:
    job = load_job(job_path)
    if job.profile.simulation:
        raise ValueError(
            "This job uses a simulation profile and must not be sent to hardware. "
            "Convert the image again with --profile <real machine profile>."
        )
    lines = job_lines(job)  # validate everything before touching the machine
    events_path = events_path or job_path.with_suffix(".events.jsonl")
    if not assume_yes:
        profile = job.profile
        print(
            f"About to MOVE THE MACHINE: profile '{profile.name}', "
            f"{profile.width_mm:g} x {profile.height_mm:g} mm, {len(lines)} instructions."
        )
        print("Check: work area clear, pen clear of the paper, power switch / E-stop in reach.")
        if zero_here:
            print("The current pen position will be set as X0 Y0 (bottom-left of the work area).")
        else:
            print("The job assumes X0 Y0 is the bottom-left of the work area (see --zero-here).")
        if input("Type YES to start: ").strip() != "YES":
            raise ValueError("Cancelled; nothing was sent")
    stop = threading.Event()
    log = EventLog(events_path, job.job_id, echo=not show_monitor)
    sender = GrblSender(job, port, baud, log, stop, zero_here)
    result: list[bool] = []
    worker = threading.Thread(target=lambda: result.append(sender.run()), daemon=True)
    worker.start()
    try:
        if show_monitor:
            from .adapters import JsonlSource
            from .gui import run_monitor

            run_monitor(job_path, JsonlSource(events_path, False), stale_seconds)
        else:
            while worker.is_alive():
                worker.join(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        if worker.is_alive():
            print("\nStopping: letting queued moves finish and lifting the pen…")
        stop.set()
        worker.join(90)
        log.close()
    if sender.error:
        print(f"\nJob did not complete: {sender.error}")
    return bool(result and result[0])