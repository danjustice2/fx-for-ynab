# ynab-fx

[![image](https://img.shields.io/badge/image-ghcr.io%2Fdanjustice2%2Ffxynab-2f6f4f)](https://github.com/danjustice2/fxynab/pkgs/container/fxynab)
[![release](https://img.shields.io/github/v/release/danjustice2/fxynab?color=2f6f4f)](https://github.com/danjustice2/fxynab/releases)
[![license](https://img.shields.io/badge/licence-MIT-2f6f4f)](LICENSE)
[![tests](https://img.shields.io/badge/tests-112%20offline-2f6f4f)](#tests)

**Keep a foreign-currency account inside a YNAB budget that only has one currency.**

YNAB stores exactly one currency per budget. So a USD account in a DKK budget has to
be written in DKK — and this rewrites each transaction into the budget currency while
leaving the original amount and rate in the memo. It is self-hosted, MIT-licensed, and
never asks anyone else's server for access to your budget.

![The accounts dashboard: two budgets, three accounts, per-account Auto switches](docs/screenshots/dashboard.png)

## Why this exists

The tool people used for this, `ynab.rmillan.com`, is a hosted Rails demo app whose
source was last touched in **2019**, carries **no licence**, and — by design — asks you
to hand a stranger's server a token with **write access to your budget**.

This does the same job without that trade: it runs on your machine, the token is
encrypted with your password, and the only outbound requests are to YNAB and two public
rate feeds. There is no account, no telemetry, no OAuth app to register.

Not affiliated with or endorsed by YNAB.

### Coming from ynab-multi-currency (rmillan)?

You can switch mid-stream. rmillan records each conversion in the memo as
`100.00 USD (FX rate: 6.8842)` — sometimes prepended to an existing note, sometimes
appended after ` · ` — and this recognises exactly that marker, including the deprecated
`(CX rate: …)` form it used earlier. Its skip keyword is honoured too: `skip`, `skipped`,
`skip this`.

So on a budget that rmillan has been converting, the first preview here lists those
transactions as **already converted** and leaves them alone. Add the account, check the
preview, then stop the old service. Nothing is re-converted, and nothing is converted twice.

## What it does

- **Convert a foreign account into the budget's currency**, transaction by transaction,
  recording the original in the memo — and skipping anything already converted, so a
  second run is a no-op.
- **Preview before writing.** Every change is shown with the rate, the converted amount,
  the net effect, and a list of what is deliberately being left alone.
- **Several budgets at once**, each with its own currency and fee category.
- **Automatic conversion** on a schedule, including at startup for machines that are not
  always on.
- **Tells you when something is wrong** — failures and rate-feed problems appear on every
  page, not just in a log file.

## Install

### Docker (one command)

```sh
docker run -d --name ynab-fx -p 127.0.0.1:8098:8080 \
  -v ynab-fx-data:/data ghcr.io/danjustice2/fxynab:latest
```

Then open <http://localhost:8098>. `docker compose up -d` works too if you cloned the
repo; the image is built for `linux/amd64` and `linux/arm64` on every release.

### Without Docker

Needs Python 3.10+ and nothing else:

```sh
git clone https://github.com/danjustice2/fxynab
cd fxynab
./scripts/run.sh          # macOS/Linux — creates .venv, starts, opens the browser
scripts\run.cmd           # Windows
```

Or, if you would rather manage it yourself:

```sh
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/ynab-fx serve --open          # --host 0.0.0.0 to reach it from other devices
.venv/bin/ynab-fx autostart install     # start at login: systemd --user / LaunchAgent / Startup
```

Data lives in `~/.local/state/ynab-fx` by default (`--data <dir>` or `YNAB_FX_DATA` moves
it). There is no double-clickable app bundle yet — that is the next step, not something
to pretend exists.

## First run

1. Paste a **YNAB personal access token** — YNAB → *Account Settings* →
   *Developer Settings* → *New Token*. It is encrypted with the password you choose
   right there and never shown again.
2. **Budgets → Connect** one or more budgets. Their currency is read from YNAB, so you
   are not asked.
3. **Add account** → pick the account, then the currency its transactions are really
   entered in. That is the account's currency, not the budget's.
4. **Preview** → check the table. **Convert** writes it.

![Preview: three transactions would change, with the rate, the converted amounts, and what is skipped](docs/screenshots/preview.png)

## How the conversion works

```
amount :  -688.42 DKK      (1 USD = 6.8842 DKK)
memo   :  -100.00 USD (FX rate: 6.8842)
```

The memo is the marker as well as the record: anything carrying `(FX rate: …)` is
skipped. That is what makes it safe to press Convert repeatedly, or to let a schedule
run it every few hours.

| | |
|---|---|
| **Converted** | ordinary transactions, and transfers between accounts in the same foreign currency |
| **Left alone** | anything already converted, anything with `skip` or `(skipped)` in the memo, reconciliation and starting-balance rows, zero-amount rows, and **transfers to an account in a different currency** |
| **Splits** | converted line by line at the same rate, rounding absorbed by the last line so the parts still sum to the parent |
| **Fees** | write `fee: 3.50` in the memo (whole units, account currency) and it splits off a fee line into the category you chose |

Cross-currency transfers are the one that matters: the two legs of a DKK↔USD transfer are
not the same number, so converting either side would corrupt the pair. Neither is touched.

## Screenshots

**Budgets** — connect as many as you like; each keeps its own currency and fee category.

![Budgets page: connected budgets and the ones available from YNAB](docs/screenshots/budgets.png)

**Help** — the app explains itself. `/help` covers the rules, the rate sources, what to
do when a run reports failures, and what it deliberately does not do.

![The in-app help page](docs/screenshots/help.png)

## Rates

Two sources, and the UI always says which one was used:

- **ECB reference rates** — about 30 currencies, via [Frankfurter](https://frankfurter.dev/),
  no key, no quota
- **daily market rates** for everything else — 166 currencies in total, via
  [currency-api](https://github.com/fawazahmed0/currency-api), MIT, no key

Rates are always *base units per one unit of the account currency* (`1 USD = 6.9190 DKK`).
Both feeds publish once per business day, so each pair is cached for **12 hours** — a burst
of conversions, or four accounts in one currency, costs a single request. A preview older
than a 20% rate move is refused rather than written, so a stale tab cannot convert at a
rate nobody looked at. If a feed is down, the last cached rate is used and a warning
appears in the UI.

## Automatic conversion

Two switches: a **schedule** in Settings (off / 15 min / hourly / 6 h / 12 h / daily) and a
per-account **Auto** toggle. Both have to be on.

The check runs at startup and every 30 seconds and asks *"has the interval elapsed since the
last automatic pass?"* — not *"has the app been up for N hours?"*. So a laptop opened for ten
minutes a day still converts, on the first start after the interval passed. The interval
means **no more often than N hours**. With the schedule off, a green Auto switch says so
loudly instead of doing nothing quietly.

## Security model

The token can write to your budget, so:

- it is **encrypted with your password** (scrypt-derived key, never written to disk); only a
  running, signed-in process holds it in memory
- a copy of the data directory is useless without the password
- after a restart the app is **locked until you sign in**, and automatic conversion pauses
  while locked (it says so in Notices)
- there is no password reset that recovers the token — worst case you issue a new YNAB token
- one password, one instance: it is built for one person or one household, not multi-user
- put it behind your own TLS proxy; the session cookie marks itself `Secure` from
  `X-Forwarded-Proto`, so there is nothing to configure

If you need unattended conversion after a reboot, set `YNAB_TOKEN` in the container
environment: read at startup, never stored — but readable by anything that can inspect the
container. Your trade-off to make.

## Command line

Same config, same run log, so you can set it up in the browser and script it afterwards.

```sh
ynab-fx serve --open                    # run the web app without Docker
ynab-fx autostart install|status|remove # start at login
ynab-fx init --token <pat> --plan <id>  # config without the UI
ynab-fx accounts                        # account ids per budget
ynab-fx rates --base DKK
ynab-fx plan --account <id> --currency USD   # read-only preview
ynab-fx apply --dry-run
ynab-fx apply
```

The sealed token prompts for the password (or takes `YNAB_FX_PASSWORD`).

## Images and releases

`ghcr.io/danjustice2/fxynab` is built by GitHub Actions on every push to `main` and every
`v*` tag: `latest` follows `main`, tags get `0.7.1` / `0.7` style versions. Pin a version
rather than tracking the tip if you want stability.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests
```

112 tests, no network and no YNAB account needed: the conversion rules and engine run
against a fake budget, and every route is exercised through Flask's test client — setup,
login, CSRF, budgets, accounts, preview, convert, the rate-direction guard, the stale-rate
guard, auto-sync, notices, and the password-sealed token.

One test exists because a version of this shipped multiplying by `DKK→USD` (0.14453)
instead of `USD→DKK` (6.9190): every amount came out ~48× too small, and it was invisible
because there happened to be no pending rows. If you touch the rate plumbing, keep
`test_rate_direction_is_base_per_unit` honest.

## Limits

- Fiat only — no crypto, and a pair neither feed publishes cannot work.
- No custom/fixed rate override: you get the published daily fix.
- No undo button. The original amount and rate are in the memo; reverting is manual.
- Personal access tokens only, no OAuth app — that is what keeps it a single container with
  no registration.

## Contributing

Issues and pull requests: <https://github.com/danjustice2/fxynab>. Development happens on a
private Gitea and is mirrored to GitHub, so please open issues and PRs on GitHub.
Screenshots are regenerated from a seeded demo instance with
`python scripts/screenshots.py`, so they cannot drift from the UI.

## Licence

MIT — see [LICENSE](LICENSE). Security notes in [SECURITY.md](SECURITY.md).
