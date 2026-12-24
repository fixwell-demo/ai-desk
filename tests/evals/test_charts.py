import pytest

from ai_desk.evals.charts import (
    PLOT_LEFT,
    PLOT_RIGHT,
    VIEW_WIDTH,
    accuracy_chart,
    bar_path,
    confusion_matrix,
    heat_level,
)
from ai_desk.evals.metrics import Proportion, proportion

SPAN = PLOT_RIGHT - PLOT_LEFT


def _value(value: float, low: float, high: float) -> Proportion:
    return Proportion(correct=0, n=10, cases=10, value=value, low=low, high=high)


@pytest.mark.parametrize("value", [0.0, 0.25, 0.5, 0.977, 1.0])
def test_bar_length_is_proportional(value: float) -> None:
    [bar] = accuracy_chart([(_value(value, 0.0, 1.0), 0.5)]).bars

    assert bar.width == pytest.approx(value * SPAN, abs=0.01)


def test_whisker_and_baseline_are_on_the_same_scale() -> None:
    [bar] = accuracy_chart([(_value(0.8, 0.6, 0.9), 0.25)]).bars

    assert bar.low_x == pytest.approx(PLOT_LEFT + 0.6 * SPAN, abs=0.01)
    assert bar.high_x == pytest.approx(PLOT_LEFT + 0.9 * SPAN, abs=0.01)
    assert bar.baseline_x == pytest.approx(PLOT_LEFT + 0.25 * SPAN, abs=0.01)


@pytest.mark.parametrize("value", [0.0, 1.0])
def test_extremes_stay_inside_the_plot(value: float) -> None:
    chart = accuracy_chart([(_value(value, value, value), value)])
    [bar] = chart.bars

    assert bar.width >= 0
    for x in (bar.low_x, bar.high_x, bar.baseline_x):
        assert x is not None and PLOT_LEFT <= x <= PLOT_RIGHT
    assert PLOT_LEFT + bar.width <= PLOT_RIGHT < VIEW_WIDTH


def test_bar_path() -> None:
    assert bar_path(1, 2, 0, 16) == ""
    # The radius shrinks with the bar instead of running back past the baseline.
    narrow = bar_path(1, 2, 2, 16)
    assert narrow.startswith("M1 2H1")
    assert bar_path(1, 2, 100, 16) == "M1 2H97Q101 2 101 6V14Q101 18 97 18H1Z"


def test_rows_do_not_overlap() -> None:
    chart = accuracy_chart([(proportion([("a", True), ("b", False)]), 0.5)] * 4)

    tops = [bar.label_y for bar in chart.bars]
    assert all(b - a >= 40 for a, b in zip(tops, tops[1:], strict=False))
    assert chart.bars[-1].bar_y + chart.bar_height < chart.axis_y < chart.height


def test_no_measurement_draws_no_mark() -> None:
    [bar] = accuracy_chart([(proportion([]), None)]).bars

    assert (bar.width, bar.path, bar.low_x, bar.high_x, bar.baseline_x) == (
        0,
        "",
        None,
        None,
        None,
    )


def test_heat_level_is_monotonic() -> None:
    levels = [heat_level(count, 23) for count in range(24)]

    assert levels == sorted(levels)
    assert (levels[0], levels[1], levels[-1]) == (0, 1, 5)


def test_matrix_handles_empty_rows_and_an_empty_matrix() -> None:
    rows: tuple[str, ...] = ("emergency", "urgent", "routine")
    columns = (*rows, "no_answer")
    confusion: dict[str, dict[str, int]] = {e: dict.fromkeys(columns, 0) for e in rows}

    empty = confusion_matrix(confusion, rows, columns)
    confusion["routine"]["urgent"] = 4
    some = confusion_matrix(confusion, rows, columns)

    assert [cell.level for cell in empty.cells] == [0] * 12
    assert [cell.count for cell in some.cells] == [0] * 9 + [4, 0, 0]
    assert some.cells[9].level == 5
    for cell in some.cells:
        assert cell.x + some.cell_width <= VIEW_WIDTH
        assert cell.y + some.cell_height <= some.height
    # A column is wide enough to be tapped.
    assert some.cell_width >= 44
