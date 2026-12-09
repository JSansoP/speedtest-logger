# Speedtest Logger

Self-hosted internet monitor: scheduled bandwidth tests plus a continuous latency and packet loss monitor, a web dashboard and Telegram reports.

## Stack

Python 3.14, uv, Flask + SQLAlchemy (SQLite), APScheduler, flasgger (Swagger at `/apidocs`), plain HTML/CSS/JS frontend with uPlot (no build step, vendored), icmplib for ICMP. Lint with `uv run ruff check`, test with `uv run pytest`.

## Architecture

- `main.py` creates tables, runs `run_migrations()`, seeds default latency targets, starts the APScheduler `BackgroundScheduler` and Flask (port 5000) in one process.
- `collector/worker.py`: runs `ookla.run()`, stores a `SpeedTestResult`. A lock exposes `is_running()`. While the test runs, `probe.LoadSampler` pings 1.1.1.1 in a thread and the median is stored as `loaded_latency`.
- `collector/ookla.py`: the bandwidth test against Ookla speedtest.net servers with the `speedtest-cli` library (sivel, 2.1.3, pure Python, unmaintained since 2021 but working on Python 3.14). It does not use speedtest-cli's automatic server selection: speedtest.net's legacy config geolocates the Starlink CGNAT IPv4 to the US, so the "closest" servers were in Ireland and the Netherlands (632 ms, 8.6 Mb/s on 2026-12-09), and `--server <id>` only matches servers in that wrong list. Instead `SERVERS` is a fixed list of Madrid servers (Starlink in Spain egresses in Madrid) plus one in Palma, passed to `Speedtest.get_best_server()`, which pings `latency.txt` 3 times on each and keeps the lowest. speedtest-cli reports latency as the sum of 3 request times divided by 6; that value is stored as `ping`. A server that fails all probes scores 3600 s per probe, so a best latency of `UNREACHABLE_LATENCY_MS` or more means none answered (`UnreachableError`). Download and upload threads swallow their own errors and return 0 bps, which also raises `UnreachableError`. Upload uses `pre_allocate=False` to avoid holding the upload payload in memory. `server_name` is "Sponsor (City)" and `server_id` the Ookla id. A run moves about 410 MB down and 75 MB up (measured 2026-12-09, 437/61 Mb/s, about 19 s), roughly 3 GB a day at one run every 4 hours. If a server in `SERVERS` disappears, it just loses the latency race; replace dead entries with ids from `https://www.speedtest.net/api/js/servers?engine=js&search=Madrid`.
- Errors: `TRANSIENT_ERRORS` in `worker.py` (`OSError`, `speedtest.SpeedtestHTTPError`, `SpeedtestBestServerFailure`, `ookla.UnreachableError`) retry the whole run once after `RETRY_DELAY` (120 s); if the retry fails too, the run is skipped without any heartbeat ping, and the heartbeat check's grace (255 min on a 240 min period) covers one missed run. Other errors (`SpeedtestException`, `RuntimeError`, `ValueError`, database) ping heartbeat `/fail`. Importing `speedtest` on Windows replaces stdout with a wrapper that prints "Bad file descriptor" when pytest exits; it is harmless.
- Scheduling: `scheduler.speedtest_trigger()` anchors the interval at minute 36 (`SPEEDTEST_MINUTE`), so 60 min runs at :36 and 30 min at :06/:36. There is no run at startup, so restarts do not spend an extra test.
- Test backend history: speedtest-cli at first, then Fast.com (fast-cli with headless Chromium) until 2026-11-30, which read about half the Starlink line rate because Netflix's servers cap throughput per path. Then Cloudflare's speed test (`speed.cloudflare.com`, own httpx client) until 2026-12-09: Cloudflare rate limits it per IP by volume and answered 429 with `Retry-After` of about an hour (2026-11-30 and 2026-12-09 07:36 UTC); on Starlink the IPv4 is CGNAT and shared, so other users' tests count too. That is why it moved back to Ookla.
- `collector/probe.py`: the only module that touches the network for ICMP (`probe_hosts`, `LoadSampler`) plus `summarize()`. Tests monkeypatch it; `tests/conftest.py` blocks `ping` and `async_multiping` for every test.
- `collector/latency.py`: jobs and state machines. `run_latency_round` (every 60 s, `max_instances=1`, `coalesce=True`), `run_latency_maintenance` (hourly at minute 5: hourly rollup plus 90 day raw prune), outage tracking, degradation alerts, `window_stats` for reports.
- `backend/latency.py`: pure logic and queries: settings with defaults, per-target state, `diagnose()` rules, summary payload.
- `backend/latency_api.py`: Flask blueprint for `/api/latency*`. `backend/api.py` holds the rest. `backend/timeutil.py` has the UTC helpers shared by both.
- `reporting/manager.py` builds scheduled Telegram reports (includes latency and outage stats). `reporting/alerts.py` sends outage and degradation alerts and resolves the bot token (env first, then DB).
- Frontend style: Enterprise design skill shared with home-dashboard (see its `DESIGN.md`): dark by default with a light theme, IBM Plex Sans in `frontend/vendor/`, tokens at the top of `frontend/app.css`; charts read colors from CSS variables (since 2026-12-04).
- Frontend: `frontend/app.js` (router, dashboard, history, reports, settings), `frontend/latency.js` (latency view, target management, latency settings; receives helpers through a context object to avoid circular imports).

## ISP name

- `speedtests.isp_name` stores the ISP in force at test time, like `advertised_download`/`advertised_upload`: the worker copies the `isp_name` setting (`app_settings`) into each new row, so changing the setting never rewrites history.
- `run_migrations()` adds the column, backfills existing rows with `DEFAULT_ISP_NAME` ("ibred", the ISP at the time of the change) only when the column is first created, and seeds the `isp_name` setting if missing. Validated in `/api/settings` (non-empty string, at most 60 characters, trimmed).

## Latency monitor design

- Each round pings every enabled target concurrently: 10 ICMP echoes at 0.5 s with a 2 s timeout. One `latency_samples` row per target per round with sent, received, min, median, avg, max, jitter (mean absolute difference of consecutive RTTs) and `under_load` (a speedtest was running during the round).
- Tables: `latency_targets`, `latency_samples` (index `(target_id, timestamp)`), `latency_hourly` (min/median/avg/max/p95 of the round medians, loss %, sample count), `latency_outages`. Timestamps are naive UTC like the rest of the DB.
- The rollup runs hourly instead of daily so ranges over 7 days include recent hours. It only aggregates completed hours that have no rollup yet; pruning deletes raw rows older than 90 days. Hourly rows are kept forever.
- Default targets are seeded once (flag `latency_targets_seeded` in `app_settings`, so deleting them does not bring them back): Router 192.168.50.1 (lan), ISP gateway 5.180.229.90 (isp), Cloudflare 1.1.1.1 and Google 8.8.8.8 (internet), VPS 10.8.0.1 (vpn, the WireGuard hub). Rows created with the old `tailnet` layer are renamed to `vpn` by `run_migrations()`.
- The ISP gateway is the first hop beyond the router that answers ICMP echo (found with traceroute on 2026-10-18). The earlier private hops (10.0.90.11 and following) only answer TTL-exceeded and show 100% loss when pinged directly.
- Live deployment since 2026-11-30 (switch from IBred to Starlink, router in bypass mode): the ISP gateway target points at the Starlink CGNAT gateway `100.64.0.1` (second hop, answers ICMP echo), `isp_name` is `starlink`, plan 380/50 Mb/s. Tests ran every 60 min at :36 until 2026-12-09; since then every 240 min (00:36, 04:36, ... UTC) to keep monthly data use low (about 90 GB instead of 350 GB). The seeded defaults above are unchanged and only apply to a fresh database.
- Target state: `unknown` without a sample in the last 3 minutes, `down` when the latest round lost every packet, `degraded` when loss over the last N rounds exceeds the threshold or the median exceeds baseline times a factor and a minimum absolute excess. Baseline is the 24 h median of unloaded round medians. All thresholds live in `app_settings` (`latency_*` keys, defaults in `backend/latency.py`).
- Diagnosis (`diagnose`): LAN target bad means LAN/router; else ISP target bad means access line; else all internet targets bad (two or more) means upstream; else some internet target bad means that destination only; else vpn bad means VPN/VPS.
- Outage: N consecutive rounds (`latency_outage_rounds`, default 2) with zero replies on every enabled internet target opens a `latency_outages` row and updates its diagnosis each round. The first round with replies closes it and `report_pending_outages` sends the Telegram message after recovery; unsent outages are retried every round for 24 hours.
- Degradation alert: loss over `latency_alert_minutes` above `latency_alert_loss_pct` on any target (window at least 80% filled, no open outage) with a global cooldown stored in `app_settings`.
- Alerts go to the recipients of all enabled Telegram report configs; there is no separate chat setting. Times use `report_timezone` (default Europe/Madrid, needs the `tzdata` package in the slim image).
- `/api/latency/summary` is read by the home-dashboard `latency` adapter (`targets[].state`, `targets[].median_ms`, `diagnosis.text`). Keep that shape stable.
- `/api/latency` returns columns of equal length with epoch-second `t`; raw samples up to 7 days, hourly rollups beyond, and reports the resolution used.

- Every page's top bar starts with a `.home-link` back to `http://personal-vps/home/` (absolute URL, because this UI is served from a different host than some of the other dashboards). Keep it when editing the top bar.

## Deployment

`HEARTBEAT_URL` uses the VPS WireGuard IP (`http://10.8.0.1/heartbeat/ping/speedtest`), not the `personal-vps` name: the Pi does not resolve that name.

systemd service `speedtest-logger` on the Pi (`sanso@pi-nas`, `/home/sanso/projects/speedtest-logger`), unit in `deploy/speedtest-logger.service`: runs `~/.local/bin/uv run --frozen --no-dev python main.py` as `sanso` with `CAP_NET_RAW` (ambient) for ICMP, `TZ=UTC`, `.env` as `EnvironmentFile`, Flask on `0.0.0.0:5000` (same exposure as the old Docker port mapping). SQLite at `data/speedtest.db` (`DATA_DIR` default is the repo's `data/`). Deploy: `./update_and_restart.sh` as `sanso` (git pull, `uv sync`, install unit, restart). Logs: `journalctl -u speedtest-logger`. CI (`.github/workflows/ci.yml`) only lints and tests. Served at `http://pi-nas/speedtest/` through OMV nginx (`deploy/nginx/speedtest.conf`, `X-Forwarded-Prefix` with `ProxyFix`); the UI uses relative URLs.

Until 2026-11-30 it ran as a Docker container (`speedtest-backend`, image built on GitHub Actions for ARM64) because fast-cli needed Node and a headless Chromium (Puppeteer). The Cloudflare test, and now speedtest-cli, are plain Python, so the container was dropped.

## Pitfalls

- ICMP needs raw sockets (`privileged=True` in icmplib): the unit grants `CAP_NET_RAW`. Running `main.py` by hand as a normal user makes the probes fail. `traceroute` is not installed on the Pi; use icmplib (`icmplib.traceroute` works) or `ping -t <ttl>`.
- Never hit the network in tests; `tests/conftest.py` makes any real probe raise.
- Telegram messages use legacy Markdown: escape user-defined names (`reporting.alerts.escape_markdown`).
- Change settings only through `/api/settings`; latency keys are validated in `backend/latency.py`.
- Heartbeat pings (`collector/heartbeat.py`) must never break or slow a speedtest.
