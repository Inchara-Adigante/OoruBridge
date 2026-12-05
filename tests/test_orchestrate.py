"""Scheduled jobs: freshness alerts, lake clean-up, and the command-line runner's exit status."""
from datetime import date, datetime, timedelta, timezone

import pytest

from oorubridge import db, orchestrate, pipeline, simulate


@pytest.fixture(scope="module")
def history(client):
    with db.connect() as con:
        simulate.generate(con, start=date(2026, 5, 1), days=60, seed=41, customers=150)
    return True


@pytest.fixture
def paths(history, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "WAREHOUSE", tmp_path / "w.duckdb")
    monkeypatch.setattr(pipeline, "LAKE", tmp_path / "lake")
    return tmp_path


def test_fresh_right_after_a_run_and_stale_hours_later(paths):
    run = orchestrate.load(full=True, now=datetime.now(timezone.utc) + timedelta(minutes=10))
    ok = orchestrate.freshness()
    assert ok["last_run"] == run["run_id"] and ok["age_minutes"] < 1
    with pytest.raises(orchestrate.StaleWarehouse, match="finished 3.0 h ago"):
        orchestrate.freshness(now=datetime.now(timezone.utc) + timedelta(hours=3))


def test_changes_the_warehouse_should_already_have_are_reported(paths):
    orchestrate.load(full=True, now=datetime(2026, 6, 1, tzinfo=timezone.utc))      # watermark stuck in June
    with pytest.raises(orchestrate.StaleWarehouse, match="orders changed in the shop .* not in the warehouse"):
        orchestrate.freshness()


def test_missing_warehouse_is_stale(paths):
    with pytest.raises(orchestrate.StaleWarehouse, match="no warehouse"):
        orchestrate.freshness()


def test_prune_deletes_old_runs_but_keeps_the_latest_full_run(paths):
    orchestrate.load(full=True, now=datetime.now(timezone.utc) + timedelta(minutes=10))
    raw = paths / "lake" / "raw"
    full_run = next(raw.glob("run=*")).name
    for stamp in ("20260101T000000-aaaaaa", "20260102T000000-bbbbbb"):
        (raw / f"run={stamp}" / "orders").mkdir(parents=True)
    (raw / "not-a-run").mkdir()
    later = orchestrate.run_time(raw / full_run) + timedelta(days=30)     # even the full run is old by then
    out = orchestrate.prune(keep_days=14, now=later)
    assert out == {"removed": 2, "kept": 1}
    assert [d.name for d in raw.glob("run=*")] == [full_run] and (raw / "not-a-run").exists()


def test_command_line_exit_status(paths, capsys):
    assert orchestrate.main(["freshness"]) == 1                      # nothing loaded yet
    assert "StaleWarehouse" in capsys.readouterr().out
    assert orchestrate.main(["run", "--full"]) == 0
    assert '"checks_passed": 9' in capsys.readouterr().out
