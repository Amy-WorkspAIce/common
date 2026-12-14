"""Charts: every kind draws, and what wouldn't be readable is refused with advice."""

import pytest

from amy_common import charts
from amy_common.charts import ChartError

PNG = b"\x89PNG"


@pytest.mark.parametrize("kind", charts.KINDS)
def test_every_kind_draws(kind):
    series = [{"name": "Sales", "values": [3, "1,200", "40%"]}]
    if kind not in ("pie", "scatter"):
        series.append({"name": "Costs", "values": [1, 2, 3]})
    png = charts.render(kind, ["Q1", "Q2", "Q3"], series, title="Quarter")
    assert png.startswith(PNG)


def test_refusals_explain_themselves():
    one = [{"values": [1, 2]}]
    with pytest.raises(ChartError, match="Unknown chart type"):
        charts.render("donut", [], one)
    with pytest.raises(ChartError, match="at least one series"):
        charts.render("bar", [], [])
    with pytest.raises(ChartError, match="one label per value"):
        charts.render("bar", ["a"], one)
    with pytest.raises(ChartError, match="isn't a number"):
        charts.render("bar", [], [{"values": ["lots"]}])
    with pytest.raises(ChartError, match="at most 8"):
        charts.render("line", [], [{"values": [1]} for _ in range(9)])
    with pytest.raises(ChartError, match="negative"):
        charts.render("pie", [], [{"values": [1, -1]}])
    with pytest.raises(ChartError, match="one series"):
        charts.render("pie", [], [{"values": [1]}, {"values": [2]}])


def test_message_card():
    assert charts.render_message("No numbers in that range").startswith(PNG)
