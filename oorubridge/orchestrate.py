"""
Scheduled jobs around the analytics pipeline. Plain functions, so they run the same from Airflow
(dags/oorubridge_analytics.py), from cron, or by hand:

    python -m oorubridge.orchestrate run            # incremental load, then freshness check, then lake clean-up
    python -m oorubridge.orchestrate run --full     # rebuild the warehouse from scratch
    python -m oorubridge.orchestrate freshness      # only check that the warehouse is up to date
    python -m oorubridge.orchestrate prune          # only delete old lake files

    load        pipeline.run(): extract -> Parquet -> upsert -> quality checks (all or nothing)
    freshness   the last successful run is recent, and the warehouse is not missing changes the shop already has
                (orders whose latest event is older than the watermark lag but newer than what was loaded)
    prune       raw Parquet from runs older than LAKE_KEEP_DAYS is deleted; the newest full run's files are always
                kept, so the warehouse can be rebuilt from the lake

Exit status is non-zero on any failure, so cron, Airflow or a CI job can alert on it.
"""
import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb

from oorubridge import db, pipeline

MAX_AGE = timedelta(hours=float(os.getenv("OORU_MAX_STALENESS_HOURS", "2")))
LAKE_KEEP_DAYS = int(os.getenv("OORU_LAKE_KEEP_DAYS", "14"))


class StaleWarehouse(Exception):
    pass


def load(full: bool = False, warehouse: Path = None, lake: Path = None, now: datetime = None) -> dict:
    return pipeline.run(full=full, warehouse=warehouse, lake=lake, now=now)


def freshness(warehouse: Path = None, max_age: timedelta = MAX_AGE, now: datetime = None) -> dict:
    """Raise StaleWarehouse if the last run is too old or the shop has changes the warehouse should already have."""
    now = now or datetime.now(timezone.utc)
    path = Path(warehouse or pipeline.WAREHOUSE)
    if not path.exists():
        raise StaleWarehouse(f"no warehouse at {path}: run the pipeline with --full")
    with duckdb.connect(str(path), read_only=True) as wh:
        row = wh.execute("SELECT run_id, epoch(finished_at), epoch(watermark) FROM ops_runs "
                         "ORDER BY finished_at DESC LIMIT 1").fetchone()
    if row is None:
        raise StaleWarehouse("the warehouse has no successful runs")
    run_id, finished, watermark = row[0], *(datetime.fromtimestamp(s, timezone.utc) for s in row[1:])
    age = now - finished
    # Changes newer than the watermark are expected to wait for the next run, but only up to max_age.
    with db.connect() as con:
        missed = con.execute("""SELECT count(DISTINCT order_id) AS n FROM shop.shipment_events
                                 WHERE happened_at > %s AND happened_at <= %s""",
                             (watermark, now - max_age)).fetchone()["n"]
    problems = []
    if age > max_age:
        problems.append(f"last successful run {run_id} finished {age.total_seconds() / 3600:.1f} h ago "
                        f"(limit {max_age.total_seconds() / 3600:g} h)")
    if missed:
        problems.append(f"{missed} orders changed in the shop more than {max_age} ago are not in the warehouse")
    if problems:
        raise StaleWarehouse("; ".join(problems))
    return {"last_run": run_id, "age_minutes": round(age.total_seconds() / 60, 1), "watermark": watermark.isoformat()}


def run_time(run_dir: Path) -> datetime | None:
    """run=20261205T002621-391959 -> 2026-12-05 00:26:21 UTC"""
    try:
        return datetime.strptime(run_dir.name.split("=", 1)[1][:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
    except (IndexError, ValueError):
        return None


def prune(lake: Path = None, warehouse: Path = None, keep_days: int = LAKE_KEEP_DAYS, now: datetime = None) -> dict:
    """Delete raw run folders older than keep_days, except the newest full run's."""
    now = now or datetime.now(timezone.utc)
    raw = Path(lake or pipeline.LAKE) / "raw"
    keep = set()
    path = Path(warehouse or pipeline.WAREHOUSE)
    if path.exists():
        with duckdb.connect(str(path), read_only=True) as wh:
            full = wh.execute("SELECT run_id FROM ops_runs WHERE mode = 'full' "
                              "ORDER BY finished_at DESC LIMIT 1").fetchone()
        if full:
            keep.add(f"run={full[0]}")
    removed = []
    for run_dir in sorted(raw.glob("run=*")) if raw.exists() else []:
        when = run_time(run_dir)
        if when and now - when > timedelta(days=keep_days) and run_dir.name not in keep:
            shutil.rmtree(run_dir)
            removed.append(run_dir.name)
    left = len(list(raw.glob("run=*"))) if raw.exists() else 0
    return {"removed": len(removed), "kept": left}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job", choices=["run", "freshness", "prune"])
    ap.add_argument("--full", action="store_true", help="with run: rebuild the warehouse from scratch")
    args = ap.parse_args(argv)
    out = {}
    try:
        if args.job == "run":
            out["load"] = load(full=args.full)
        if args.job in ("run", "freshness"):
            out["freshness"] = freshness()
        if args.job in ("run", "prune"):
            out["prune"] = prune()
    except (pipeline.QualityError, StaleWarehouse) as e:
        out["error"] = f"{type(e).__name__}: {e}"
        print(json.dumps(out, indent=2, default=str))
        return 1
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
