import httpx
import pytest

from backend.database import SessionLocal
from backend.models import SpeedTestResult
from collector import cloudflare, worker


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch):
    monkeypatch.setattr(worker, "RETRY_DELAY", 0)


def fake_run(result=None, error=None):
    def run():
        if error:
            raise error
        return result

    return run


def stored_results():
    db = SessionLocal()
    try:
        return db.query(SpeedTestResult).all()
    finally:
        db.close()


def sample_result(colo="MAD"):
    return cloudflare.SpeedResult(download_mbps=412.345, upload_mbps=48.9, ping_ms=21.456, colo=colo)


def test_rate_limited_returns_none(monkeypatch):
    monkeypatch.setattr(worker.cloudflare, "run", fake_run(error=cloudflare.RateLimitedError("429")))
    assert worker.run_speedtest() is None
    assert stored_results() == []


def test_network_error_returns_none(monkeypatch):
    monkeypatch.setattr(worker.cloudflare, "run", fake_run(error=httpx.ConnectError("down")))
    assert worker.run_speedtest() is None
    assert stored_results() == []


def flaky_run(*outcomes):
    calls = []

    def run():
        outcome = outcomes[len(calls)]
        calls.append(outcome)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    run.calls = calls
    return run


def test_network_error_is_retried_once(monkeypatch):
    sent = []
    monkeypatch.setattr(worker.heartbeat, "send", lambda kind="": sent.append(kind))
    run = flaky_run(httpx.ReadTimeout("The read operation timed out"), sample_result())
    monkeypatch.setattr(worker.cloudflare, "run", run)
    assert worker.run_speedtest() is not None
    assert len(run.calls) == 2
    assert len(stored_results()) == 1
    assert sent == [""]


def test_failed_streams_are_retried_once(monkeypatch):
    run = flaky_run(cloudflare.StreamsFailedError("All 4 streams failed"), sample_result())
    monkeypatch.setattr(worker.cloudflare, "run", run)
    assert worker.run_speedtest() is not None
    assert len(run.calls) == 2


def test_network_error_twice_skips_run_without_fail_heartbeat(monkeypatch):
    sent = []
    monkeypatch.setattr(worker.heartbeat, "send", lambda kind="": sent.append(kind))
    run = flaky_run(httpx.ReadTimeout("timeout"), httpx.WriteTimeout("timeout"))
    monkeypatch.setattr(worker.cloudflare, "run", run)
    assert worker.run_speedtest() is None
    assert len(run.calls) == 2
    assert stored_results() == []
    assert sent == []


def test_rate_limit_is_not_retried_and_pings_fail(monkeypatch):
    sent = []
    monkeypatch.setattr(worker.heartbeat, "send", lambda kind="": sent.append(kind))
    run = flaky_run(cloudflare.RateLimitedError("429"))
    monkeypatch.setattr(worker.cloudflare, "run", run)
    assert worker.run_speedtest() is None
    assert len(run.calls) == 1
    assert sent == ["fail"]


def test_failure_sends_fail_heartbeat(monkeypatch):
    sent = []
    monkeypatch.setattr(worker.heartbeat, "send", lambda kind="": sent.append(kind))
    monkeypatch.setattr(worker.cloudflare, "run", fake_run(error=RuntimeError("HTTP 500")))
    worker.run_speedtest()
    assert sent == ["fail"]


def test_successful_run_stores_result(monkeypatch):
    monkeypatch.setattr(worker.cloudflare, "run", fake_run(sample_result()))
    assert worker.run_speedtest() is not None
    [stored] = stored_results()
    assert stored.download == 412.35
    assert stored.upload == 48.9
    assert stored.ping == 21.46
    assert stored.server_name == "Cloudflare (MAD)"
    assert stored.server_id == "cloudflare-MAD"
    assert stored.timestamp.tzinfo is None


def test_unknown_colo_uses_plain_name(monkeypatch):
    monkeypatch.setattr(worker.cloudflare, "run", fake_run(sample_result(colo=None)))
    worker.run_speedtest()
    [stored] = stored_results()
    assert stored.server_name == "Cloudflare"


def test_successful_run_stores_loaded_latency(monkeypatch):
    class FakeSampler:
        median = 42.5

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(worker.cloudflare, "run", fake_run(sample_result()))
    monkeypatch.setattr(worker.probe, "LoadSampler", FakeSampler)
    worker.run_speedtest()
    [stored] = stored_results()
    assert stored.loaded_latency == 42.5


def test_loaded_latency_is_empty_when_probes_fail(monkeypatch):
    monkeypatch.setattr(worker.cloudflare, "run", fake_run(sample_result()))
    worker.run_speedtest()
    [stored] = stored_results()
    assert stored.loaded_latency is None
