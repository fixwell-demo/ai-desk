"""Geometry of the report page's charts, in the units of their SVG viewBox."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ai_desk.evals.metrics import Proportion

# Both charts are this wide and scale with their container.
VIEW_WIDTH = 320

PLOT_LEFT = 2
# What is left of the width holds the values, clear of a whisker that reaches 100%.
PLOT_RIGHT = 262
_BAR_HEIGHT = 16
_ROW_HEIGHT = 46

HEAT_LEVELS = 5
_ROW_HEADER = 72
_HEADER_HEIGHT = 42
_CELL_WIDTH = 62
_CELL_HEIGHT = 44
# The surface showing between neighbouring cells.
_GAP = 2


@dataclass(frozen=True)
class Bar:
    label_y: float
    bar_y: float
    width: float
    path: str
    low_x: float | None
    high_x: float | None
    baseline_x: float | None


@dataclass(frozen=True)
class BarChart:
    bars: list[Bar]
    height: float
    axis_y: float
    # Position and value of each gridline.
    ticks: list[tuple[float, int]]
    plot_left: float = PLOT_LEFT
    plot_right: float = PLOT_RIGHT
    bar_height: float = _BAR_HEIGHT


@dataclass(frozen=True)
class Cell:
    expected: str
    answered: str
    count: int
    level: int
    x: float
    y: float


@dataclass(frozen=True)
class Matrix:
    cells: list[Cell]
    height: float
    cell_width: float = _CELL_WIDTH - _GAP
    cell_height: float = _CELL_HEIGHT - _GAP
    row_header: float = _ROW_HEADER
    header_height: float = _HEADER_HEIGHT


def scale(value: float) -> float:
    """Where a share between 0 and 1 sits on the horizontal axis."""
    return round(PLOT_LEFT + min(max(value, 0.0), 1.0) * (PLOT_RIGHT - PLOT_LEFT), 2)


def bar_path(x: float, y: float, width: float, height: float, radius: float = 4) -> str:
    """A bar square at its baseline and rounded at its data end."""
    if width <= 0:
        return ""
    r = min(radius, width)
    end = round(x + width, 2)
    inner = round(end - r, 2)
    bottom = y + height
    return (
        f"M{x:g} {y:g}H{inner:g}Q{end:g} {y:g} {end:g} {y + r:g}V{bottom - r:g}"
        f"Q{end:g} {bottom:g} {inner:g} {bottom:g}H{x:g}Z"
    )


def accuracy_chart(rows: Sequence[tuple[Proportion, float | None]]) -> BarChart:
    """One bar per row of accuracy and majority baseline: its label above it."""

    def optional(value: float | None) -> float | None:
        return None if value is None else scale(value)

    bars: list[Bar] = []
    for index, (got, baseline) in enumerate(rows):
        top = index * _ROW_HEIGHT
        bar_y = top + 21
        width = 0.0 if got.value is None else round(scale(got.value) - PLOT_LEFT, 2)
        bars.append(
            Bar(
                label_y=top + 13,
                bar_y=bar_y,
                width=width,
                path=bar_path(PLOT_LEFT, bar_y, width, _BAR_HEIGHT),
                low_x=optional(got.low),
                high_x=optional(got.high),
                baseline_x=optional(baseline),
            )
        )
    axis_y = len(rows) * _ROW_HEIGHT + 2
    ticks = [(scale(share / 100), share) for share in (0, 25, 50, 75, 100)]
    return BarChart(bars=bars, height=axis_y + 20, axis_y=axis_y, ticks=ticks)


def heat_level(count: int, maximum: int) -> int:
    """0 for an empty cell, else 1 to HEAT_LEVELS in step with the count."""
    return 0 if count <= 0 else math.ceil(count * HEAT_LEVELS / maximum)


def confusion_matrix(
    confusion: Mapping[str, Mapping[str, int]], rows: Sequence[str], columns: Sequence[str]
) -> Matrix:
    """Expected answers in rows, given ones in columns, row by row."""
    counts = {(e, a): confusion.get(e, {}).get(a, 0) for e in rows for a in columns}
    maximum = max(counts.values(), default=0)
    cells = [
        Cell(
            expected=expected,
            answered=answered,
            count=counts[expected, answered],
            level=heat_level(counts[expected, answered], maximum),
            x=_ROW_HEADER + column * _CELL_WIDTH,
            y=_HEADER_HEIGHT + row * _CELL_HEIGHT,
        )
        for row, expected in enumerate(rows)
        for column, answered in enumerate(columns)
    ]
    return Matrix(cells=cells, height=_HEADER_HEIGHT + len(rows) * _CELL_HEIGHT)
