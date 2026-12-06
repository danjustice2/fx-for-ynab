# Development

## Layout

```
ratefold_for_ynab/api.py      YNAB client + rate feeds (the only network code)
ratefold_for_ynab/core.py     conversion rules and the preview/apply engine
ratefold_for_ynab/secrets.py  password-sealing of the token (scrypt + Fernet)
ratefold_for_ynab/store.py    config.json, sealed token, run log and notices (sqlite)
ratefold_for_ynab/web.py      routes, auth, CSRF, scheduler, notices
ratefold_for_ynab/cli.py      init/accounts/rates/plan/apply/serve/autostart
ratefold_for_ynab/autostart.py  systemd / LaunchAgent / Startup entry generation
tests/             offline suite, fake YNAB
```

## Tests

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests
```

112 tests, no network and no YNAB account: the rules and the engine run against a fake
budget, and every route is exercised through Flask's test client.

Two tests exist because of bugs that shipped:

- `test_rate_direction_is_base_per_unit` — a version multiplied by `DKK→USD` (0.14453)
  instead of `USD→DKK` (6.9190), making every amount ~48× too small. Invisible because no
  rows were pending.
- `test_rmillan_*` — compatibility with the memos the old service leaves behind.

If you touch either area, keep those honest rather than adjusting them to pass.

## Screenshots

`docs/screenshots/*.png` are generated, not hand-taken:

```sh
.venv/bin/python scripts/screenshots.py
```

It seeds a demo budget with a stubbed API, renders the pages through Flask's test client with
the stylesheet inlined, and photographs them with headless Chromium. Requires `chromium` on
`PATH`. Nothing in the images comes from a real budget.

## Publishing

Development happens on a private Gitea; GitHub is the public mirror.

```sh
GITHUB_TOKEN=... scripts/mirror-github.sh      # master -> main, plus tags
```

Releases are tags: `git tag -a vX.Y.Z -m "..." && git push origin vX.Y.Z`, then mirror.
`.github/workflows/image.yml` builds `ghcr.io/danjustice2/ratefold-for-ynab` on every push to `main` and
every `v*` tag (multi-arch), so the image always matches the tag.

## How the code was written

Vibe coded, deliberately stated: the design, rules, bug hunts and review decisions are human;
most of the code was written by an AI coding agent under that direction. There is no team and no
audit. The tests are the contract — they are the part of this repo meant to be read and trusted
before the code is, which is why the two regression tests above are documented rather than
quietly fixed.

If you are reviewing a change: prefer the smaller diff, distrust clever abstractions, and treat
money arithmetic as needing an assertion in both directions with a known amount.

## House rules

- A conversion change needs a test that would fail without it.
- Money maths gets asserted in both directions with a known amount — an "everything was
  skipped" run proves nothing about arithmetic.
- Settings belong in the UI, not in environment variables; the only exception is
  `YNAB_TOKEN`, deliberately, for unattended runs.
