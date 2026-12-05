"""
Airflow DAG for the OoruBridge analytics pipeline.

    hourly       load (incremental) -> freshness check -> lake clean-up
    Sunday 02:00 the same with a full rebuild, which also re-reads anything the incremental runs could have missed

The work itself lives in oorubridge.orchestrate, so this file only wires it to a schedule. One run at a time
(max_active_runs=1): each load starts from the previous run's watermark. Loads retry with backoff; a failed quality
check doesn't move the watermark, so a retry picks up exactly the same changes.

Point AIRFLOW__CORE__DAGS_FOLDER at this folder (or copy the file) and make the oorubridge package importable;
DATABASE_URL, OORU_WAREHOUSE and OORU_LAKE are read from the worker's environment.
"""
from datetime import datetime, timedelta

from airflow.decorators import dag, task
from airflow.models.param import Param

DEFAULTS = {
    "owner": "oorubridge-data",
    "retries": 2,
    "retry_delay": timedelta(minutes=2),
    "retry_exponential_backoff": True,
    "max_retry_delay": timedelta(minutes=15),
    "execution_timeout": timedelta(minutes=20),
}


def build(dag_id: str, schedule: str, full: bool, doc: str):
    @dag(dag_id=dag_id, schedule=schedule, start_date=datetime(2026, 12, 1), catchup=False, max_active_runs=1,
         default_args=DEFAULTS, tags=["oorubridge", "analytics"], doc_md=doc,
         params={"full": Param(full, type="boolean", description="rebuild the warehouse from scratch")})
    def analytics():
        @task
        def load(params=None) -> dict:
            from oorubridge import orchestrate
            return orchestrate.load(full=bool(params["full"]))

        @task(retries=0)                    # a stale warehouse is a finding to alert on, not a flaky step
        def freshness(_loaded: dict) -> dict:
            from oorubridge import orchestrate
            return orchestrate.freshness()

        @task
        def prune_lake(_loaded: dict) -> dict:
            from oorubridge import orchestrate
            return orchestrate.prune()

        loaded = load()
        freshness(loaded)
        prune_lake(loaded)

    return analytics()


hourly = build("oorubridge_analytics_hourly", "@hourly", False,
               "Incremental load of the shop's changes into the warehouse, every hour.")
weekly = build("oorubridge_analytics_weekly_rebuild", "0 2 * * 0", True,
               "Full rebuild of the warehouse every Sunday at 02:00 UTC.")
