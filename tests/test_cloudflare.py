import threading

import httpx
import pytest

from collector import cloudflare

L4 = 'cfL4;desc="?proto=TCP&rtt=20535&min_rtt=20422&sent=4"'


class FakeEdge:
    def __init__(self, status=200, l4=True):
        self.status = status
        self.l4 = l4
        self.lock = threading.Lock()
        self.downloaded = 0
        self.uploaded = 0
        self.download_requests = 0
        self.upload_requests = 0
        self.failing_downloads = 0
        self.failing_uploads = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        headers = {"cf-ray": "a62a3b13c9511527-MAD"}
        if self.l4:
            headers["server-timing"] = L4
        if self.status != 200:
            return httpx.Response(self.status, headers={"retry-after": "3380"})
        if request.url.path == "/__down":
            size = int(request.url.params["bytes"])
            with self.lock:
                if size and self.failing_downloads:
                    self.failing_downloads -= 1
                    raise httpx.ReadTimeout("The read operation timed out", request=request)
                self.downloaded += size
                self.download_requests += size > 0
            return httpx.Response(200, headers=headers, content=bytes(size))
        if request.url.path == "/__up":
            body = request.read()
            with self.lock:
                if self.failing_uploads:
                    self.failing_uploads -= 1
                    raise httpx.WriteTimeout("The write operation timed out", request=request)
                self.uploaded += len(body)
                self.upload_requests += 1
            return httpx.Response(200, headers=headers)
        return httpx.Response(404)


@pytest.fixture
def edge(monkeypatch):
    fake = FakeEdge()
    monkeypatch.setattr(cloudflare, "_transport", httpx.MockTransport(fake.handle))
    monkeypatch.setattr(cloudflare, "DOWNLOAD_BUDGET", 1_000_000)
    monkeypatch.setattr(cloudflare, "DOWNLOAD_CHUNK", 300_000)
    monkeypatch.setattr(cloudflare, "UPLOAD_BUDGET", 200_000)
    monkeypatch.setattr(cloudflare, "UPLOAD_CHUNK", 50_000)
    return fake


def test_run_transfers_exactly_the_budget(edge):
    result = cloudflare.run()
    assert edge.downloaded == 1_000_000
    assert edge.download_requests == 4
    assert edge.uploaded == 200_000
    assert edge.upload_requests == 4
    assert result.download_mbps > 0
    assert result.upload_mbps > 0


def test_run_reads_latency_and_colo_from_edge_headers(edge):
    result = cloudflare.run()
    assert result.ping_ms == pytest.approx(20.535)
    assert result.colo == "MAD"


def test_latency_falls_back_to_request_time(edge):
    edge.l4 = False
    result = cloudflare.run()
    assert 0 < result.ping_ms < 1000


def test_rate_limit_raises(edge):
    edge.status = 429
    with pytest.raises(cloudflare.RateLimitedError, match="3380"):
        cloudflare.run()


def test_other_http_error_raises(edge):
    edge.status = 503
    with pytest.raises(RuntimeError, match="503"):
        cloudflare.run()


def test_stalled_download_stream_is_dropped_and_others_finish(edge):
    edge.failing_downloads = 1
    result = cloudflare.run()
    assert edge.download_requests == 3
    assert 0 < edge.downloaded < 1_000_000
    assert edge.uploaded == 200_000
    assert result.download_mbps > 0


def test_stalled_upload_stream_is_dropped_and_others_finish(edge):
    edge.failing_uploads = 1
    result = cloudflare.run()
    assert edge.upload_requests == 3
    assert result.upload_mbps > 0


def test_all_streams_failing_raises(edge):
    edge.failing_downloads = 100
    with pytest.raises(cloudflare.StreamsFailedError, match="All 4"):
        cloudflare.run()


def test_split_covers_budget_with_remainder():
    assert cloudflare._split(1_000_000, 300_000) == [300_000, 300_000, 300_000, 100_000]


def test_meter_skips_warmup_bytes():
    meter = cloudflare._Meter()
    meter.started = 0.0
    meter.add(10_000_000, now=1.0)
    meter.add(50_000_000, now=2.0)
    meter.add(50_000_000, now=3.0)
    assert meter.mbps() == pytest.approx(400.0)


def test_meter_skips_trickling_tail():
    meter = cloudflare._Meter()
    meter.started = 0.0
    meter.add(10_000_000, now=1.0)
    meter.add(50_000_000, now=2.0)
    meter.add(50_000_000, now=3.0)
    meter.add(1_000_000, now=150.0)
    assert meter.mbps() == pytest.approx(400.0)


def test_no_new_transfers_after_deadline(edge, monkeypatch):
    monkeypatch.setattr(cloudflare, "PHASE_DEADLINE", 0.0)
    meter = cloudflare._run_parallel([100_000] * 20, cloudflare._download)
    assert edge.download_requests == 0
    assert meter.mbps() == 0.0


def test_transfer_past_deadline_stops_and_keeps_bytes(edge):
    meter = cloudflare._Meter()
    meter.deadline = 0.0
    with cloudflare._client(cloudflare._transport) as client, pytest.raises(cloudflare._PhaseOver):
        cloudflare._download(client, 1_000_000, meter)
    assert 0 < meter.total < 1_000_000


def test_upload_past_deadline_stops(edge):
    meter = cloudflare._Meter()
    meter.deadline = 0.0
    with cloudflare._client(cloudflare._transport) as client, pytest.raises(cloudflare._PhaseOver):
        cloudflare._upload(client, 200_000, meter)
    assert edge.upload_requests == 0


def test_meter_without_samples_is_zero():
    assert cloudflare._Meter().mbps() == 0.0
