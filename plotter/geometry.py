"""Pixel boundaries and smoothed machine-space polylines."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class Point:
    x: float
    y: float


Stroke = tuple[Point, ...]


def _perp_distance(point: Point, start: Point, end: Point) -> float:
    dx = end.x - start.x
    dy = end.y - start.y
    length_sq = dx * dx + dy * dy
    if length_sq == 0.0:
        return math.hypot(point.x - start.x, point.y - start.y)
    t = max(0.0, min(1.0, ((point.x - start.x) * dx + (point.y - start.y) * dy) / length_sq))
    proj_x = start.x + t * dx
    proj_y = start.y + t * dy
    return math.hypot(point.x - proj_x, point.y - proj_y)


def _rdp(points: list[Point], epsilon: float) -> list[Point]:
    if len(points) <= 2:
        return points
    max_dist = -1.0
    index = 0
    start, end = points[0], points[-1]
    for i in range(1, len(points) - 1):
        dist = _perp_distance(points[i], start, end)
        if dist > max_dist:
            max_dist = dist
            index = i
    if max_dist > epsilon:
        left = _rdp(points[: index + 1], epsilon)
        right = _rdp(points[index:], epsilon)
        return left[:-1] + right
    return [start, end]


def simplify_stroke(stroke: Stroke, tolerance_mm: float = 0.08) -> Stroke:
    if len(stroke) <= 3 or tolerance_mm <= 0.0:
        return stroke
    closed = stroke[0] == stroke[-1]
    pts = list(stroke[:-1] if closed else stroke)
    if len(pts) <= 2:
        return stroke
    if closed:
        anchor_a = 0
        anchor_b = max(
            range(1, len(pts)),
            key=lambda i: math.hypot(pts[i].x - pts[0].x, pts[i].y - pts[0].y),
        )
        half1 = _rdp(pts[anchor_a : anchor_b + 1], tolerance_mm)
        half2 = _rdp(pts[anchor_b:] + pts[: anchor_a + 1], tolerance_mm)
        simplified = half1[:-1] + half2[:-1]
        if len(simplified) >= 3:
            simplified.append(simplified[0])
            return tuple(simplified)
        return stroke
    simplified = _rdp(pts, tolerance_mm)
    return tuple(simplified) if len(simplified) >= 2 else stroke


def _sort_strokes_nearest(strokes: list[Stroke]) -> list[Stroke]:
    if len(strokes) <= 1:
        return strokes
    remaining = list(strokes)
    ordered: list[Stroke] = []
    cur = Point(0.0, 0.0)
    while remaining:
        best_idx = min(
            range(len(remaining)),
            key=lambda i: math.hypot(remaining[i][0].x - cur.x, remaining[i][0].y - cur.y),
        )
        chosen = remaining.pop(best_idx)
        ordered.append(chosen)
        cur = chosen[-1]
    return ordered


def boundaries(mask: list[list[bool]]) -> tuple[Stroke, ...]:
    if not mask or not mask[0] or any(len(row) != len(mask[0]) for row in mask):
        raise ValueError("Expected a nonempty rectangular pixel mask")
    height, width = len(mask), len(mask[0])
    outgoing: dict[tuple[int, int], set[tuple[int, int]]] = defaultdict(set)

    def dark(x: int, y: int) -> bool:
        return 0 <= x < width and 0 <= y < height and mask[y][x]

    for y, row in enumerate(mask):
        for x, pixel in enumerate(row):
            if not pixel:
                continue
            if not dark(x, y - 1):
                outgoing[x, y].add((x + 1, y))
            if not dark(x + 1, y):
                outgoing[x + 1, y].add((x + 1, y + 1))
            if not dark(x, y + 1):
                outgoing[x + 1, y + 1].add((x, y + 1))
            if not dark(x - 1, y):
                outgoing[x, y + 1].add((x, y))

    directions = {(1, 0): 0, (0, 1): 1, (-1, 0): 2, (0, -1): 3}
    strokes = []
    for start in sorted(outgoing):
        while outgoing.get(start):
            current = start
            vertices = [start]
            direction = None
            while True:
                candidates = outgoing[current]
                if direction is None:
                    end = min(candidates)
                else:

                    def rank(p: tuple[int, int], vertex=current, incoming=direction) -> int:
                        turn = (directions[p[0] - vertex[0], p[1] - vertex[1]] - incoming) % 4
                        return {1: 0, 0: 1, 3: 2, 2: 3}[turn]

                    end = min(candidates, key=rank)
                candidates.remove(end)
                direction = directions[end[0] - current[0], end[1] - current[1]]
                vertices.append(end)
                current = end
                if current == start:
                    break
            reduced = []
            for index, vertex in enumerate(vertices[:-1]):
                previous = vertices[index - 1] if index else vertices[-2]
                following = vertices[index + 1]
                if (vertex[0] - previous[0]) * (following[1] - vertex[1]) != (
                    vertex[1] - previous[1]
                ) * (following[0] - vertex[0]):
                    reduced.append(Point(*vertex))
            strokes.append(tuple(reduced + [reduced[0]]))
    if not strokes:
        raise ValueError("No dark boundaries found; adjust the threshold or use another image")
    return tuple(strokes)


def fit_image(
    strokes: tuple[Stroke, ...],
    width: int,
    height: int,
    work_width: float,
    work_height: float,
    margin: float,
    smooth_tolerance_mm: float = 0.08,
) -> tuple[Stroke, ...]:
    if (
        width <= 0
        or height <= 0
        or not all(math.isfinite(v) for v in (work_width, work_height, margin))
    ):
        raise ValueError("Invalid image or work-area dimensions")
    if margin < 0 or 2 * margin >= min(work_width, work_height):
        raise ValueError("Margin must leave a positive drawing area")
    scale = min((work_width - 2 * margin) / width, (work_height - 2 * margin) / height)
    left, bottom = (work_width - width * scale) / 2, (work_height - height * scale) / 2
    fitted: list[Stroke] = []
    for stroke in strokes:
        mapped = tuple(
            Point(round(left + p.x * scale, 3), round(bottom + (height - p.y) * scale, 3))
            for p in stroke
        )
        smoothed = simplify_stroke(mapped, smooth_tolerance_mm)
        rounded = tuple(Point(round(p.x, 3), round(p.y, 3)) for p in smoothed)
        fitted.append(rounded if len(rounded) >= 2 else mapped)
    ordered = _sort_strokes_nearest(fitted)
    return tuple(ordered)
