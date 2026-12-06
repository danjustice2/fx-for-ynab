# ynab-fx

Keep foreign-currency accounts inside a YNAB budget that has only one currency.

YNAB gives a budget exactly one currency, so a USD account in a DKK budget has to
be stored in DKK. This rewrites each transaction into the budget currency and
records what it used to be in the memo:

```
amount : converted, in the budget currency
memo   : "301.01 USD (FX rate: 6.4214)"
```

That memo is the marker, not just a note: anything carrying `(FX rate: …)` is
skipped, so a transaction can never be converted twice. Run it as often as you
like — a second run is a no-op.

Runs as a small web app in a container, and as a CLI. Both use the same engine.

Public home: <https://github.com/danjustice2/fxynab>. Development happens on a
private Gitea and is mirrored there; issues and pull requests belong on GitHub.

## Why this exists

YNAB still only supports one currency per budget. The service people used for
this, `ynab.rmillan.com`, is a hosted Rails demo app whose source was last
touched in 2019, has no licence, and asks you to hand a stranger's server a
token with write access to your budget.

This is the same idea, self-hosted, MIT-licensed, single container, no account
and no OAuth registration: paste a personal access token, choose a password,
pick the accounts. Your token never leaves your machine except to call YNAB
itself.

Not affiliated with or endorsed by YNAB.

## Quick start

The fastest path is the published image:

```sh
docker run -d --name ynab-fx -p 127.0.0.1:8098:8080 \
  -v ynab-fx-data:/data ghcr.io/danjustice2/fxynab:latest
```

Or from source:

```sh
git clone https://github.com/danjustice2/fxynab
cd fxynab
docker compose up -d --build
```

Open <http://localhost:8098> and:

1. Paste a **YNAB personal access token** (YNAB → *Account Settings* →
   *Developer Settings* → *New Token*).
2. Choose a password for the app.
3. **Budgets** → connect one or more budgets. Each budget's own currency is
   detected from YNAB, not asked for, and each keeps its own fee category.
4. **Add account** → pick the foreign-currency account (grouped by budget), pick
   the currency it is really kept in, and optionally a start date. Everything can
   be edited later from the account card, including the currency, so nothing here
   requires a config file.
5. **Preview** → the table shows every transaction that would change, at the
   day's ECB rate. **Convert** writes them.

Nothing is written to YNAB until you press Convert on a preview you have seen.

Without compose:

```sh
docker build -t ynab-fx .
docker run -d --name ynab-fx -p 127.0.0.1:8098:8080 -v ynab-fx-data:/data ynab-fx
```

## The web UI

- **Accounts** — one section per connected budget, headed with its name and
  currency, so two budgets never blur together. Each card: currency, last run,
  *Preview*, *Edit*, *Auto on/off*, *Remove*. Removing only forgets the mapping;
  YNAB is untouched.
- **Budgets** — connect or disconnect budgets. Disconnecting forgets that
  budget's account mappings and leaves the others alone.
- **Preview** — date, payee, memo, original amount, converted amount, net change,
  and a count of what is being left alone and why.
- **Runs** — every conversion with its rate, counts and per-transaction errors.
- **Settings** — budget currency, category for fee lines, replace token, change
  password.

The app holds a token that can write to your budget, so it is deliberately
single-user: one password, one budget, no registration, no sharing.
Put it behind your own TLS reverse proxy; the session cookie marks itself Secure
when the request arrives over https (`X-Forwarded-Proto`), so there is nothing to
configure. Compose binds it to `127.0.0.1` on purpose — do not publish it raw.

## What is converted, and what is not

- **skipped**: `skip` or `(skipped)` in the memo, anything already carrying the
  FX marker, reconciliation and starting-balance adjustments, zero-amount rows,
  and **transfers to an account in a different currency** — the two legs of a
  DKK↔USD transfer are not the same number and converting either one corrupts it
- **converted**: everything else, including transfers *within* the same
  currency, because both legs really are in that currency
- **splits** are converted line by line at the same rate, with the rounding
  remainder absorbed by the last line, so the parts still sum to the parent
- **fees**: write `fee: 3.50` (whole units, in the account's own currency) in the
  memo and the transaction is split into the converted amount minus the fee plus
  a fee line in the category chosen in Settings. The fee is scaled from units to
  milliunits, so 3.50 USD at 6.8842 becomes 24.095 DKK. A fee noted on a transfer
  is reported instead of split, because YNAB does not allow splits on transfers.

## Several budgets at once

A budget is the unit of currency: YNAB stores one currency per budget, so a
budget's currency and its fee category live with that budget, not with the
instance. Connect as many as you like from **Budgets**; the dashboard groups
accounts under each one, and `apply` walks them all.

The one thing to keep straight: a YNAB account belongs to exactly one budget, so
account ids are only meaningful inside theirs. That is why the mapping sits under
the budget and why disconnecting a budget drops its mappings.

## Currencies and rates

Every currency in the picker can be converted. There are two rate sources and
the UI always says which one was used:

- **ECB reference rates** (about 30 currencies, via
  [Frankfurter](https://frankfurter.dev/), no key, no quota) — these are the
  authoritative daily fixes
- **daily market rates** for everything else (166 currencies in total, via
  [currency-api](https://github.com/fawazahmed0/currency-api), MIT, no key) —
  shown as `daily market rate` on the preview and stored as the source in the
  run log, so a converted transaction can always be told apart from an ECB one

Rates are always *base units per one unit of the account currency* —
`1 USD = 6.9190 DKK`. A preview older than a 20% rate move is refused rather
than written, so a stale tab cannot convert at a rate nobody looked at.

Both feeds publish once per business day, so each currency pair is cached for
**12 hours**: a conversion burst, or four accounts in the same currency, costs
one HTTP request, not one per transaction. The currency list is cached for a day.
If a feed is unreachable the last cached rate is used rather than failing the
page, and its date is on the preview.

## Command line

The CLI works on the same config and the same run log, so you can set the
container up in the browser and script it afterwards.

```sh
python3 ynab_fx.py init --token <pat> --plan <budget id>   # optional: config without the UI
python3 ynab_fx.py accounts                               # ids to map
python3 ynab_fx.py rates --base DKK
python3 ynab_fx.py plan  --account <id> --currency USD    # read-only preview
python3 ynab_fx.py apply --dry-run
python3 ynab_fx.py apply
```

`--data <dir>` (or `$YNAB_FX_DATA`) points at a different data directory; inside
the container that is `/data`.

Mapping an account is a line in `config.json` — either `"<id>": "USD"` or
`"<id>": {"currency": "USD", "auto": true, "since": "2026-01-01"}`.

## Automatic conversion

Settings → *Automatic conversion*: off, every 15 minutes, hourly, 6/12-hourly or
daily. Then switch *Auto* on per account from the Accounts page. Both live in the
web UI — nothing to edit in a file, no container restart when you change the
interval, and `off` means nothing converts without you pressing the button.

**The switch needs a schedule.** With the schedule set to off, turning an account
to Auto is accepted — the switch keeps your intent — but you are sent to Settings
with a warning, and the dashboard keeps saying that those accounts will never run
until a schedule exists. The same warning appears if the schedule is later set
back to off, so a green switch is never a silent no-op.

**Running it only when you use it works.** The check runs at startup and every 30
seconds, and it is based on the time since the last automatic pass — not on
uptime. So a laptop opened for ten minutes a day still converts, on the first
start after the interval has elapsed. The interval therefore means "no more often
than N hours", not "N hours of uptime". A restart with nothing elapsed does
nothing, because the last pass is in the run log.

The container runs a single gunicorn worker on purpose: more than one process
would mean more than one scheduler.

## Without Docker

For a laptop or desktop, one command — no Docker, no build step:

```sh
./scripts/run.sh          # macOS/Linux; creates .venv and opens the browser
scripts\run.cmd           # Windows
```

It needs Python 3.10+ and nothing else. Under the hood that is:

```sh
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/ynab-fx serve --open          # --host 0.0.0.0 to reach it from other devices
```

`serve` uses waitress (a production WSGI server, cross-platform) and prints the URL.
Your data lives in `~/.local/state/ynab-fx` by default; `--data <dir>` or
`YNAB_FX_DATA` moves it.

### Start on login

```sh
ynab-fx autostart install     # systemd --user unit / LaunchAgent / Startup folder
ynab-fx autostart status
ynab-fx autostart remove
```

It writes the right file for your platform and, on Linux and macOS, enables it. The
service restarts on failure. Add `--dry-run` to see the file first.

## Running it from source (server, gunicorn)

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
YNAB_FX_DATA=./data .venv/bin/gunicorn --bind 127.0.0.1:8098 --workers 1 --threads 8 wsgi:app
```

## Image

`ghcr.io/danjustice2/fxynab` is built by the workflow in
`.github/workflows/image.yml` on every push to `main` and on every `v*` tag:
`latest` follows `main`, and tags get `0.7.0` / `0.7` / `0.7.0` style versions.
To use a version rather than the tip, pin it: `ghcr.io/danjustice2/fxynab:0.7.0`.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests
```

51 tests, no network and no YNAB account needed: the conversion rules and the
engine run against a fake budget, and every web route is exercised through
Flask's test client — setup, login, CSRF, adding an account, preview, convert,
the rate-direction guard, the stale-rate guard, auto-sync, and the token being
encrypted at rest.

The rate-direction test exists because a version of this shipped that multiplied
by `DKK→USD` (0.14453) instead of `USD→DKK` (6.9190): every amount came out ~48×
too small, and it was invisible because there happened to be no pending rows to
convert. If you touch the rate plumbing, keep that test honest.

## Data and backups

The volume (`/data`) holds `config.json` (mode 600), `runs.sqlite3`, and — until
you have signed in once on this version — the legacy `secret.key`.

The YNAB token is **encrypted with your password**, using a scrypt-derived key
that is never written to disk. Only a running, signed-in process holds the
decrypted token in memory. That means:

- a copy of the data directory is useless without the password
- **after a restart the app is locked until you sign in** — and automatic
  conversion cannot run in that window, because the token is not in memory
- there is no password reset that recovers the token: nobody, including you, can
  decrypt it without the password. Worst case you issue a new YNAB token and enter
  it again

If you need unattended automatic conversion after a reboot, set `YNAB_TOKEN` in
the container's environment instead: it is read at startup and never stored, but
it is also readable by anything that can inspect the container. That is the
trade-off, and it is yours to make. Installs upgraded from an earlier version are
sealed automatically the next time you sign in.

## Limits

- Crypto tokens are deliberately not offered; the picker is fiat only.
- Personal access tokens only, no YNAB OAuth app. For self-hosting that is the
  point: no client secret, no redirect URI, no registration.
- There is no undo button. The original amount and rate are in the memo, but
  reverting is manual.
- No custom/fixed rate override yet: the rate is the published daily fix, not a
  rate you type in.

## Licence

MIT. See [LICENSE](LICENSE). Security notes in [SECURITY.md](SECURITY.md).
