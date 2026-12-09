# 🚀 Speedtest Logger

A self-hosted, automated internet performance monitor with a modern dashboard and Telegram reporting.

---

## ✨ Features

- **Automated Monitoring**: Scheduled speedtests against Ookla speedtest.net servers using the [speedtest-cli](https://github.com/sivel/speedtest-cli) library, anchored at minute 36 of the day (default every 60 min at :36, off the top of the hour; the interval is set in Settings). The server is the lowest-latency one from a fixed list in `collector/ookla.py` (Madrid and Palma), because speedtest.net's automatic selection places a Starlink CGNAT address in the wrong country. A run takes about 20 s and moves about 410 MB down and 75 MB up on a 400/50 Mb/s line. Results are not shared on speedtest.net. If the test fails with a network error it is retried once 2 minutes later.
- **Latency Monitor**: SmokePing-style probing every minute (ICMP, 10 pings per target) of your router, ISP gateway and internet hosts. Tracks latency, jitter and packet loss, shows latency under load during speedtests, diagnoses where a problem is (LAN, ISP access line, upstream, one destination) and reports outages on Telegram after the connection recovers.
- **ISP tracking**: Each test records the ISP name set in Settings, so history stays attributable after you switch provider (the first migration labels existing tests `ibred`).
- **Fast Dashboard**: Lightweight web UI served by the backend itself, with plan-vs-actual readouts, interactive charts, light and dark themes, and CSV export.
- **Professional Reporting**: Modular reporting system with built-in **Telegram** notifications for 24-hour summaries.
- **Dynamic Configuration**: Change your test intervals directly from the web UI without restarting the service.
- **Privacy & Security**: Secure management of sensitive tokens using environment variables (`.env`).
- **Full API Documentation**: Interactive **Swagger UI** for developers at `/apidocs`.
- **Persistent Storage**: Data is safely stored in a local SQLite database in `data/`.

## 🛠️ Tech Stack

- **Language**: [Python 3.14.2+](https://www.python.org/)
- **Backend API**: [Flask](https://flask.palletsprojects.com/) + [SQLAlchemy](https://www.sqlalchemy.org/)
- **Frontend**: Plain HTML, CSS and JavaScript (no build step) with [uPlot](https://github.com/leeoniya/uPlot) for charts
- **Scheduling**: [APScheduler](https://apscheduler.readthedocs.io/)
- **Package Manager**: [uv](https://github.com/astral-sh/uv) (Extremely fast, deterministic builds)
- **Service**: systemd unit running `uv run` (no container, no image build)

---

## 🚀 Quick Start

### 1. Prerequisites
- Linux with systemd and [uv](https://github.com/astral-sh/uv) installed for the service user (`~/.local/bin/uv`). uv installs Python 3.14 itself.

### 2. Configure Environment
Copy the example environment file and add your Telegram bot token:
```powershell
cp .env.example .env
```
Edit `.env`:
```env
TELEGRAM_BOT_TOKEN=your_token_from_botfather
```

Optional: set `HEARTBEAT_URL` to a [heartbeat-monitor](https://github.com/JSansoP/heartbeat-monitor) ping URL (for example `http://10.8.0.1/heartbeat/ping/speedtest`, the VPS over WireGuard). After every speedtest the backend pings it, or `<url>/fail` when the test errors (speedtest-cli error, database). A run that fails twice with a network error (timeouts on a flaky link) sends nothing, so the check's grace absorbs a single missed run; set the grace above one period. Pings use a 5 s timeout and failures are only logged, so the speedtest never depends on the monitor.

### 3. Install and run as a systemd service
Clone the repository to `/home/sanso/projects/speedtest-logger` (or adjust `User` and the paths in `deploy/speedtest-logger.service`), then run as that user:
```bash
./update_and_restart.sh
```
The script pulls, runs `uv sync --frozen --no-dev`, installs and enables the unit and restarts it. The service runs as an unprivileged user with only `CAP_NET_RAW` (for ICMP), `TZ=UTC`, and keeps the SQLite database in `data/` (override with `DATA_DIR`). Logs: `journalctl -u speedtest-logger`.

Local run without systemd: `uv run python main.py` (ICMP probes need root or `CAP_NET_RAW`).

---

## 📊 Usage

### 🖥️ Dashboard
Access the dashboard at:  
👉 [**http://localhost:5000**](http://localhost:5000)

- **Dashboard**: View latest stats and historical trends.
- **History**: Browse and sort every recorded speedtest.
- **Reports**: Set up your Telegram notifications.
- **Latency**: Per-target readouts, a diagnosis, one chart per target (median line, min-max band, loss markers, speedtest runs) and the outage list.
- **Settings**: Adjust the test frequency (default 60 min), latency thresholds and alerts, and manage the latency targets.

### 📡 Latency monitor
Targets are stored in the database and edited in Settings. Defaults, created on first start: Router `192.168.50.1` (LAN), ISP gateway `5.180.229.90` (ISP access), Cloudflare `1.1.1.1` and Google `8.8.8.8` (internet), VPS `10.8.0.1` (VPN, the WireGuard hub). Change them to match your network. To find your ISP gateway, run a traceroute from the host and pick the first hop beyond the router that answers pings.

- Probing needs raw ICMP sockets: the systemd unit grants `CAP_NET_RAW` through `AmbientCapabilities`.
- Raw samples are kept for 90 days, hourly rollups forever.
- Outage reports and sustained packet loss alerts go to the chats of your enabled Telegram reports. An outage is two consecutive rounds with 100% loss on every internet target; the message is sent after recovery. Thresholds are in Settings.
- Endpoints: `/api/latency`, `/api/latency/summary`, `/api/latency/outages`, `/api/latency/targets` (see `/apidocs`).

### Serving under a subpath (e.g. `http://pi-nas/speedtest/`)
The UI uses relative URLs and honors `X-Forwarded-Prefix`, so it can sit behind a reverse proxy at any path.
For openMediaVault, copy the included nginx snippet into OMV's custom include folder:
```bash
sudo cp deploy/nginx/speedtest.conf /etc/nginx/openmediavault-webgui.d/
sudo nginx -t && sudo systemctl reload nginx
```
OMV regenerates its own nginx config but keeps files in that folder.

### 🔌 API Documentation (Swagger)
For developers or integration:  
👉 [**http://localhost:5000/apidocs**](http://localhost:5000/apidocs)

### 🩺 Debugging
Check the real-time state of the background scheduler:  
👉 [**http://localhost:5000/api/debug/scheduler**](http://localhost:5000/api/debug/scheduler)

---

## 📁 Project Structure

```text
├── frontend/             # Web UI (index.html, app.js, app.css, vendored uPlot and font)
├── backend/
│   ├── api.py            # Flask REST API & Swagger UI
│   ├── latency.py        # Latency settings, states, diagnosis, summary
│   ├── latency_api.py    # /api/latency endpoints
│   ├── database.py       # SQLAlchemy Connection & SQLite
│   └── models.py         # Database Schema
├── collector/
│   ├── ookla.py          # Bandwidth test against Ookla servers (speedtest-cli)
│   ├── heartbeat.py      # Optional pings to heartbeat-monitor
│   ├── latency.py        # Probe rounds, rollups, outage tracking, alerts
│   ├── probe.py          # ICMP probing layer (icmplib)
│   ├── scheduler.py      # Background APScheduler Logic
│   └── worker.py         # Speedtest Execution Logic
├── reporting/
│   ├── alerts.py         # Telegram outage and packet loss alerts
│   ├── manager.py        # Report Dispatcher
│   └── providers/        # (e.g., Telegram)
├── CLAUDE.md             # Architecture notes and design decisions
├── deploy/               # systemd unit and OMV nginx snippet
├── update_and_restart.sh # Pull, sync and restart the systemd service
└── pyproject.toml        # uv Dependency Manifest
```

## 📜 License
This project is provided "as is" for monitoring personal home internet performance. Feel free to fork and expand!

## 🧪 Development
```powershell
uv sync
uv run pytest
uv run ruff check .
```
