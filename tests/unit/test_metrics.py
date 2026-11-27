import os
import sys
import subprocess
from pathlib import Path
import pytest
from app.core.metrics import (
    JOB_SUBMISSIONS_TOTAL,
    JOB_EXECUTIONS_TOTAL,
    JOB_EXECUTION_DURATION_SECONDS,
)


@pytest.mark.asyncio
async def test_metrics_endpoint(async_client):
    """Verifies that GET /metrics returns 200 and standard Prometheus exposition format."""
    # Observe some metric values
    JOB_SUBMISSIONS_TOTAL.labels(task_type="test.metric_task", priority="DEFAULT").inc()
    JOB_EXECUTIONS_TOTAL.labels(task_type="test.metric_task", outcome="SUCCEEDED").inc()
    JOB_EXECUTION_DURATION_SECONDS.labels(task_type="test.metric_task").observe(0.125)

    resp = await async_client.get("/metrics")
    assert resp.status_code == 200
    assert "text/plain" in resp.headers["content-type"]
    text = resp.text

    assert "job_submissions_total" in text
    assert "job_executions_total" in text
    assert "job_execution_duration_seconds" in text
    assert 'task_type="test.metric_task"' in text


def test_metrics_multiprocess_aggregation(tmp_path):
    """Verifies cross-process metric aggregation via PROMETHEUS_MULTIPROC_DIR."""
    backend_dir = Path(__file__).resolve().parents[2] / "backend"
    env = os.environ.copy()
    env["PROMETHEUS_MULTIPROC_DIR"] = str(tmp_path)
    env["PYTHONPATH"] = str(backend_dir)

    # Simulate worker / outbox / reaper child process incrementing metrics
    child_code = (
        "from app.core.metrics import JOB_EXECUTIONS_TOTAL, OUTBOX_PUBLISHED_TOTAL, "
        "LEASE_REAPER_REAPED_TOTAL, REDIS_QUEUE_DEPTH, ACTIVE_WORKERS_GAUGE; "
        "JOB_EXECUTIONS_TOTAL.labels(task_type='email.send', outcome='SUCCEEDED').inc(2); "
        "OUTBOX_PUBLISHED_TOTAL.inc(3); "
        "LEASE_REAPER_REAPED_TOTAL.labels(action='requeued').inc(); "
        "REDIS_QUEUE_DEPTH.labels(priority='HIGH').set(4); "
        "ACTIVE_WORKERS_GAUGE.set(2)"
    )
    res_child = subprocess.run(
        [sys.executable, "-c", child_code],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert res_child.returncode == 0

    # Simulate FastAPI process scraping the aggregated MultiProcessCollector registry
    reader_code = (
        "from fastapi.testclient import TestClient; "
        "from app.main import app; "
        "r = TestClient(app).get('/metrics'); "
        "assert r.status_code == 200, r.text; "
        "print(r.text)"
    )
    res_reader = subprocess.run(
        [sys.executable, "-c", reader_code],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    output = res_reader.stdout
    assert 'job_executions_total{outcome="SUCCEEDED",task_type="email.send"} 2.0' in output
    assert "outbox_published_events_total 3.0" in output
    assert 'lease_reaper_reaped_jobs_total{action="requeued"} 1.0' in output
    assert 'redis_queue_depth{priority="HIGH"} 4.0' in output
    assert "active_workers_total 2.0" in output
