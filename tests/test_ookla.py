import pytest

from collector import ookla


class FakeSpeedtest:
    latency = 27.3
    download_bps = 436_900_000.0
    upload_bps = 60_600_000.0

    def __init__(self, secure, timeout):
        self.secure = secure
        self.timeout = timeout
        self.candidates = None
        self.upload_pre_allocate = None
        FakeSpeedtest.instance = self

    def get_best_server(self, servers):
        self.candidates = servers
        best = servers[0]
        best["latency"] = self.latency
        return best

    def download(self):
        return self.download_bps

    def upload(self, pre_allocate=True):
        self.upload_pre_allocate = pre_allocate
        return self.upload_bps


@pytest.fixture
def fake(monkeypatch):
    class Fake(FakeSpeedtest):
        pass

    monkeypatch.setattr(ookla.speedtest, "Speedtest", Fake)
    return Fake


def test_run_returns_mbps_and_best_server(fake):
    result = ookla.run()
    assert result.download_mbps == pytest.approx(436.9)
    assert result.upload_mbps == pytest.approx(60.6)
    assert result.ping_ms == 27.3
    assert result.server_name == "Jazztel (Madrid)"
    assert result.server_id == "63282"


def test_run_uses_https_config_and_does_not_preallocate_upload(fake):
    ookla.run()
    assert fake.instance.secure is True
    assert fake.instance.timeout == ookla.REQUEST_TIMEOUT
    assert fake.instance.upload_pre_allocate is False


def test_run_does_not_mutate_server_list(fake):
    ookla.run()
    assert [server["id"] for server in fake.instance.candidates] == [server["id"] for server in ookla.SERVERS]
    assert all("latency" not in server for server in ookla.SERVERS)


def test_unreachable_servers_raise(fake):
    fake.latency = 1_800_000.0
    with pytest.raises(ookla.UnreachableError, match="latency"):
        ookla.run()


@pytest.mark.parametrize("field", ["download_bps", "upload_bps"])
def test_zero_throughput_raises(fake, field):
    setattr(fake, field, 0)
    with pytest.raises(ookla.UnreachableError, match="no data"):
        ookla.run()


def test_servers_point_at_upload_endpoints():
    assert ookla.SERVERS
    for server in ookla.SERVERS:
        assert server["url"].endswith("/speedtest/upload.php")
        assert server["id"].isdigit()
