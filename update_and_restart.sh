#!/bin/bash
# Run as the service user (not with sudo) from the repository root.
set -euo pipefail

cd "$(dirname "$0")"
UV="${UV:-$HOME/.local/bin/uv}"

echo "Pulling latest changes from git..."
git pull --ff-only

echo "Syncing dependencies..."
"$UV" sync --frozen --no-dev

echo "Installing systemd unit..."
sudo install -m 644 deploy/speedtest-logger.service /etc/systemd/system/speedtest-logger.service
sudo systemctl daemon-reload
sudo systemctl enable speedtest-logger >/dev/null

echo "Restarting service..."
sudo systemctl restart speedtest-logger
sleep 3
systemctl is-active speedtest-logger
