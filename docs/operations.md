# Running it

Everything here is configured in the web UI; there is no settings file to edit.

## Automatic conversion

Two switches, and both must be on:

1. **Settings → Automatic conversion** — off, every 15 minutes, hourly, every 6 or 12 hours,
   or daily
2. **Auto** on each account card

The check runs at startup and every 30 seconds, and asks *"has the interval elapsed since the
last automatic pass?"* — not *"has the app been up for N hours?"*. So a laptop opened for ten
minutes a day still converts, on the first start after the interval passed; a restart with
nothing elapsed does nothing. The interval means **no more often than N hours**.

If the schedule is off, an account marked Auto is not silently ignored: the dashboard says
those accounts will never run and links to Settings. With auto on, the YNAB token has to be
unlocked for a pass to run (see below).

## The locked token

The YNAB token is encrypted with your password, using a key derived with scrypt that is never
written to disk. Only a running, signed-in process holds it in memory.

- After a restart the app is **locked** until you sign in, and automatic conversion pauses
  (it posts a notice explaining why).
- A copy of the data directory is useless without the password.
- There is no password reset that recovers the token. Worst case: issue a new YNAB token in
  YNAB and enter it in Settings.
- If you need unattended conversion after a reboot, set `YNAB_TOKEN` in the container
  environment. It is read at startup and never stored, but anything that can inspect the
  container can read it — your trade-off.

## Notices

Anything that goes wrong is recorded and shown as a banner on every page, with a repeat count
and a Dismiss action; the header carries a badge, and **Notices** lists everything with
detail. Failures recorded include: unhandled exceptions, YNAB API errors, scheduler failures,
partial conversion failures, and the rate feed falling back to a cached rate.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Nothing converts, no errors | The schedule is off, no account is marked Auto, or everything is already converted. The dashboard and Notices say which. |
| "no USD/DKK rate available" | Neither feed publishes that pair. Check the currency code; the notice names the failing source. |
| Token rejected | Issue a new personal access token in YNAB → Account Settings → Developer Settings, then Settings → replace token (it asks for your password). |
| A run reports failures | Open Runs → that run: each failed transaction has YNAB's reason. Nothing is lost; a new preview picks them up. |
| "Sign in to unlock" after a restart | Expected. The token is sealed with your password; signing in decrypts it. |
| Locked out with no password | Restore the data directory from backup *and* the password. Without it the token cannot be decrypted — issue a new YNAB token and start the config over if necessary. |

## Backups

Back up the whole data directory or volume. `config.json` holds the encrypted token and
`runs.sqlite3` holds history and notices. Because the encryption key is derived from your
password and not stored, a backup plus the password is enough; a backup without the password
cannot be decrypted.

## Command line

Same config and run log as the UI, so you can set it up in the browser and script it later.

```sh
ratefold-for-ynab serve --open                     # run the web app without Docker
ratefold-for-ynab autostart install|status|remove  # start at login
ratefold-for-ynab init --token <pat> --plan <id>   # set up without the UI
ratefold-for-ynab accounts                         # account ids, per budget
ratefold-for-ynab rates --base DKK
ratefold-for-ynab plan --account <id> --currency USD   # read-only preview
ratefold-for-ynab apply --dry-run
ratefold-for-ynab apply
```

`--data <dir>` or `YNAB_FX_DATA` chooses the data directory; `YNAB_FX_PASSWORD` or a prompt
unlocks a sealed token for CLI use.

## Logs

The container logs requests and errors (`docker logs -f ratefold-for-ynab`). The UI is the primary
place errors appear; the log is the fallback when the app cannot start at all.
