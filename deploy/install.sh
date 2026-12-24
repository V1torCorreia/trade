#!/usr/bin/env bash
# Installs (or updates) trade on an Ubuntu VM:
#   - venv with uv + TradingAgents pinned to the tested commit
#   - daily run on a systemd timer (Mon-Fri 21:45 Lisbon time, skips US market holidays)
#   - trade-resume: 3 min after each VM boot it finishes the run a reboot may have cut short
#   - dashboard on pm2, listening on 127.0.0.1:4055 only (Caddy does the reverse proxy)
#
#   git clone https://github.com/V1torCorreia/trade.git ~/trade && cd ~/trade
#   scp .env to ~/trade/.env
#   bash deploy/install.sh
#
# Optional variables:
#   RUN_AT="Mon..Fri 21:45 Europe/Lisbon"        when it runs (systemd OnCalendar format)
#   RUN_ARGS="--execute --trading-day-only"      bridge.run arguments; without --execute = dry run only
#   RUN_TIMEOUT=12h                              max duration of a run (~11 min per ticker)
# To update: git pull && bash deploy/install.sh

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TA_REPO="https://github.com/TauricResearch/TradingAgents.git"
TA_COMMIT="9fa1196"
RUN_AT="${RUN_AT:-Mon..Fri 21:45 Europe/Lisbon}"
RUN_ARGS="${RUN_ARGS:---execute --trading-day-only}"
# 21:45 + 12 h = 09:45 Lisbon time, still before the New York open (14:30).
RUN_TIMEOUT="${RUN_TIMEOUT:-12h}"
RUN_USER="$(id -un)"
cd "$ROOT"

step() { printf '\n==> %s\n' "$*"; }

step "uv"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi
uv --version

step "TradingAgents @ $TA_COMMIT"
if [ ! -d vendor/TradingAgents/.git ]; then
  git clone -q "$TA_REPO" vendor/TradingAgents
fi
git -C vendor/TradingAgents fetch -q origin
git -C vendor/TradingAgents -c advice.detachedHead=false checkout -q "$TA_COMMIT"

step "venv (Python 3.13) and dependencies"
[ -x .venv/bin/python ] || uv venv -q .venv --python 3.13
uv pip install -q --python .venv -e vendor/TradingAgents alpaca-py pytest
.venv/bin/python -m pytest tests -q

step ".env"
if [ ! -f .env ]; then
  echo "$ROOT/.env is missing (copy yours with scp; template in .env.example). Run this script again afterwards." >&2
  exit 1
fi
chmod 600 .env
mkdir -p runs

step "timer systemd: trade-run ($RUN_AT; $RUN_ARGS)"
sudo tee /etc/systemd/system/trade-run.service >/dev/null <<EOF
[Unit]
Description=trade: daily TradingAgents run -> Alpaca paper
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
User=$RUN_USER
WorkingDirectory=$ROOT
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONIOENCODING=utf-8
ExecStart=$ROOT/.venv/bin/python -m bridge.run $RUN_ARGS
TimeoutStartSec=$RUN_TIMEOUT
Nice=10
EOF
sudo tee /etc/systemd/system/trade-run.timer >/dev/null <<EOF
[Unit]
Description=trade: daily run schedule

[Timer]
OnCalendar=$RUN_AT
# If the VM is off at the scheduled time, it doesn't run late.
Persistent=false

[Install]
WantedBy=timers.target
EOF

step "resume after reboot: trade-resume"
# Timer with OnBootSec instead of WantedBy=multi-user.target: a oneshot lasting hours would delay boot.
# With no run left halfway (or one started more than 20 h ago) it exits right away without doing anything.
sudo tee /etc/systemd/system/trade-resume.service >/dev/null <<EOF
[Unit]
Description=trade: resumes the run interrupted by a reboot
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
User=$RUN_USER
WorkingDirectory=$ROOT
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONIOENCODING=utf-8
ExecStart=$ROOT/.venv/bin/python -m bridge.run --resume
TimeoutStartSec=$RUN_TIMEOUT
Nice=10
EOF
sudo tee /etc/systemd/system/trade-resume.timer >/dev/null <<EOF
[Unit]
Description=trade: resumes the run 3 min after each boot

[Timer]
OnBootSec=3min

[Install]
WantedBy=timers.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now trade-run.timer
sudo systemctl enable trade-resume.timer
systemctl list-timers trade-run.timer --no-pager

step "dashboard on pm2"
if command -v pm2 >/dev/null 2>&1; then
  pm2 startOrReload deploy/ecosystem.config.js --update-env
  pm2 save
  echo "To start pm2 with the VM (once): pm2 startup  -> run the sudo command it prints"
else
  echo "pm2 not found: install it with 'sudo npm i -g pm2' and run this script again." >&2
fi

step "done"
cat <<EOF
Dashboard:      http://127.0.0.1:4055 (Caddy -> see deploy/Caddyfile.example)
Next run:       systemctl list-timers trade-run.timer
Run logs:       journalctl -u trade-run -f
Resume logs:    journalctl -u trade-resume
Resume now:     sudo systemctl start trade-resume   (finishes the last interrupted run)
Dashboard logs: pm2 logs trade-dashboard
Run now:        sudo systemctl start trade-run      (uses: $RUN_ARGS)
Dry run:        .venv/bin/python -m bridge.run
EOF
