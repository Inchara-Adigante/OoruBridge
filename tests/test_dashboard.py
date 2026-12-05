"""The dashboard renders from the warehouse without errors, and its numbers match the warehouse."""
from datetime import date
from pathlib import Path

import duckdb
import pytest
from streamlit.testing.v1 import AppTest

from oorubridge import db, pipeline, simulate

APP = str(Path(__file__).resolve().parents[1] / "dashboard" / "app.py")


@pytest.fixture(scope="module")
def warehouse(client, tmp_path_factory, monkeypatch_module):
    with db.connect() as con:
        simulate.generate(con, start=date(2026, 8, 20), days=100, seed=31, customers=300)
    path = tmp_path_factory.mktemp("wh") / "w.duckdb"
    pipeline.run(full=True, warehouse=path, lake=path.parent / "lake")
    monkeypatch_module.setenv("OORU_WAREHOUSE", str(path))
    return path


@pytest.fixture(scope="module")
def monkeypatch_module():
    mp = pytest.MonkeyPatch()
    yield mp
    mp.undo()


def test_dashboard_renders_every_section(warehouse):
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert [s.value for s in at.subheader] == ["Revenue by week", "What sells where", "Festival demand",
                                               "Delivery promise", "Shops (delivered orders)", "Pipeline health"]
    with duckdb.connect(str(warehouse), read_only=True) as con:
        orders = con.execute("SELECT count(*) FROM fact_orders WHERE status <> 'cancelled'").fetchone()[0]
    assert at.metric[1].label == "Orders" and at.metric[1].value == f"{orders:,}"


def test_city_filter_narrows_the_numbers(warehouse):
    at = AppTest.from_file(APP, default_timeout=60).run()
    everyone = int(at.metric[1].value.replace(",", ""))
    at.multiselect[0].set_value(["Denver"]).run()
    assert not at.exception
    with duckdb.connect(str(warehouse), read_only=True) as con:
        denver = con.execute("SELECT count(*) FROM fact_orders WHERE status <> 'cancelled' AND city = 'Denver'").fetchone()[0]
    assert int(at.metric[1].value.replace(",", "")) == denver < everyone


def test_missing_warehouse_explains_what_to_do(tmp_path, monkeypatch):
    monkeypatch.setenv("OORU_WAREHOUSE", str(tmp_path / "missing.duckdb"))
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception and "python -m oorubridge.pipeline --full" in at.warning[0].value
