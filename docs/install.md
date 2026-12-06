# Install

Three ways in. Pick the one that matches what you already have.

## Docker (one command)

```sh
docker run -d --name ratefold-for-ynab -p 127.0.0.1:8098:8080 \
  -v ratefold-for-ynab-data:/data ghcr.io/danjustice2/ratefold-for-ynab:latest
```

Open <http://localhost:8098>. `latest` follows `main`; pin a release if you would
rather not track the tip: `ghcr.io/danjustice2/ratefold-for-ynab:0.9.0`.

With Compose, from a checkout:

```sh
git clone https://github.com/danjustice2/ratefold-for-ynab && cd ratefold-for-ynab
docker compose up -d --build
```

The image is built for `linux/amd64` and `linux/arm64`.

## Without Docker

Needs Python 3.10+ and nothing else.

```sh
git clone https://github.com/danjustice2/ratefold-for-ynab
cd ratefold-for-ynab
./scripts/run.sh          # macOS/Linux: creates .venv, installs, opens the browser
scripts\run.cmd           # Windows
```

Or manage it yourself:

```sh
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/ratefold-for-ynab serve --open            # --host 0.0.0.0 to reach it from other devices
```

`serve` runs waitress (a production WSGI server) and prints the URL. There is no
double-clickable app bundle yet; the ladder below Docker is "install Python, run one
script".

### Start on login

```sh
ratefold-for-ynab autostart install     # systemd --user unit / LaunchAgent / Startup folder entry
ratefold-for-ynab autostart status
ratefold-for-ynab autostart remove
```

It writes the right file per platform and, on Linux and macOS, enables it; the service
restarts on failure. `--dry-run` prints the file instead of writing it.

## Where the data lives

| | |
|---|---|
| Docker volume | `ratefold-for-ynab-data`, mounted at `/data` |
| Standalone default | `~/.local/state/ratefold-for-ynab` |
| Override | `--data <dir>` or `YNAB_FX_DATA` |

Inside it: `config.json` (mode 600, holds the encrypted token) and `runs.sqlite3`
(conversion history and notices). Upgraded installs may also still carry the legacy
`secret.key`, which is no longer used once the token is sealed with your password.

## Behind a reverse proxy

Put it behind your own TLS proxy and bind it to localhost. The session cookie marks itself
`Secure` from `X-Forwarded-Proto`, so there is nothing to configure:

```nginx
location / {
    proxy_pass http://127.0.0.1:8098;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

Do not publish the port raw to the internet: the app holds a token that can write to your
budget. One password, one instance — it is built for one person or one household, not as a
multi-user service.

## Upgrading

Pull the new image (or `git pull` and reinstall) and restart. The database migrates itself,
and a token stored by an older version is re-encrypted with your password the next time you
sign in.

## Uninstalling

Remove the container and the volume (`docker rm -f ratefold-for-ynab && docker volume rm
fx-for-ratefold_for_ynab-for-ynab-data`), or delete the data directory. Nothing is written to YNAB beyond the
transactions you converted, and those stay as they are.
