import pytest
import speedtest

from backend.database import SessionLocal
from backend.models import SpeedTestResult
from collector import ookla, worker


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch):
    monkeypatch.setattr(worker, "RETRY_DELAY", 0)


@pytest.fixture
def sent(monkeypatch):
    sent = []
    monkeypatch.setattr(worker.heartbeat, "send", lambda kind="": sent.append(kind))
    return sent


def fake_run(result=None, error=None):
    def run():
        if error:
            raise error
        return result

    return run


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


def stored_results():
    db = SessionLocal()
    try:
        return db.query(SpeedTestResult).all()
    finally:
        db.close()


def sample_result():
    return ookla.SpeedResult(
        download_mbps=412.345, upload_mbps=48.9, ping_ms=21.456, server_name="Jazztel (Madrid)", server_id="63282"
    )


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("timed out"),
        ConnectionResetError("reset"),
        speedtest.ConfigRetrievalError("HTTP 503"),
        speedtest.SpeedtestBestServerFailure("no servers"),
        ookla.UnreachableError("no data"),
    ],
)
def test_network_error_is_retried_once(monkeypatch, sent, error):
    run = flaky_run(error, sample_result())
    monkeypatch.setattr(worker.ookla, "run", run)
    assert worker.run_speedtest() is not None
    assert len(run.calls) == 2
    assert len(stored_results()) == 1
    assert sent == [""]


def test_network_error_twice_skips_run_without_fail_heartbeat(monkeypatch, sent):
    run = flaky_run(TimeoutError("timed out"), ookla.UnreachableError("no data"))
    monkeypatch.setattr(worker.ookla, "run", run)
    assert worker.run_speedtest() is None
    assert len(run.calls) == 2
    assert stored_results() == []
    assert sent == []


@pytest.mark.parametrize("error", [speedtest.SpeedtestConfigError("bad config"), RuntimeError("boom")])
def test_other_errors_are_not_retried_and_ping_fail(monkeypatch, sent, error):
    run = flaky_run(error)
    monkeypatch.setattr(worker.ookla, "run", run)
    assert worker.run_speedtest() is None
    assert len(run.calls) == 1
    assert stored_results() == []
    assert sent == ["fail"]


def test_successful_run_stores_result(monkeypatch):
    monkeypatch.setattr(worker.ookla, "run", fake_run(sample_result()))
    assert worker.run_speedtest() is not None
    [stored] = stored_results()
    assert stored.download == 412.35
    assert stored.upload == 48.9
    assert stored.ping == 21.46
    assert stored.server_name == "Jazztel (Madrid)"
    assert stored.server_id == "63282"
    assert stored.timestamp.tzinfo is None


def test_successful_run_stores_loaded_latency(monkeypatch):
    class FakeSampler:
        median = 42.5

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(worker.ookla, "run", fake_run(sample_result()))
    monkeypatch.setattr(worker.probe, "LoadSampler", FakeSampler)
    worker.run_speedtest()
    [stored] = stored_results()
    assert stored.loaded_latency == 42.5


def test_loaded_latency_is_empty_when_probes_fail(monkeypatch):
    monkeypatch.setattr(worker.ookla, "run", fake_run(sample_result()))
    worker.run_speedtest()
    [stored] = stored_results()
    assert stored.loaded_latency is None
