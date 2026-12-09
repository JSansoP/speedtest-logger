"""Speed test against Ookla speedtest.net servers, using the speedtest-cli library."""

from dataclasses import dataclass

import speedtest

REQUEST_TIMEOUT = 10
UNREACHABLE_LATENCY_MS = 1_800_000

SERVERS = [
    {
        "id": "63282",
        "sponsor": "Jazztel",
        "name": "Madrid",
        "url": "http://testdevelocidadmad.jazztel.com:8080/speedtest/upload.php",
    },
    {
        "id": "14979",
        "sponsor": "Orange",
        "name": "Madrid",
        "url": "http://testvelocidadmad.orange.es:8080/speedtest/upload.php",
    },
    {
        "id": "21378",
        "sponsor": "Grupo MasMovil",
        "name": "Madrid",
        "url": "http://speedtest-mad.masmovil.com.prod.hosts.ooklaserver.net:8080/speedtest/upload.php",
    },
    {
        "id": "30350",
        "sponsor": "Grupo MasMovil",
        "name": "Palma de Mallorca",
        "url": "http://speedtest-ib.masmovil.com.prod.hosts.ooklaserver.net:8080/speedtest/upload.php",
    },
]


class UnreachableError(RuntimeError):
    """No server answered the latency probe, or a transfer moved no data."""


@dataclass
class SpeedResult:
    download_mbps: float
    upload_mbps: float
    ping_ms: float
    server_name: str
    server_id: str


def run(servers: list[dict] = SERVERS) -> SpeedResult:
    """Picks the lowest-latency server from `servers`, then measures download and upload."""
    client = speedtest.Speedtest(secure=True, timeout=REQUEST_TIMEOUT)
    best = client.get_best_server([dict(server) for server in servers])
    if best["latency"] >= UNREACHABLE_LATENCY_MS:
        raise UnreachableError("No speedtest server answered the latency probe")
    download_bps = client.download()
    upload_bps = client.upload(pre_allocate=False)
    if not download_bps or not upload_bps:
        raise UnreachableError(f"Transfer moved no data (download {download_bps} bps, upload {upload_bps} bps)")
    return SpeedResult(
        download_mbps=download_bps / 1_000_000,
        upload_mbps=upload_bps / 1_000_000,
        ping_ms=best["latency"],
        server_name=f"{best['sponsor']} ({best['name']})",
        server_id=best["id"],
    )
