"""Tkinter execution monitor. All Tk access stays on the main thread."""

from __future__ import annotations

import logging
import queue
import threading
import time
import math
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path

from .adapters import EventSource
from .gcode import load_job
from .progress import Monitor
from .playback import PlaybackSource, Timeline

LOG = logging.getLogger(__name__)


class MonitorWindow:
    def __init__(
        self,
        root,
        job_path: Path,
        source: EventSource,
        stale_seconds: float = 5,
        on_new_image: Callable[[], None] | None = None,
    ):
        import tkinter as tk
        from tkinter import ttk

        self.root, self.source = root, source
        self.on_new_image = on_new_image
        self.model: Monitor | None = None
        self.stale_seconds = stale_seconds
        self.stop = threading.Event()
        self.messages: queue.Queue = queue.Queue(maxsize=256)
        self.items: list[tuple[int, int]] = []
        self.pending_draw: Iterator | None = None
        self.pending_colors: deque[tuple[int, int]] = deque()
        self.displayed_count = None
        self.redraw_needed = True
        self.playback = isinstance(source, PlaybackSource)
        self.timeline = None
        self.playing = False
        self.last_tick = time.monotonic()
        self.zoom = 1.0
        self.pan = [0., 0.]
        self.drag = None
        self.screen = None
        self.show_travel = tk.BooleanVar(value=True)
        self.show_plan = tk.BooleanVar(value=True)
        self.speed = tk.StringVar(value='8x')
        root.title('XY Plotter Studio')
        root.geometry('1180x780')
        root.minsize(900, 740)
        root.configure(background='#eef1f5')
        style = ttk.Style(root)
        style.theme_use('clam')
        style.configure('TFrame', background='#eef1f5')
        style.configure('Panel.TFrame', background='#ffffff')
        style.configure('TLabel', background='#eef1f5', foreground='#233044', font=('Segoe UI', 10))
        style.configure('Panel.TLabel', background='#ffffff', foreground='#233044')
        style.configure('Muted.TLabel', background='#ffffff', foreground='#65748a', font=('Segoe UI', 9))
        style.configure('TButton', padding=(10, 6), font=('Segoe UI', 10))
        style.configure('Accent.TButton', background='#176e59', foreground='white')
        style.map('Accent.TButton', background=[('active', '#125644'), ('disabled', '#8faea7')])
        style.configure('Horizontal.TProgressbar', background='#187a51', troughcolor='#e4e9ef', bordercolor='#e4e9ef', lightcolor='#187a51', darkcolor='#187a51')
        style.configure('TCheckbutton', background='#eef1f5', font=('Segoe UI', 9))
        frame = self.frame = ttk.Frame(root, padding=16)
        frame.pack(fill='both', expand=True)
        header = ttk.Frame(frame)
        header.pack(fill='x', pady=(0, 12))
        brand = ttk.Frame(header)
        brand.pack(side='left')
        ttk.Label(brand, text='XY Plotter Studio', font=('Segoe UI', 21, 'bold')).pack(anchor='w')
        self.mode = ttk.Label(brand, text=('SIMULATION — OFFLINE PLAYBACK' if self.playback else
            'SIMULATION — MOCK / REPLAY' if source.simulation else 'CONTROLLER EVENT MONITOR — READ ONLY'),
            foreground='#8b571d', font=('Segoe UI', 9, 'bold'))
        self.mode.pack(anchor='w')
        if on_new_image is not None:
            ttk.Button(header, text='Open another file', command=self.new_image).pack(side='right')
        main = ttk.Frame(frame)
        main.pack(fill='both', expand=True)
        workspace = ttk.Frame(main)
        workspace.pack(side='left', fill='both', expand=True, padx=(0, 12))
        toolbar = ttk.Frame(workspace)
        toolbar.pack(fill='x', pady=(0, 7))
        ttk.Label(toolbar, text='WORKSPACE / XY', font=('Segoe UI', 10, 'bold')).pack(side='left')
        for label, cmd in [('Fit', self._fit), ('+', lambda: self._zoom(1.25)), ('−', lambda: self._zoom(.8))]:
            ttk.Button(toolbar, text=label, width=4, command=cmd).pack(side='right', padx=(3, 0))
        ttk.Checkbutton(toolbar, text='Travel', variable=self.show_travel, command=self._layers).pack(side='right', padx=5)
        ttk.Checkbutton(toolbar, text='Plan', variable=self.show_plan, command=self._layers).pack(side='right')
        self.canvas = tk.Canvas(workspace, background='#e2e7ee', highlightthickness=1, highlightbackground='#cbd3de')
        self.canvas.pack(fill='both', expand=True)
        self.workspace_info = ttk.Label(workspace, text='Wheel: zoom  •  Drag: pan  •  Fit: reset view', foreground='#65748a', font=('Segoe UI', 9))
        self.workspace_info.pack(anchor='w', pady=(6, 0))
        legend = ttk.Frame(workspace)
        legend.pack(fill='x', pady=(6, 0))
        for label, color in [('Drawn', '#187a51'), ('Planned', '#a0a9b5'), ('Travel (dashed)', '#687e9a'), ('Pen / position', '#2463c5')]:
            ttk.Label(legend, text='● ' + label, foreground=color, font=('Segoe UI', 9)).pack(side='left', padx=(0, 14))
        panel = ttk.Frame(main, style='Panel.TFrame', padding=16, width=300)
        panel.pack(side='right', fill='y')
        panel.pack_propagate(False)
        def section(text):
            ttk.Label(panel, text=text, style='Muted.TLabel', font=('Segoe UI', 9, 'bold')).pack(anchor='w', pady=(7, 2))
        def value(text, font=('Segoe UI', 11)):
            w = ttk.Label(panel, text=text, style='Panel.TLabel', font=font, wraplength=265)
            w.pack(anchor='w', pady=(0, 3))
            return w
        section('EXECUTION')
        self.status = value('Loading job…', ('Segoe UI', 12, 'bold'))
        self.percent = value('— %', ('Segoe UI', 32, 'bold'))
        self.progress = ttk.Progressbar(panel, maximum=100)
        self.progress.pack(fill='x', pady=(0, 7))
        self.detail = value('Waiting for feedback', ('Segoe UI', 10))
        ttk.Separator(panel).pack(fill='x', pady=7)
        section('PEN POSITION / mm')
        self.coords = value('X  —     Y  —', ('Consolas', 15, 'bold'))
        self.position_note = value('Position unavailable', ('Segoe UI', 9))
        section('PEN STATE')
        self.pen = value('Unknown', ('Segoe UI', 12, 'bold'))
        section('G-CODE')
        self.command = value('—', ('Consolas', 10))
        section('JOB')
        self.job_info = value(job_path.name, ('Segoe UI', 10))
        section('FEEDBACK')
        self.error = value('', ('Segoe UI', 9))
        self.error.configure(wraplength=265)
        if self.playback:
            controls = ttk.Frame(frame)
            controls.pack(fill='x', pady=(12, 0))
            self.play_button = ttk.Button(controls, text='Play', style='Accent.TButton', command=self._toggle_play, state='disabled')
            self.play_button.pack(side='left', padx=(0, 6))
            self.step_button = ttk.Button(controls, text='Step', command=self._step, state='disabled')
            self.step_button.pack(side='left', padx=(0, 6))
            self.reset_button = ttk.Button(controls, text='Reset', command=self._reset, state='disabled')
            self.reset_button.pack(side='left', padx=(0, 12))
            ttk.Label(controls, text='Speed').pack(side='left')
            ttk.Combobox(controls, textvariable=self.speed, values=('1x','2x','4x','8x','16x','32x','64x'), width=5, state='readonly').pack(side='left', padx=6)
            self.time_label = ttk.Label(controls, text='0.0 / 0.0 s (model time)')
            self.time_label.pack(side='right')
            self.scrub = ttk.Scale(controls, from_=0, to=1, command=self._seek)
            self.scrub.pack(side='left', fill='x', expand=True, padx=10)
            self.scrub.state(['disabled'])
            self.updating_scrub = False
        self.canvas.bind('<Configure>', self._resize)
        self.canvas.bind('<MouseWheel>', lambda e: self._zoom(1.15 if e.delta > 0 else 1/1.15, e.x, e.y))
        self.canvas.bind('<Button-4>', lambda e: self._zoom(1.15, e.x, e.y))
        self.canvas.bind('<Button-5>', lambda e: self._zoom(1/1.15, e.x, e.y))
        self.canvas.bind('<ButtonPress-1>', self._drag_start)
        self.canvas.bind('<B1-Motion>', self._drag_move)
        self.canvas.bind('<ButtonRelease-1>', lambda e: setattr(self, 'drag', None))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.worker = threading.Thread(target=self._read, args=(job_path,), daemon=True)
        self.worker.start()
        self.after_id = root.after(40, self._poll)

    def _fit(self):
        self.zoom = 1.0
        self.pan = [0., 0.]
        self.redraw_needed = True

    def _zoom(self, factor, x=None, y=None):
        old = self.zoom
        self.zoom = max(.5, min(20., old * factor))
        cx, cy = self.canvas.winfo_width()/2, self.canvas.winfo_height()/2
        if x is not None:
            ratio = self.zoom / old
            self.pan = [x-cx-(x-cx-self.pan[0])*ratio, y-cy-(y-cy-self.pan[1])*ratio]
        self.redraw_needed = True

    def _drag_start(self, event):
        self.drag = (event.x, event.y)

    def _drag_move(self, event):
        if self.drag is not None:
            self.pan[0] += event.x - self.drag[0]
            self.pan[1] += event.y - self.drag[1]
            self.drag = (event.x, event.y)
            self.redraw_needed = True

    def _layers(self):
        self.redraw_needed = True

    def _toggle_play(self):
        if self.timeline is None:
            return
        if not self.playing and self.timeline.time >= self.timeline.duration:
            self.timeline.seek(0)
        self.playing = not self.playing
        self.last_tick = time.monotonic()
        self._sync_playback()

    def _step(self):
        if self.timeline is None:
            return
        self.playing = False
        self.timeline.seek(self.timeline.ends[min(self.timeline.count + 1, len(self.timeline.ends)-1)])
        self._sync_playback()

    def _reset(self):
        if self.timeline is None:
            return
        self.playing = False
        self.timeline.seek(0)
        self._sync_playback()

    def _seek(self, value):
        if self.timeline is None or self.updating_scrub:
            return
        self.playing = False
        self.timeline.seek(float(value))
        self._sync_playback()

    def _sync_playback(self):
        timeline = self.timeline
        count = timeline.count
        if self.model.state in {'completed', 'error'} or count < (self.model.confirmed or 0):
            self.model = Monitor(timeline.job, True, self.stale_seconds)
        completed = count == len(timeline.job.instructions)
        if completed:
            self.playing = False
        state = 'completed' if completed else 'running' if self.playing else 'paused' if timeline.time else 'ready'
        # Local timeline state, intentionally not treated as physical feedback.
        self.model.confirmed = count
        self.model.state = state
        self.model.position = timeline.position()
        self.model.message = 'Offline feed-based preview; no machine connected.'
        self.play_button.configure(text='Pause' if self.playing else 'Replay' if completed else 'Play')
        self.time_label.configure(text=f'{timeline.time:.1f} / {timeline.duration:.1f} s (model time)')
        self.updating_scrub = True
        self.scrub.set(timeline.time)
        self.updating_scrub = False

    def _tick_playback(self):
        if self.timeline is None:
            return
        now = time.monotonic()
        if self.playing:
            self.timeline.seek(self.timeline.time + (now - self.last_tick) * int(self.speed.get()[:-1]))
            self._sync_playback()
        self.last_tick = now

    def _grid(self, left, top, scale, profile):
        c = self.canvas
        w, h = profile.width_mm, profile.height_mm
        right, bottom = left+w*scale, top+h*scale
        c.create_rectangle(left, top, right, bottom, fill='#ffffff', outline='#99a8bb', tags='grid')
        target = 52 / scale
        power = 10 ** math.floor(math.log10(target))
        spacing = next(v*power for v in (1,2,5,10) if v*power >= target)
        # Only visible grid marks, even when zoomed or panned.
        cw, ch = c.winfo_width(), c.winfo_height()
        for k in range(max(0, math.ceil(-left/scale/spacing)), min(int(w/spacing), math.floor((cw-left)/scale/spacing))+1):
            v = k*spacing
            x = left+v*scale
            c.create_line(x, top, x, bottom, fill='#e7ebf0', tags='grid')
            c.create_text(x, bottom+13, text=f'{v:g}', fill='#68788d', font=('Segoe UI', 8), tags='grid')
        for k in range(max(0, math.ceil((bottom-ch)/scale/spacing)), min(int(h/spacing), math.floor(bottom/scale/spacing))+1):
            v = k*spacing
            y = bottom-v*scale
            c.create_line(left, y, right, y, fill='#e7ebf0', tags='grid')
            c.create_text(left-8, y, text=f'{v:g}', anchor='e', fill='#68788d', font=('Segoe UI', 8), tags='grid')
        m = profile.margin_mm*scale
        if m:
            c.create_rectangle(left+m, top+m, right-m, bottom-m, outline='#c8d3df', dash=(3,4), tags='grid')
        c.create_text(right, bottom+27, text='X / mm', anchor='e', fill='#63758b', font=('Segoe UI', 9), tags='grid')
        c.create_text(left, top-12, text='Y / mm', anchor='w', fill='#63758b', font=('Segoe UI', 9), tags='grid')
        c.create_oval(left-3, bottom-3, left+3, bottom+3, fill='#68788d', outline='', tags='grid')

    def _overlay(self):
        c, model = self.canvas, self.model
        c.delete('overlay')
        if self.screen is None:
            return
        count = model.confirmed
        timeline = self.timeline
        idx = count or 0
        pos = model.position
        pen = 'unknown'
        if timeline is not None:
            pos = timeline.position()
            pen = timeline.pens[idx]
            if idx < len(model.job.instructions):
                item = model.job.instructions[idx]
                if item.kind == 'draw' and item.start is not None and pos is not None:
                    c.create_line(*self.screen(item.start), *self.screen(pos), fill='#187a51', width=2, tags='overlay')
            note = 'Simulated XY (not measured)'
        else:
            note = 'Event XY; may be command endpoint' if pos is not None else 'No reported XY'
            if count is not None:
                pen = self.metadata.pens[idx]
                if pos is None:
                    pos = self.metadata.positions[idx]
                    if pos is not None:
                        note = 'Last confirmed command endpoint'
        if pos is not None:
            x, y = self.screen(pos)
            color = '#2463c5' if pen != 'up' else '#687e9a'
            c.create_oval(x-9,y-9,x+9,y+9,fill='#ffffff',outline=color,width=2,tags='overlay')
            c.create_oval(x-3,y-3,x+3,y+3,fill=color,outline='',tags='overlay')
            c.create_line(x-14,y,x-10,y,fill=color,tags='overlay')
            c.create_line(x+10,y,x+14,y,fill=color,tags='overlay')
            c.create_line(x,y-14,x,y-10,fill=color,tags='overlay')
            c.create_line(x,y+10,x,y+14,fill=color,tags='overlay')
        self.coords.configure(text=f'X {pos.x:7.2f}\nY {pos.y:7.2f}' if pos is not None else 'X  —\nY  —')
        self.position_note.configure(text=note)
        self.pen.configure(text={'unknown':'Unknown','up':'Pen up / travel','down':'Pen down / draw'}[pen] + ('' if timeline else ' (command state)' if pen != 'unknown' else ''))
        if timeline is not None and idx < len(model.job.instructions):
            cmd = f'Next / active  #{idx+1}\n{model.job.instructions[idx].text}'
        elif count:
            cmd = f'Last confirmed  #{idx}\n{model.job.instructions[idx-1].text}'
        else:
            cmd = '—'
        self.command.configure(text=cmd)
        self.percent.configure(text='— %' if count is None else f'{model.fraction:.1%}')
        self.job_info.configure(text=f'{model.job.profile.name}\n{model.job.profile.width_mm:g} × {model.job.profile.height_mm:g} mm\nID {model.job.job_id[:12]}')
        c.tag_raise('overlay')

    def _enqueue(self, kind: str, payload) -> bool:
        while not self.stop.is_set():
            try:
                self.messages.put((kind, payload), timeout=0.05)
                return True
            except queue.Full:
                continue
        return False

    def _read(self, path: Path) -> None:
        try:
            job = load_job(path)
            if not self._enqueue("job", job):
                return
            for event in self.source.events(job, self.stop):
                if not self._enqueue("event", event):
                    return
        except Exception as exc:
            LOG.exception("Job or event reader failed")
            self._enqueue("failure", str(exc))

    def _resize(self, _event=None) -> None:
        self.redraw_needed = True

    def _draw(self) -> Iterator[None]:
        if self.model is None:
            return
        job = self.model.job
        self.canvas.delete("all")
        self.items.clear()
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        scale = min(
            max(1, width - 90) / job.profile.width_mm, max(1, height - 90) / job.profile.height_mm
        )
        scale *= getattr(self, "zoom", 1.0)
        pan = getattr(self, "pan", (0, 0))
        left = (width - job.profile.width_mm * scale) / 2 + pan[0]
        top = (height - job.profile.height_mm * scale) / 2 + pan[1]

        def screen(point):
            return left + point.x * scale, top + (job.profile.height_mm - point.y) * scale

        if hasattr(self, 'screen'):
            self.screen = screen
            self._grid(left, top, scale, job.profile)
        else:
            self.canvas.create_rectangle(left, top, left+job.profile.width_mm*scale,
                                         top+job.profile.height_mm*scale, outline='#bbc3cd')
        for index, item in enumerate(job.instructions):
            if item.start is None or item.end is None:
                yield
                continue
            if item.kind == "draw":
                canvas_id = self.canvas.create_line(
                    *screen(item.start),
                    *screen(item.end),
                    fill=("#187a51" if index < (self.model.confirmed or 0) else "#a0a9b5"),
                    width=2,
                )
                if hasattr(self, "show_plan") and not self.show_plan.get() and index >= (self.model.confirmed or 0):
                    self.canvas.itemconfigure(canvas_id, state="hidden")
                self.items.append((index, canvas_id))
            elif item.kind == "travel" and (not hasattr(self, "show_travel") or self.show_travel.get()):
                self.canvas.create_line(
                    *screen(item.start), *screen(item.end), fill="#c7cdd5", dash=(3, 5)
                )
            yield

    def _render(self) -> None:
        if self.model is None:
            return
        model = self.model
        if self.redraw_needed:
            self.pending_draw = self._draw()
            self.pending_colors.clear()
            self.redraw_needed = False
        if self.pending_draw is not None:
            for _ in range(300):
                try:
                    next(self.pending_draw)
                except StopIteration:
                    self.pending_draw = None
                    break
        count = model.confirmed
        if count != self.displayed_count:
            low, high = sorted((self.displayed_count or 0, count or 0))
            self.pending_colors.extend(item for item in self.items if low <= item[0] < high)
            self.displayed_count = count
        for _ in range(min(300, len(self.pending_colors))):
            index, canvas_id = self.pending_colors.popleft()
            self.canvas.itemconfigure(
                canvas_id, fill=("#187a51" if index < (count or 0) else "#a0a9b5")
            )
            if hasattr(self, "show_plan"):
                self.canvas.itemconfigure(canvas_id, state="normal" if index < (count or 0) or self.show_plan.get() else "hidden")
        state = model.state.upper()
        if model.fraction == 1 and model.state not in {"completed", "error", "disconnected"}:
            state += " — awaiting explicit job completion"
        self.status.configure(text=state if hasattr(self, "screen") else f"{state} / job {model.job.job_id[:12]}")
        self.progress["value"] = (model.fraction or 0) * 100
        text = (
            "Executed instructions: unknown"
            if count is None
            else f"Executed instructions: {count}/{len(model.job.instructions)} "
            f"({model.fraction:.1%})"
        )
        if model.position is not None:
            text += f" • Reported position: ({model.position.x:.3f}, {model.position.y:.3f}) mm"
        if hasattr(self, "screen"):
            draws = self.metadata.draws[count or 0]
            text = ("Instructions: unknown" if count is None else f"Instructions: {count:,} / {len(model.job.instructions):,}")
            text += f"\nDraw segments: {draws:,} / {self.metadata.draws[-1]:,}" if count is not None else "\nDraw segments: unknown"
        self.detail.configure(text=text)
        self.error.configure(text=model.message[:240] + ('…' if len(model.message) > 240 else '') if hasattr(self, 'screen') else model.message)
        if hasattr(self, "screen"):
            self._overlay()

    def _poll(self) -> None:
        # Bound work per tick so a busy event producer cannot starve the Tk loop.
        for _ in range(100):
            try:
                kind, payload = self.messages.get_nowait()
            except queue.Empty:
                break
            try:
                if kind == "job":
                    self.model = Monitor(payload, self.source.simulation, self.stale_seconds)
                    self.redraw_needed = True
                    if hasattr(self, "playback"):
                        self.metadata = Timeline(payload)
                        if self.playback:
                            self.timeline = self.metadata
                            self.scrub.configure(to=self.timeline.duration)
                            self.scrub.state(["!disabled"])
                            for button in (self.play_button, self.step_button, self.reset_button):
                                button.configure(state="normal")
                            self._sync_playback()
                elif kind == "event" and self.model is not None:
                    self.model.apply(payload)
                elif kind == "failure":
                    raise ValueError(payload)
            except (ValueError, TypeError, AttributeError) as exc:
                LOG.error("Monitor rejected input: %s", exc)
                if self.model is not None:
                    self.model.disconnect(f"Invalid/unavailable feedback: {exc}")
                    self.model.message = f"Invalid/unavailable feedback: {exc}"
                else:
                    self.error.configure(text=f"Cannot load monitor: {exc}")
                self.stop.set()
                break
        if getattr(self, "playback", False):
            self._tick_playback()
        elif self.model is not None:
            self.model.check_stale()
        self._render()
        if not self.stop.is_set():
            self.after_id = self.root.after(40, self._poll)

    def new_image(self) -> None:
        """Stop this monitor and return to the image chooser in the same window."""
        from tkinter import messagebox

        model = self.model
        if (
            model is not None
            and not self.source.simulation
            and model.state in {"running", "paused"}
            and not messagebox.askyesno(
                "Chọn ảnh khác",
                "Job đang chạy. Thoát khỏi giám sát và chọn ảnh khác?",
                parent=self.root,
            )
        ):
            return
        self.stop.set()
        self.root.after_cancel(self.after_id)
        self.frame.destroy()
        if self.on_new_image is not None:
            self.on_new_image()

    def close(self) -> None:
        self.stop.set()
        self.root.after_cancel(self.after_id)
        self.root.destroy()


def run_monitor(job_path: Path, source: EventSource, stale_seconds: float = 5) -> None:
    try:
        import tkinter as tk
    except ImportError as exc:
        raise ValueError(
            "Tkinter is missing. On Linux install your Python distribution's Tk package"
        ) from exc
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise ValueError(f"Cannot open the GUI display: {exc}") from exc
    MonitorWindow(root, job_path, source, stale_seconds)
    root.mainloop()
