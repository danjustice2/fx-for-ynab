# Security

This app holds a YNAB personal access token, which can read and write the budget
it belongs to. Treat the data volume accordingly.

## What it stores, and where

- `config.json` — settings, password hash, and the YNAB token **encrypted** with
  `secret.key`
- `secret.key` — the Fernet key, in the same directory (mode 600)
- `runs.sqlite3` — conversion history, no token, no budget contents

The volume as a whole is therefore the secret: `secret.key` beside `config.json`
is not extra protection against someone who can read the directory, only against
a leaked copy of `config.json` alone. Back it up whole and store the backup like
the token itself.

## Exposure

- Bind it to localhost or your LAN and put a TLS reverse proxy in front;
  the bundled compose publishes `127.0.0.1:8098` on purpose.
- Serving over https is detected from `X-Forwarded-Proto`, and the session cookie
  is marked Secure automatically — there is no flag to set.
- The `/setup` page is only open until the first password is set. Claim the
  instance before you expose the port.
- One password, one budget, no user accounts: this is not a multi-tenant app and
  should not be shared between people who do not already share a budget.

## Provenance

This code is AI-assisted ("vibe coded"): the design and review decisions are human, most of the
implementation was written by an AI coding agent. It has an offline test suite but no external
security audit. If you are deploying it with a real budget, read the code first — the parts that
matter for safety are `ratefold_for_ynab/secrets.py` (token sealing), `ratefold_for_ynab/api.py` (the only network
code) and `ratefold_for_ynab/core.py` (what gets written to YNAB).

## Reporting

Open an issue on the repository, or mail the address in the git log. Please do
not include tokens or budget data in a report.
