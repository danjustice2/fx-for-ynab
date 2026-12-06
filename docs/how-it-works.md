# How it works

YNAB stores one currency per budget. A foreign-currency account therefore has to be carried
in the budget's currency. This rewrites each transaction into that currency and records what
it used to be, in the memo.

```
amount :  -688.42 DKK      (1 USD = 6.8842 DKK)
memo   :  -100.00 USD (FX rate: 6.8842)
```

The memo is the marker as well as the record. Anything carrying `(FX rate: …)` — or the
older `(CX rate: …)` — is skipped, which is what makes a second run a no-op.

## What is converted, and what is not

| | |
|---|---|
| **Converted** | ordinary transactions, and transfers between two accounts in the same foreign currency |
| **Left alone** | anything already carrying the rate marker, anything with `skip` or `(skipped)` in the memo, reconciliation and starting-balance adjustments, zero-amount rows, and **transfers to an account in a different currency** |
| **Splits** | converted line by line at the same rate, with the rounding remainder absorbed by the last line so the parts still sum to the parent |
| **Fees** | `fee: 3.50` in the memo (whole units, account currency) splits the transaction into the converted remainder plus a fee line in the category chosen in Settings |

Cross-currency transfers are the case worth understanding: the two legs of a DKK↔USD
transfer are not the same number, so converting either side corrupts the pair. Neither is
touched. A fee noted on a transfer is reported rather than split, because YNAB does not
allow splits on transfers.

## Which rate, and when

Two sources, and the UI always names the one it used:

- **ECB reference rates** — about 30 currencies, via [Frankfurter](https://frankfurter.dev/),
  no key and no quota
- **daily market rates** for everything else — 166 currencies in total, via
  [currency-api](https://github.com/fawazahmed0/currency-api), MIT, no key

The rate is always *base units per one unit of the account currency*: `1 USD = 6.9190 DKK`,
never the inverse.

**Each transaction converts at the rate of its own date.** A purchase from March 2025 uses
March 2025's rate, not today's — otherwise a year of history is restated at whatever the
currency did last week. The preview asks the ECB for the whole span in one time-series request
(`/v1/2025-01-01..2025-12-31`), so two hundred transactions across a year cost one HTTP call,
not two hundred. A transaction on a weekend or holiday uses the last published business day.
The rate used is the one written into the memo, so the record explains itself.

Currencies the ECB does not publish (NGN, and 130-odd others) have no free history, so those
convert at the current daily market rate and the preview says so — it only shows the per-row
Rate column when the rates really are date-accurate.

Both feeds publish once per business day, so each currency pair is cached for **12 hours**.
A conversion burst, or four accounts in the same currency, costs a single HTTP request. If a
feed is unreachable the last cached rate is used (its date is on the preview) and a warning
appears in Notices. A preview opened before a rate move of more than 20% is refused rather
than written, so a stale tab cannot convert at a rate nobody looked at.

## Several budgets

A budget is the unit of currency, and YNAB categories are budget-specific too. So a
budget's currency and its fee category belong to that budget, not to the instance: connect
as many budgets as you like, and each keeps its own.

An account belongs to exactly one budget, which is why the mapping lives under the budget
and why disconnecting a budget forgets only its own accounts.

## Coming from another converter

Both existing tools mark what they have already converted in the memo, and the marker is
recognised here — so switching never re-converts a transaction:

- **ynab-multi-currency (rmillan)**: `100.00 USD (FX rate: 6.8842)`, prepended or appended
  around an existing note with ` · `; older budgets carry the deprecated `(CX rate: …)`; it
  skips on the substring `skip`
- **Currency Converter for YNAB**: `-1,817 JPY (FX rate: 0.0087987)` — the same marker with a
  thousands separator and more decimals for a small rate

Everything matching `(FX rate: …)` or `(CX rate: …)` shows up as already converted and is left
alone, whichever tool wrote it. This is verified in the tests against each tool's documented
format, including the thousands separator and the ` · ` position variants.

What does **not** carry over: either tool's per-conversion settings (offset, custom rate,
start date, memo position) are not imported — you add the account here instead. rmillan also
refused split transactions, while this converts them proportionally.

One direction only, and worth being precise about: this app recognises *their* memos. Whether
they recognise ours is not something this project can verify — theirs is closed source — so
treat a move back to a hosted tool as a fresh start for whatever you convert here.

## Idempotence, in one sentence

Running the preview and conversion twice changes nothing the second time, because the first
run left the marker in the memo; the only way to re-convert a transaction is to remove that
marker by hand.
