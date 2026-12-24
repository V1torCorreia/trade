// Dashboard on pm2. Listens on 127.0.0.1:4055 only; Caddy does the reverse proxy (deploy/Caddyfile.example).
//   pm2 startOrReload deploy/ecosystem.config.js && pm2 save
const path = require("path");
const root = path.resolve(__dirname, "..");

module.exports = {
  apps: [
    {
      name: "trade-dashboard",
      cwd: root,
      script: path.join(root, ".venv/bin/python"),
      args: "-m bridge.dashboard --no-browser --port 4055",
      interpreter: "none",
      autorestart: true,
      restart_delay: 5000,
      max_memory_restart: "300M",
      env: { PYTHONUNBUFFERED: "1", PYTHONIOENCODING: "utf-8" },
    },
  ],
};
