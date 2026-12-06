<p align="center"><img src="docs/logo.png" width="96" height="96" alt="Ratefold for YNAB"></p>

<h1 align="center">Ratefold for YNAB</h1>

<p align="center"><strong>Keep a foreign-currency account inside a YNAB budget that only has one currency.</strong></p>

<p align="center">
  <a href="https://github.com/danjustice2/ratefold-for-ynab/pkgs/container/ratefold-for-ynab"><img src="https://img.shields.io/badge/image-ghcr.io-2f6f4f" alt="container image"></a>
  <a href="https://github.com/danjustice2/ratefold-for-ynab/releases"><img src="https://img.shields.io/github/v/release/danjustice2/ratefold-for-ynab?color=2f6f4f" alt="release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-MIT-2f6f4f" alt="MIT"></a>
  <a href="docs/development.md#tests"><img src="https://img.shields.io/badge/tests-121%20offline-2f6f4f" alt="tests"></a>
  <a href="#how-this-was-built"><img src="https://img.shields.io/badge/vibe_coded-yes-b06a2f" alt="vibe coded"></a>
</p>

![The accounts dashboard: two budgets, three accounts, per-account Auto switches](docs/screenshots/dashboard.png)

**[Try it in a browser](https://danjustice2.github.io/ratefold-for-ynab/demo/)** — the real pages with
seeded data. No install, no YNAB connection, nothing saved; it is a static walkthrough, so the
buttons don't do anything.

YNAB gives a budget exactly one currency, so a USD account in a DKK budget has to be written in
DKK. This rewrites each transaction into the budget currency and leaves the original amount and
rate in the memo — so you keep the real purchase, and a second run changes nothing.

It exists because the tool people used for this, `ynab.rmillan.com`, is a 2019 Rails demo with
no licence that asks you to hand a stranger's server a write-capable token for your budget. There
is also a maintained hosted one, [Currency Converter for YNAB](https://fxforyab.davidgrant.ca),
which does the job well — this is for people who would rather the token stayed on their own
machine. Self-hosted, MIT, and the token is encrypted with your password.

**Coming from another converter?** Both existing tools write the same memo marker — rmillan's
`100.00 USD (FX rate: 6.8842)` and the older `CX rate` form, and Currency Converter for YNAB's
`-1,817 JPY (FX rate: 0.0087987)` — so a budget either of them converted shows up as already
converted and is left alone ([details](docs/how-it-works.md#coming-from-another-converter)).

## Quick start

```sh
docker run -d --name ratefold-for-ynab -p 127.0.0.1:8098:8080 \
  -v ratefold-for-ynab-data:/data ghcr.io/danjustice2/ratefold-for-ynab:latest
```

Open <http://localhost:8098>, paste a YNAB personal access token, choose a password, connect a
budget, add the account. Then preview — nothing is written until you press Convert.

No Docker? `./scripts/run.sh` (needs Python 3.10+), and `ratefold-for-ynab autostart install` to keep it
running at login. Full options in **[Install](docs/install.md)**.

## What it does

- **Converts one account at a time**, rewriting transactions into the budget currency and
  recording the original in the memo: `-100.00 USD (FX rate: 6.8842)`
- **Previews everything first** — every row, the converted amount, the net change, and what is
  being skipped and why
- **Converts at the rate of each transaction's own date**, not today's rate applied to last
  year's purchases (ECB history, one request for the whole span)
- **Leaves the risky cases alone**: cross-currency transfers (their two legs are not the same
  number), reconciliation rows, anything already converted, anything marked `skip`
- **Handles splits and fees**: `fee: 3.50` in a memo splits off a fee line into a category you pick
- **Several budgets at once**, each with its own currency and fee category
- **Optional schedule**, and it works on a machine that is only on sometimes — it catches up on
  the next start

![Preview: three transactions would change, with the rate, the converted amounts, and what is skipped](docs/screenshots/preview.png)

## Documentation

| | |
|---|---|
| [Install](docs/install.md) | Docker, Python, start at login, reverse proxy, data location, upgrades |
| [How it works](docs/how-it-works.md) | the memo marker, exact conversion rules, fees, rates and caching, several budgets, rmillan migration |
| [Running it](docs/operations.md) | automatic conversion, the sealed token, notices, troubleshooting, backups, CLI |
| [Development](docs/development.md) | layout, tests, regenerating screenshots, release and mirror process |
| In the app | **Help** explains the rules and links every screen; **Notices** shows anything that went wrong |

## Security, briefly

The token can write to your budget, so it is encrypted with your password using a key that is
never stored; only a signed-in process holds it in memory. After a restart the app is locked
until you sign in, and automatic conversion pauses while locked. There is no password reset that
recovers the token — the worst case is issuing a new one. Behind your own TLS proxy the session
cookie marks itself `Secure`, so there is nothing to configure. Details in
[Running it](docs/operations.md#the-locked-token).

## How this was built

**This is vibe coded.** I designed it, decided the rules, found the bugs and directed an AI
coding agent that wrote most of the code. It is not the output of a team, a review process, or a
security audit.

What that does and does not mean: it has 112 offline tests, including ones written after real
bugs (an inverted exchange rate, a fee scaled by 1/1000), and it has been running against my own
budget. But nobody has audited it line by line, and it holds a token that can write to your
budget. Read the code, or have someone read it, before you trust it with more than a test
budget. Bug reports about anything that smells like AI-shaped overconfidence are welcome.

## Limits

- Fiat only — no crypto, and a pair neither rate feed publishes cannot work.
- No custom/fixed rate override: you get the published daily fix.
- No undo button. The original amount and rate are in the memo; reverting is manual.
- One password, one instance: built for one person or household, not multi-user.

MIT licensed — see [LICENSE](LICENSE) and [SECURITY.md](SECURITY.md). Not affiliated with or
endorsed by YNAB.
