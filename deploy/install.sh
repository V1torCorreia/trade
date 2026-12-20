#!/usr/bin/env bash
# Instala (ou atualiza) o trade numa VM Ubuntu:
#   - venv com uv + TradingAgents fixo no commit testado
#   - corrida diária num timer systemd (seg-sex 21:45 em Lisboa, salta feriados da bolsa US)
#   - trade-resume: 3 min depois de cada arranque da VM acaba a corrida que um reboot tenha cortado
#   - dashboard no pm2, a escutar só em 127.0.0.1:4055 (o Caddy faz o reverse proxy)
#
#   git clone https://github.com/V1torCorreia/trade.git ~/trade && cd ~/trade
#   scp .env para ~/trade/.env
#   bash deploy/install.sh
#
# Variáveis opcionais:
#   RUN_AT="Mon..Fri 21:45 Europe/Lisbon"        quando corre (formato OnCalendar do systemd)
#   RUN_ARGS="--execute --trading-day-only"      argumentos do bridge.run; sem --execute = só simulação
#   RUN_TIMEOUT=12h                              tempo máximo de uma corrida (~11 min por ticker)
# Para atualizar: git pull && bash deploy/install.sh

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TA_REPO="https://github.com/TauricResearch/TradingAgents.git"
TA_COMMIT="9fa1196"
RUN_AT="${RUN_AT:-Mon..Fri 21:45 Europe/Lisbon}"
RUN_ARGS="${RUN_ARGS:---execute --trading-day-only}"
# 21:45 + 12 h = 09:45 em Lisboa, ainda antes da abertura em Nova Iorque (14:30).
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

step "venv (Python 3.13) e dependências"
[ -x .venv/bin/python ] || uv venv -q .venv --python 3.13
uv pip install -q --python .venv -e vendor/TradingAgents alpaca-py pytest
.venv/bin/python -m pytest tests -q

step ".env"
if [ ! -f .env ]; then
  echo "Falta $ROOT/.env (copia o teu com scp; modelo em .env.example). Volta a correr este script depois." >&2
  exit 1
fi
chmod 600 .env
mkdir -p runs

step "timer systemd: trade-run ($RUN_AT; $RUN_ARGS)"
sudo tee /etc/systemd/system/trade-run.service >/dev/null <<EOF
[Unit]
Description=trade: corrida diaria TradingAgents -> Alpaca paper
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
Description=trade: agenda da corrida diaria

[Timer]
OnCalendar=$RUN_AT
# Se a VM estiver desligada à hora marcada, não corre atrasada.
Persistent=false

[Install]
WantedBy=timers.target
EOF

step "retomar depois de reboot: trade-resume"
# Timer com OnBootSec em vez de WantedBy=multi-user.target: um oneshot de horas atrasaria o arranque.
# Sem corrida a meio (ou começada há mais de 20 h) sai logo sem fazer nada.
sudo tee /etc/systemd/system/trade-resume.service >/dev/null <<EOF
[Unit]
Description=trade: retoma a corrida interrompida por um reboot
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
Description=trade: retoma a corrida 3 min depois de cada arranque

[Timer]
OnBootSec=3min

[Install]
WantedBy=timers.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now trade-run.timer
sudo systemctl enable trade-resume.timer
systemctl list-timers trade-run.timer --no-pager

step "dashboard no pm2"
if command -v pm2 >/dev/null 2>&1; then
  pm2 startOrReload deploy/ecosystem.config.js --update-env
  pm2 save
  echo "Para o pm2 arrancar com a VM (uma vez): pm2 startup  -> corre o comando sudo que ele mostrar"
else
  echo "pm2 não encontrado: instala com 'sudo npm i -g pm2' e volta a correr este script." >&2
fi

step "feito"
cat <<EOF
Dashboard:      http://127.0.0.1:4055 (Caddy -> ver deploy/Caddyfile.example)
Próxima corrida: systemctl list-timers trade-run.timer
Logs corrida:   journalctl -u trade-run -f
Logs retomar:   journalctl -u trade-resume
Retomar já:     sudo systemctl start trade-resume   (acaba a última corrida interrompida)
Logs dashboard: pm2 logs trade-dashboard
Correr já:      sudo systemctl start trade-run      (usa: $RUN_ARGS)
Simulação:      .venv/bin/python -m bridge.run
EOF
