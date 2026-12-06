# ynab-fx

Keep foreign-currency accounts inside a YNAB budget that has only one currency.

YNAB gives a budget exactly one currency, so a USD account in a DKK budget has to
be stored in DKK. This tool rewrites each transaction into the budget currency and
records what it used to be in the memo, in the shape the budget already uses:

```
amount : converted, in budget currency
memo   : "301.01 USD (FX rate: 6.4214)"
```

That memo is the marker, not just a note: anything carrying `(FX rate: …)` is
skipped, so a transaction can never be converted twice. Run it as often as you
like — a second run is a no-op.

Single file, standard library only, no dependencies.

## Install

```sh
git clone https://git.clippy.dk/dan/ynab-fx
cd ynab-fx
python3 ynab_fx.py init          # writes ~/.local/state/ynab-fx/config.json
python3 ynab_fx.py accounts      # YNAB account ids, balances
```

Put a YNAB personal access token in `$YNAB_TOKEN`, or in
`~/.local/state/ynab-fx/ynab.token`, or in `~/.hermes/credentials/ynab.token`.

Config (mode 600, `~/.local/state/ynab-fx/config.json`):

```json
{"plan_id": "last-used",
 "base": "DKK",
 "accounts": {"<ynab account id>": "USD"},
 "fee_category_id": null}
```

`accounts` maps each foreign-currency YNAB account id to the currency it is
really kept in. `fee_category_id` is where a fee line lands; leave it `null` and
fee lines arrive uncategorised.

## Use

```sh
python3 ynab_fx.py rates                      # ECB reference rates
python3 ynab_fx.py plan --account <id> --currency USD     # read-only preview
python3 ynab_fx.py apply --dry-run            # every configured account
python3 ynab_fx.py apply                      # writes to YNAB
```

`apply` records what it did in `~/.local/state/ynab-fx/last-apply.json`
(timestamp, rate date, counts), which is what a scheduled run should be judged
by.

## What is converted, and what is not

- **skipped**: `(skipped)` in the memo (the existing hand-marked convention),
  anything already carrying the FX marker, reconciliation and starting-balance
  adjustments, zero-amount rows, and **transfers to an account in a different
  currency** — the two legs of a DKK↔USD transfer are not the same number and
  converting either one corrupts it
- **converted**: everything else, including transfers *within* the same
  currency, because both legs really are in that currency
- **splits** are converted line by line at the same rate, with the rounding
  remainder absorbed by the last line, so the parts still sum to the parent
- **fees**: write `fee: 3.50` (whole units, in the account's own currency) in the
  memo and the transaction is split into the converted amount minus the fee plus
  a fee line in `fee_category_id`. The fee is scaled from units to milliunits, so
  3.50 USD at 6.8842 becomes 24.095 DKK (24,095 milliunits). A fee noted on a transfer is reported
  instead of split, because YNAB does not allow splits on transfers.

Rates are the ECB daily reference rates through Frankfurter (no key, no quota),
using the latest fix for every conversion — day-to-day drift is not worth a
historical rate lookup here. `--date YYYY-MM-DD` pins a fix if you ever need one.

## Tests

```sh
python3 -m unittest discover -s tests -q
```

Offline: the rules are exercised against supplied rates, no YNAB and no network.

## Scope

Reads and rewrites transactions through the YNAB API only. It does not talk to a
bank; getting the transactions into YNAB in the first place is a different job
(`dan/neosbank` for SDC NEOS netbanks).
