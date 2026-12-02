"""Speed test against speed.cloudflare.com with a fixed data budget per run."""

import logging
import re
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://speed.cloudflare.com"
STREAMS = 4
DOWNLOAD_CHUNK = 25_000_000
DOWNLOAD_BUDGET = 200_000_000
UPLOAD_CHUNK = 6_250_000
UPLOAD_BUDGET = 25_000_000
LATENCY_SAMPLES = 10
WARMUP_FRACTION = 0.1
TAIL_FRACTION = 0.1
PHASE_DEADLINE = 30.0
REQUEST_TIMEOUT = 30.0
IO_CHUNK = 64 * 1024

_L4_RTT = re.compile(r"cfL4;[^,]*?[?&]rtt=(\d+)")


class RateLimitedError(RuntimeError):
    """Cloudflare answered 429: this IP used too much of the speed test recently."""


class StreamsFailedError(RuntimeError):
    """Every parallel connection of a transfer failed with a network error."""


@dataclass
class SpeedResult:
    download_mbps: float
    upload_mbps: float
    ping_ms: float
    colo: str | None


class _PhaseOver(Exception):
    """The phase reached PHASE_DEADLINE; the transfer stops and keeps the bytes it moved."""


class _Meter:
    """Counts transferred bytes across threads and keeps a timeline to skip TCP slow start."""

    def __init__(self):
        self._lock = threading.Lock()
        self.total = 0
        self.started = time.monotonic()
        self.deadline = self.started + PHASE_DEADLINE
        self.samples: list[tuple[float, int]] = []

    def add(self, size: int, now: float | None = None):
        with self._lock:
            self.total += size
            self.samples.append((time.monotonic() if now is None else now, self.total))

    def expired(self) -> bool:
        return time.monotonic() > self.deadline

    def mbps(self) -> float:
        """Throughput between WARMUP_FRACTION and 1 - TAIL_FRACTION of the bytes (skips TCP slow start
        and connections that trickle at the end), or over the whole run if that window is empty."""
        if not self.samples:
            return 0.0
        start = next(sample for sample in self.samples if sample[1] >= self.total * WARMUP_FRACTION)
        end = next(sample for sample in self.samples if sample[1] >= self.total * (1 - TAIL_FRACTION))
        if end[0] <= start[0]:
            start, end = (self.started, 0), self.samples[-1]
        elapsed = end[0] - start[0]
        return (end[1] - start[1]) * 8 / elapsed / 1_000_000 if elapsed > 0 else 0.0


def _check(response: httpx.Response):
    if response.status_code == 429:
        retry_after = response.headers.get("retry-after", "unknown")
        raise RateLimitedError(f"Cloudflare rate limited the speed test (retry after {retry_after} s)")
    if response.status_code != 200:
        raise RuntimeError(f"Cloudflare speed test returned HTTP {response.status_code}")


def _colo(response: httpx.Response) -> str | None:
    if colo := response.headers.get("cf-meta-colo"):
        return colo
    ray = response.headers.get("cf-ray", "")
    return ray.rsplit("-", 1)[1] if "-" in ray else None


def _l4_rtt_ms(response: httpx.Response) -> float | None:
    for value in response.headers.get_list("server-timing"):
        if match := _L4_RTT.search(value):
            return int(match.group(1)) / 1000
    return None


def _split(budget: int, chunk: int) -> list[int]:
    sizes = [chunk] * (budget // chunk)
    if remainder := budget % chunk:
        sizes.append(remainder)
    return sizes


def _measure_latency(client: httpx.Client) -> tuple[float, str | None]:
    """Median TCP round trip reported by the Cloudflare edge, falling back to request time."""
    rtts = []
    colo = None
    for _ in range(LATENCY_SAMPLES):
        started = time.monotonic()
        response = client.get(f"{BASE_URL}/__down", params={"bytes": 0})
        elapsed_ms = (time.monotonic() - started) * 1000
        _check(response)
        colo = colo or _colo(response)
        rtts.append(_l4_rtt_ms(response) or elapsed_ms)
    return statistics.median(rtts), colo


def _run_parallel(sizes: list[int], transfer) -> _Meter:
    """Spreads the transfers over STREAMS connections until they are done or PHASE_DEADLINE passes.
    A connection that hits a network error (stall, reset) is dropped and the others take the remaining
    transfers; only fails if all of them fail."""
    meter = _Meter()
    pending = list(sizes)
    lock = threading.Lock()
    errors: list[httpx.TransportError] = []

    def worker(client: httpx.Client):
        while True:
            with lock:
                if not pending or meter.expired():
                    return
                size = pending.pop()
            try:
                transfer(client, size, meter)
            except _PhaseOver:
                return
            except httpx.TransportError as error:
                logger.warning("Speedtest stream dropped (%s): %s", type(error).__name__, error)
                with lock:
                    errors.append(error)
                return

    with ThreadPoolExecutor(STREAMS) as pool:
        clients = [_client(_transport) for _ in range(STREAMS)]
        try:
            for future in [pool.submit(worker, client) for client in clients]:
                future.result()
        finally:
            for client in clients:
                client.close()
    if len(errors) == STREAMS:
        raise StreamsFailedError(f"All {STREAMS} speedtest streams failed: {errors[-1]}")
    return meter


def _download(client: httpx.Client, size: int, meter: _Meter):
    with client.stream("GET", f"{BASE_URL}/__down", params={"bytes": size}) as response:
        _check(response)
        for data in response.iter_bytes(IO_CHUNK):
            meter.add(len(data))
            if meter.expired():
                raise _PhaseOver


def _upload(client: httpx.Client, size: int, meter: _Meter):
    def body():
        block = bytes(IO_CHUNK)
        sent = 0
        while sent < size:
            if meter.expired():
                raise _PhaseOver
            piece = block[: min(IO_CHUNK, size - sent)]
            yield piece
            sent += len(piece)
            meter.add(len(piece))

    response = client.post(
        f"{BASE_URL}/__up",
        content=body(),
        headers={"Content-Type": "application/octet-stream", "Content-Length": str(size)},
    )
    _check(response)


_transport: httpx.BaseTransport | None = None


def _client(transport: httpx.BaseTransport | None) -> httpx.Client:
    return httpx.Client(transport=transport, timeout=REQUEST_TIMEOUT, headers={"User-Agent": "speedtest-logger"})


def run() -> SpeedResult:
    """Measures latency, then download and upload with STREAMS parallel connections and a fixed byte budget."""
    with _client(_transport) as client:
        ping_ms, colo = _measure_latency(client)
    download = _run_parallel(_split(DOWNLOAD_BUDGET, DOWNLOAD_CHUNK), _download)
    upload = _run_parallel(_split(UPLOAD_BUDGET, UPLOAD_CHUNK), _upload)
    return SpeedResult(download_mbps=download.mbps(), upload_mbps=upload.mbps(), ping_ms=ping_ms, colo=colo)
