"""Offline, feed-based visualization. Never communicates with a controller."""
from __future__ import annotations

from bisect import bisect_right
from math import hypot

from .gcode import Job
from .geometry import Point


class PlaybackSource:
    """Marker for a local timeline managed by Tk, not a controller event reader."""
    simulation = True

    def events(self, job, stop):
        return iter(())


class Timeline:
    def __init__(self, job: Job):
        self.job = job
        self.ends = [0.0]
        self.positions = [None]
        self.pens = ['unknown']
        self.draws = [0]
        for i, item in enumerate(job.instructions):
            duration = 0.12  # illustrative setup / pen transition
            if item.start is not None and item.end is not None:
                feed = (job.profile.draw_feed_mm_min if item.kind == 'draw'
                        else job.profile.travel_feed_mm_min)
                duration = max(0.001, 60 * hypot(item.end.x - item.start.x,
                                                  item.end.y - item.start.y) / feed)
            elif item.text.startswith('G4 P'):
                duration = max(0.001, float(item.text.split()[1][1:]))
            self.ends.append(self.ends[-1] + duration)
            self.positions.append(item.end if item.end is not None else self.positions[-1])
            pen = self.pens[-1]
            if item.kind in {'pen_up', 'pen_down'}:
                # Multi-command transitions are only considered complete at the last command.
                if i + 1 == len(job.instructions) or job.instructions[i + 1].kind != item.kind:
                    pen = 'up' if item.kind == 'pen_up' else 'down'
            self.pens.append(pen)
            self.draws.append(self.draws[-1] + (item.kind == 'draw'))
        self.time = 0.0

    @property
    def duration(self):
        return self.ends[-1]

    @property
    def count(self):
        return min(len(self.job.instructions), bisect_right(self.ends, self.time) - 1)

    def seek(self, seconds):
        self.time = min(self.duration, max(0.0, seconds))

    def position(self):
        index = self.count
        if index == len(self.job.instructions):
            return self.positions[index]
        item = self.job.instructions[index]
        if item.start is None or item.end is None:
            return None if item.end is not None else self.positions[index]
        f = (self.time - self.ends[index]) / (self.ends[index + 1] - self.ends[index])
        return Point(item.start.x + f * (item.end.x - item.start.x),
                     item.start.y + f * (item.end.y - item.start.y))
