# FlipTrack desktop

A Tauri window around the web app, with the server running as a systemd user service. Since the switch-over
(2026-12-18) it is the live FlipTrack: http on port 8092, https on 8443 (for the phone camera), set in
`~/.config/fliptrack/env` (`FLIPTRACK_HOST`, `FLIPTRACK_PORT`, `FLIPTRACK_HTTPS_PORT`). The Docker FlipTrack is
kept, stopped, as a fallback. A new install without that env file still starts on `127.0.0.1:8093`.

With ufw on, phones need both ports allowed from your network:

    sudo ufw allow from 192.168.1.0/24 to any port 8092 proto tcp
    sudo ufw allow from 192.168.1.0/24 to any port 8443 proto tcp

### Going back to Docker

Never run both: each would have its own data.

    systemctl --user disable --now fliptrack
    cd ~/Projects/fliptrack
    docker compose up -d

Docker still has the data as it was at the switch. Anything entered in the app after that is in
`~/.local/share/fliptrack/data` and has to be copied back first (Settings, Data & backup: full export, then restore).

Commands below work in fish, from the repository root.

## Install or update

    desktop/install.sh

No sudo. Needs `uv`, `cargo` and the Tauri/WebKitGTK build libraries. Re-running updates the
program and restarts the service. Data, config and the env file are never overwritten.
The first install copies `data/` and `config/` from `/home/box/Projects/fliptrack`; to use
another folder:

    env FLIPTRACK_SOURCE=/path/to/fliptrack desktop/install.sh

The desktop app has its own look (left rail, Home and Deals screens, starfield). The service and
`run-trial.sh` turn it on with `FLIPTRACK_UI=orbit`; the Docker web version doesn't set it and is
unchanged. The starfield can be switched off under Settings.

## Uninstall

    desktop/uninstall.sh

Keeps the data, config, window sign-in and env file.

## Where things are

| What | Path |
|---|---|
| Program | `~/.local/share/fliptrack/{app,venv,bin}` |
| Data and config | `~/.local/share/fliptrack/{data,config}` |
| Host, port, time zone | `~/.config/fliptrack/env` |
| Service | `~/.config/systemd/user/fliptrack.service` |
| Launcher | `~/.local/bin/fliptrack-desktop` |

After editing the env file:

    systemctl --user restart fliptrack

## Status and logs

    systemctl --user status fliptrack
    journalctl --user -u fliptrack -e

## Development

    desktop/run-trial.sh           # trial window on a throwaway copy
    desktop/run-trial.sh --probe   # automated window checks
    desktop/test-install.sh        # install and uninstall in a temporary HOME

## Lead feed (no n8n)

`./desktop/install-leads.sh` runs `app/fliptrack/feeds/poll.js` every 5 minutes from a systemd user timer: AgentMail
alert emails go to FlipTrack on port 8092. The keys are in `~/.config/fliptrack/leads.env` (chmod 600), copied once
from n8n and never overwritten. Rerun the script after changing `alerts.js` or `poll.js`. If you make a new leads
token in FlipTrack, put it in that file. Log: `journalctl --user -u fliptrack-leads -n 20`. Turn the n8n workflow
"FlipTrack: Kijiji + Craigslist leads" off so there is only one feed.
