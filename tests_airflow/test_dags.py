"""The Airflow DAGs import cleanly and are wired as documented. Skipped where Airflow isn't installed
(it runs in its own CI job; Airflow pins its own dependency versions, so it isn't in requirements.txt)."""
from pathlib import Path

import pytest

pytest.importorskip("airflow")
from airflow.models import DagBag  # noqa: E402

DAGS = Path(__file__).resolve().parents[1] / "dags"


@pytest.fixture(scope="module")
def bag():
    return DagBag(dag_folder=str(DAGS), include_examples=False)


def test_dags_import_without_errors(bag):
    assert bag.import_errors == {}
    assert set(bag.dag_ids) == {"oorubridge_analytics_hourly", "oorubridge_analytics_weekly_rebuild"}


@pytest.mark.parametrize("dag_id, schedule, full", [("oorubridge_analytics_hourly", "@hourly", False),
                                                    ("oorubridge_analytics_weekly_rebuild", "0 2 * * 0", True)])
def test_schedule_and_wiring(bag, dag_id, schedule, full):
    dag = bag.get_dag(dag_id)
    assert dag.schedule_interval == schedule and not dag.catchup and dag.max_active_runs == 1
    assert dag.params["full"] is full
    load = dag.get_task("load")
    assert load.downstream_task_ids == {"freshness", "prune_lake"} and load.retries == 2
    assert dag.get_task("freshness").retries == 0
