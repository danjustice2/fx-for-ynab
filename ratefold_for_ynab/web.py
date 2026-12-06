"""ratefold-for-ynab web app: connect budgets, map accounts, preview, convert."""
from __future__ import annotations

import json
import secrets
import threading
import time
from datetime import datetime, timezone
from functools import wraps

from flask import (Flask, abort, flash, redirect, render_template, request,
                   session, url_for)

from . import __version__, api, core
from . import secrets as sealing
from .store import Store


class TokenLocked(Exception):
    """The saved token is sealed and this process has not been unlocked yet."""


class TokenVault:
    """The only place a decrypted token lives: in memory, while signed in."""

    def __init__(self, store: Store):
        self.store = store
        self._token: str | None = None
        self._lock = threading.Lock()

    @property
    def locked(self) -> bool:
        return self.store.is_sealed and not self._token

    def unlock(self, password: str) -> bool:
        token = self.store.unseal_token(password)      # raises BadPassword
        with self._lock:
            self._token = token
        return True

    def set(self, token: str) -> None:
        with self._lock:
            self._token = token or None

    def get(self) -> str:
        if self._token:
            return self._token
        return self.store.token()                      # env var / pre-sealing installs

    def lock(self) -> None:
        with self._lock:
            self._token = None


def note_error(app, exc: BaseException, source: str = "app") -> int:
    """Record an exception that a user would otherwise only see in the logs."""
    st = app.store                                     # type: ignore[attr-defined]
    detail = f"{type(exc).__name__}: {exc}"
    return st.note("error", source, str(exc) or type(exc).__name__, detail)


def time_ago(stamp: str | None, now: datetime | None = None) -> str:
    """'5 min ago' instead of a raw ISO timestamp on a card."""
    if not stamp:
        return ""
    try:
        then = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return stamp
    secs = ((now or datetime.now(timezone.utc)) - then).total_seconds()
    if secs < 0:
        return then.strftime("%Y-%m-%d %H:%M")
    if secs < 90:
        return "just now"
    if secs < 3600:
        return f"{int(secs // 60)} min ago"
    if secs < 86400:
        return f"{int(secs // 3600)} h ago"
    if secs < 7 * 86400:
        return f"{int(secs // 86400)} d ago"
    return then.strftime("%Y-%m-%d")


def auto_due(cfg: dict, last_auto_at: float | None, now: float) -> bool:
    """Is an automatic pass due? Every input comes from the config the UI writes."""
    try:
        interval = int(cfg.get("auto_interval_min") or 0)
    except (TypeError, ValueError):
        interval = 0
    if interval <= 0:
        return False
    if not any(a.meta.get("auto") for a in core.all_accounts(cfg)):
        return False
    return last_auto_at is None or now - last_auto_at >= interval * 60


def create_app(store: Store | None = None, scheduler: bool = True) -> Flask:
    st = store or Store()
    app = Flask(__name__, static_folder="static", template_folder="templates")
    # rates read 6.8842 but JPY/DKK reads 0.0453 and NGN/DKK 0.005; one formatter
    # in core so the preview table and the memo cannot disagree
    app.jinja_env.filters["rate"] = core.fmt_rate
    app.config.update(
        SECRET_KEY=st.new_session_secret(),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # set per request from the actual scheme; see secure_cookie() below
        SESSION_COOKIE_SECURE=False,
        MAX_CONTENT_LENGTH=1 * 1024 * 1024,
    )
    app.store = st  # type: ignore[attr-defined]
    vault = TokenVault(st)
    app.vault = vault  # type: ignore[attr-defined]
    api.set_warn_hook(lambda message, detail="": st.note("warn", "rates", message, detail))
    app.add_template_filter(lambda s: json.loads(s or "[]"), "fromjson")
    app.add_template_filter(time_ago, "ago")

    # ---------------------------------------------------------------- helpers

    def ynab() -> api.Ynab:
        tok = vault.get()
        if not tok:
            if vault.locked:
                raise TokenLocked("the YNAB token is locked")
            abort(401)
        return api.Ynab(tok)

    def cfg() -> dict:
        return st.config()

    def budgets() -> dict[str, dict]:
        return core.budgets(cfg())

    def ensure_csrf() -> str:
        tok = session.get("csrf")
        if not tok:
            tok = secrets.token_urlsafe(24)
            session["csrf"] = tok
        return tok

    def account_name(client: api.Ynab, plan_id: str, account_id: str) -> str:
        try:
            return next((a["name"] for a in client.accounts(plan_id)
                         if a["id"] == account_id), account_id[:8])
        except api.YnabError:
            return account_id[:8]

    def currency_choices() -> tuple[dict, dict]:
        table = api.currencies()
        ecb = api.ecb_currencies()
        return ({c: n for c, n in table.items() if c in ecb},
                {c: n for c, n in table.items() if c not in ecb})

    @app.before_request
    def secure_cookie():
        """Mark the session cookie Secure when the request really came over https.

        Behind a reverse proxy that is the X-Forwarded-Proto header; direct access
        (http://localhost first run) stays non-Secure so setup still works. This
        replaces the old YNAB_FX_SECURE_COOKIE setting: people should not have to
        edit a container env var to be served correctly.
        """
        proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
        app.config["SESSION_COOKIE_SECURE"] = request.is_secure or proto == "https"

    @app.before_request
    def guard():
        if request.endpoint in ("static", "setup", "login", "healthz"):
            return None
        if not st.has_password:
            return redirect(url_for("setup"))
        if vault.locked:
            # a session cookie can outlive the process; the token cannot
            session.pop("ok", None)
        if not session.get("ok"):
            return redirect(url_for("login", next=request.path))
        if request.method == "POST":
            sent = request.form.get("csrf") or request.headers.get("X-CSRF-Token")
            if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
                abort(400, "CSRF token missing or stale - reload the page")
        return None

    @app.context_processor
    def inject():
        names = {pid: b.get("name") or pid[:8] for pid, b in budgets().items()}
        open_notices = st.notices(limit=4)
        return {"csrf": ensure_csrf, "data_dir": str(st.root),
                "budget_names": names, "budget_count": len(names),
                "version": __version__, "open_notices": open_notices,
                "notice_count": len(st.notices(limit=1000)),
                "vault_locked": vault.locked, "token_sealed": st.is_sealed}

    def login_required(fn):
        @wraps(fn)
        def inner(*a, **kw):
            if not session.get("ok"):
                return redirect(url_for("login", next=request.path))
            return fn(*a, **kw)
        return inner

    # ---------------------------------------------------------------- public

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "budgets": len(budgets()),
                "locked": vault.locked,
                "configured": bool(budgets() and st.has_password)}

    @app.route("/setup", methods=["GET", "POST"])
    def setup():
        if st.has_password:
            return redirect(url_for("login"))
        if request.method == "POST":
            token = (request.form.get("token") or "").strip()
            pw = request.form.get("password") or ""
            pw2 = request.form.get("password2") or ""
            if len(pw) < 8:
                flash("Password needs at least 8 characters.", "error")
            elif pw != pw2:
                flash("The two passwords do not match.", "error")
            elif not token:
                flash("Paste a YNAB personal access token.", "error")
            else:
                client = api.Ynab(token)
                try:
                    plans = client.plans()
                except api.YnabError as e:
                    flash(f"That token did not work: {e}", "error")
                    plans = None
                if plans is not None:
                    st.set_password(pw)
                    st.seal_token(token, pw)
                    vault.set(token)
                    st.update_config(plans_seen=[{"id": p["id"], "name": p.get("name", "")}
                                                 for p in plans])
                    session.clear()
                    session["ok"] = True
                    session["csrf"] = secrets.token_urlsafe(24)
                    return redirect(url_for("budgets_page"))
        return render_template("setup.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not st.has_password:
            return redirect(url_for("setup"))
        if request.method == "POST":
            pw = request.form.get("password") or ""
            if not st.check_password(pw):
                flash("Wrong password.", "error")
                return render_template("login.html")
            if st.is_sealed:
                try:
                    vault.unlock(pw)
                except sealing.BadPassword:
                    flash("That password does not unlock the saved YNAB token.", "error")
                    return render_template("login.html")
            else:
                legacy = st.token()
                if legacy:                     # upgrade an install from before sealing
                    st.seal_token(legacy, pw)
                    vault.set(legacy)
            session.clear()
            session["ok"] = True
            session["csrf"] = secrets.token_urlsafe(24)
            nxt = request.args.get("next") or ""
            if not nxt.startswith("/") or nxt.startswith("//"):
                nxt = url_for("dashboard")
            return redirect(nxt)
        return render_template("login.html")

    @app.post("/logout")
    @login_required
    def logout():
        session.clear()
        vault.lock()
        return redirect(url_for("login"))

    # ---------------------------------------------------------------- budgets

    @app.route("/budgets", methods=["GET", "POST"])
    @login_required
    def budgets_page():
        client = ynab()
        try:
            plans = client.plans()
        except api.YnabError as e:
            flash(str(e), "error")
            plans = []
        if request.method == "POST":
            chosen = request.form.get("plan_id") or ""
            if chosen not in {p["id"] for p in plans}:
                abort(400, "unknown plan")
            c = cfg()
            if chosen in core.budgets(c):
                flash("That budget is already connected.", "ok")
            else:
                p = next(p for p in plans if p["id"] == chosen)
                c.setdefault("budgets", {})[chosen] = {
                    "name": p.get("name", ""),
                    "base": client.base_currency(chosen, "DKK"),
                    "fee_category_id": None,
                    "accounts": {},
                }
                st.save_config(c)
                flash(f"Added {p.get('name', 'budget')}. Now map an account from it.", "ok")
            return redirect(url_for("budgets_page"))
        return render_template("budgets.html", plans=plans, connected=core.budgets(cfg()))

    @app.post("/budgets/<plan_id>/remove")
    @login_required
    def remove_budget(plan_id):
        c = cfg()
        b = (c.get("budgets") or {}).pop(plan_id, None)
        if b is None:
            abort(404)
        st.save_config(c)
        flash(f"Removed {b.get('name') or plan_id[:8]} and its account mappings. "
              f"Nothing in YNAB was touched.", "ok")
        return redirect(url_for("budgets_page"))

    @app.get("/plan")
    @login_required
    def plan_alias():
        return redirect(url_for("budgets_page"))

    # ---------------------------------------------------------------- dashboard

    @app.get("/")
    @login_required
    def dashboard():
        if not budgets():
            return redirect(url_for("budgets_page"))
        client = ynab()
        groups = []
        for plan_id, b in budgets().items():
            try:
                live = {a["id"]: a for a in client.accounts(plan_id)}
            except api.YnabError as e:
                flash(str(e), "error")
                live = {}
            cards = []
            for acc_id, entry in (b.get("accounts") or {}).items():
                meta = core.entry_meta(entry)
                cards.append({
                    "id": acc_id,
                    "name": live.get(acc_id, {}).get("name") or meta.get("name") or acc_id[:8],
                    "currency": core.entry_currency(entry),
                    "auto": bool(meta.get("auto")),
                    "closed": bool(live.get(acc_id, {}).get("closed")),
                    "last": st.last_run(acc_id),
                })
            cards.sort(key=lambda c: c["name"].lower())
            groups.append({"plan_id": plan_id, "name": b.get("name") or plan_id[:8],
                           "base": (b.get("base") or "DKK").upper(), "cards": cards})
        interval = cfg().get("auto_interval_min") or 0
        waiting = [c for g in groups for c in g["cards"] if c["auto"]] if not interval else []
        return render_template("dashboard.html", groups=groups, runs=st.runs(limit=5),
                               auto_interval=interval, waiting_auto=len(waiting))

    # ---------------------------------------------------------------- accounts

    @app.route("/accounts/new", methods=["GET", "POST"])
    @login_required
    def add_account():
        client = ynab()
        try:
            plans = client.plans()
        except api.YnabError as e:
            flash(str(e), "error")
            plans = []
        connected = budgets()
        # accounts per connected budget only: you cannot map an account from a
        # budget you have not added here
        choices = []
        for plan_id, b in connected.items():
            try:
                accs = [a for a in client.accounts(plan_id)
                        if not a.get("closed") and not a.get("deleted")]
            except api.YnabError:
                accs = []
            choices.append({"plan_id": plan_id, "name": b.get("name") or plan_id[:8],
                            "base": (b.get("base") or "DKK").upper(),
                            "accounts": accs})
        configured = {(a.plan_id, a.account_id) for a in core.all_accounts(cfg())}
        ecb_list, other_list = currency_choices()

        if request.method == "POST":
            raw = request.form.get("account") or ""
            plan_id, _, acc_id = raw.partition("|")
            currency = (request.form.get("currency") or "").upper()
            budget = connected.get(plan_id)
            if not budget:
                abort(400, "unknown budget")
            valid = {a["id"] for g in choices if g["plan_id"] == plan_id
                     for a in g["accounts"]}
            base = (budget.get("base") or "DKK").upper()
            if acc_id not in valid:
                abort(400, "unknown account")
            if not currency or currency == base:
                flash(f"Pick the currency that account is really kept in - not {base}, "
                      f"that is this budget's own.", "error")
            elif currency not in api.currencies():
                flash("Pick a currency from the list.", "error")
            else:
                entry = {"currency": currency,
                         "auto": request.form.get("auto") == "on"}
                since = (request.form.get("since") or "").strip()
                if since:
                    entry["since"] = since
                c = cfg()
                c["budgets"][plan_id].setdefault("accounts", {})[acc_id] = entry
                st.save_config(c)
                flash("Account added. Preview it, then convert.", "ok")
                return redirect(url_for("preview", account_id=acc_id))
        return render_template("account_new.html", choices=choices, connected=connected,
                               configured=configured, currencies=ecb_list,
                               other_currencies=other_list, plans=plans)

    def ref_or_404(account_id: str) -> core.AccountRef:
        ref = core.find_account(cfg(), account_id)
        if ref is None:
            abort(404)
        return ref

    @app.route("/accounts/<account_id>/edit", methods=["GET", "POST"])
    @login_required
    def edit_account(account_id):
        ref = ref_or_404(account_id)
        client = ynab()
        name = account_name(client, ref.plan_id, account_id)
        ecb_list, other_list = currency_choices()
        table = api.currencies()
        if request.method == "POST":
            new_cur = (request.form.get("currency") or ref.currency).upper()
            since = (request.form.get("since") or "").strip()
            if new_cur not in table:
                flash("Pick a currency from the list.", "error")
            elif new_cur == ref.base:
                flash(f"{new_cur} is this budget's own currency, so there is nothing to "
                      f"convert.", "error")
            else:
                entry = {"currency": new_cur, "auto": request.form.get("auto") == "on"}
                if since:
                    entry["since"] = since
                if ref.meta.get("name"):
                    entry["name"] = ref.meta["name"]
                c = cfg()
                c["budgets"][ref.plan_id]["accounts"][account_id] = entry
                st.save_config(c)
                if new_cur != ref.currency:
                    flash(f"Currency is now {new_cur}. Transactions already converted keep "
                          f"the rate recorded in their memo; nothing is re-converted.", "ok")
                else:
                    flash("Account saved.", "ok")
                return redirect(url_for("dashboard"))
        return render_template("account_edit.html", name=name, account_id=account_id,
                               ref=ref, currency=ref.currency, meta=ref.meta,
                               currencies=ecb_list, other_currencies=other_list)

    @app.post("/accounts/<account_id>/auto")
    @login_required
    def toggle_auto(account_id):
        ref = ref_or_404(account_id)
        entry = dict(ref.entry) if isinstance(ref.entry, dict) else {"currency": ref.currency}
        turning_on = not entry.get("auto")
        entry["auto"] = turning_on
        c = cfg()
        c["budgets"][ref.plan_id]["accounts"][account_id] = entry
        st.save_config(c)
        if turning_on and not (c.get("auto_interval_min") or 0):
            flash("Saved, but automatic conversion has no schedule yet, so it will not run. "
                  "Pick how often it should run and it starts from there.", "error")
            return redirect(url_for("settings"))
        flash("Automatic conversion " + ("enabled." if turning_on else "disabled."), "ok")
        return redirect(url_for("dashboard"))

    @app.post("/accounts/<account_id>/delete")
    @login_required
    def delete_account(account_id):
        ref = ref_or_404(account_id)
        c = cfg()
        c["budgets"][ref.plan_id]["accounts"].pop(account_id, None)
        st.save_config(c)
        flash("Removed from this app. Nothing in YNAB was touched.", "ok")
        return redirect(url_for("dashboard"))

    # ---------------------------------------------------------------- convert

    @app.get("/accounts/<account_id>")
    @login_required
    def preview(account_id):
        ref = ref_or_404(account_id)
        client = ynab()
        scoped = core.account_map((budgets().get(ref.plan_id) or {}).get("accounts"))
        try:
            pv = core.preview(client, ref.plan_id, account_id, ref.currency, ref.base,
                              scoped, since=ref.meta.get("since"),
                              fee_category=ref.fee_category_id)
        except api.YnabError as e:
            flash(str(e), "error")
            return redirect(url_for("dashboard"))
        return render_template("preview.html", pv=pv, ref=ref, meta=ref.meta,
                               name=account_name(client, ref.plan_id, account_id),
                               account_id=account_id, last=st.last_run(account_id))

    @app.post("/accounts/<account_id>/convert")
    @login_required
    def convert(account_id):
        ref = ref_or_404(account_id)
        rate = 0.0
        try:
            rate = float(request.form.get("rate") or 0)
        except ValueError:
            abort(400, "bad rate")
        if rate <= 0:
            abort(400, "bad rate")
        rate_date = (request.form.get("rate_date") or "").strip()
        client = ynab()
        scoped = core.account_map((budgets().get(ref.plan_id) or {}).get("accounts"))
        pv = core.preview(client, ref.plan_id, account_id, ref.currency, ref.base, scoped,
                          since=ref.meta.get("since"))
        if abs(rate / pv.rate - 1) > 0.2:
            flash("The rate moved more than 20% since that preview was opened - "
                  "reload it and convert again.", "error")
            return redirect(url_for("preview", account_id=account_id))
        result = core.apply(client, ref.plan_id, account_id, ref.currency, ref.base, scoped,
                            rate, rate_date, fee_category=ref.fee_category_id, rows=pv.todo)
        name = account_name(client, ref.plan_id, account_id)
        run_id = st.log_run(account_id=account_id, account_name=name, currency=ref.currency,
                            base=ref.base, rate=rate, rate_date=rate_date, source=pv.source,
                            plan_id=ref.plan_id, converted=result["converted"],
                            skipped=len(pv.rows) - len(pv.todo), fees=result["fees"],
                            errors=result["errors"], trigger="manual")
        if result["errors"]:
            st.note("error", "convert",
                    f"{len(result['errors'])} transaction(s) failed in {name}",
                    "; ".join(f"{e.get('date')} {e.get('payee')}: {e['error']}"
                              for e in result["errors"][:5]))
            flash(f"{len(result['errors'])} transaction(s) failed - see the run log.", "error")
        else:
            flash(f"Converted {result['converted']} transaction(s).", "ok")
        return redirect(url_for("run_detail", run_id=run_id))

    @app.get("/runs")
    @login_required
    def runs():
        return render_template("runs.html", runs=st.runs(limit=200))

    @app.get("/runs/<int:run_id>")
    @login_required
    def run_detail(run_id):
        run = st.run(run_id)
        if not run:
            abort(404)
        return render_template("run.html", run=run)

    # ---------------------------------------------------------------- settings

    @app.route("/settings", methods=["GET", "POST"])
    @login_required
    def settings():
        client = ynab()
        c = cfg()
        cur_table = api.currencies()
        # categories are budget-scoped, so fetch per connected budget
        cats: dict[str, list] = {}
        for plan_id in budgets():
            try:
                cats[plan_id] = [x for x in client.categories(plan_id) if not x["hidden"]]
            except api.YnabError:
                cats[plan_id] = []
        if request.method == "POST":
            action = request.form.get("action")
            if action == "general":
                raw = (request.form.get("auto_interval_min") or "0").strip()
                try:
                    interval = max(0, min(int(raw), 10080))       # 0 = off, 7 days max
                except ValueError:
                    interval = 0
                st.update_config(auto_interval_min=interval)
                flash("Schedule saved.", "ok")
            elif action == "budget":
                plan_id = request.form.get("plan_id") or ""
                b = (c.get("budgets") or {}).get(plan_id)
                if b is None:
                    abort(404)
                base = (request.form.get("base") or b.get("base") or "DKK").upper()
                if base not in cur_table:
                    flash(f"{base} is not a currency this app can fetch rates for.", "error")
                else:
                    b["base"] = base
                    b["fee_category_id"] = request.form.get("fee_category_id") or None
                    c["budgets"][plan_id] = b
                    st.save_config(c)
                    flash(f"Saved {b.get('name') or plan_id[:8]}.", "ok")
            elif action == "token":
                tok = (request.form.get("token") or "").strip()
                pw = request.form.get("password") or ""
                try:
                    api.Ynab(tok).plans()
                except api.YnabError as e:
                    flash(f"That token did not work: {e}", "error")
                else:
                    if st.is_sealed:
                        if not st.check_password(pw):
                            flash("Enter your current password so the new token can be "
                                  "encrypted with it.", "error")
                            return redirect(url_for("settings"))
                        st.seal_token(tok, pw)
                    else:
                        st.put_token(tok)
                    vault.set(tok)
                    flash("Token replaced.", "ok")
            elif action == "password":
                new = request.form.get("password") or ""
                if len(new) < 8:
                    flash("Password needs at least 8 characters.", "error")
                elif new != (request.form.get("password2") or ""):
                    flash("The two passwords do not match.", "error")
                else:
                    current = vault.get()
                    if st.is_sealed and not current:
                        flash("Sign in again first: the saved token has to be re-encrypted "
                              "with the new password, and only an unlocked session can do that.",
                              "error")
                        return redirect(url_for("settings"))
                    st.set_password(new)
                    if current:                    # re-seal under the new password
                        st.seal_token(current, new)
                        vault.set(current)
                    session.clear()
                    session["ok"] = True
                    session["csrf"] = secrets.token_urlsafe(24)
                    flash("Password changed." + (" The token was re-encrypted."
                                                 if current else ""), "ok")
                    return redirect(url_for("settings"))
            return redirect(url_for("settings"))
        interval = c.get("auto_interval_min") or 0
        auto_accounts = [f"{a.currency} ({a.plan_name or a.plan_id[:8]})"
                         for a in core.all_accounts(c) if a.meta.get("auto")]
        return render_template("settings.html", cfg=c, budgets=budgets(), cats=cats,
                               token_hint=(st.token()[-4:] if st.token() else ""),
                               auto_interval=interval, auto_accounts=auto_accounts,
                               currencies=cur_table, version=__version__)

    # ---------------------------------------------------------------- help

    @app.get("/help")
    @login_required
    def help_page():
        return render_template("help.html", auto_interval=cfg().get("auto_interval_min") or 0)

    # ---------------------------------------------------------------- notices

    @app.get("/notices")
    @login_required
    def notices_page():
        rows = st.notices(limit=200, open_only=False)
        return render_template("notices.html",
                               open=[n for n in rows if not n["dismissed_at"]],
                               dismissed=[n for n in rows if n["dismissed_at"]][:50])

    @app.post("/notices/<int:notice_id>/dismiss")
    @login_required
    def dismiss_notice(notice_id):
        if not st.dismiss_notice(notice_id):
            abort(404)
        return redirect(request.form.get("next") or url_for("notices_page"))

    @app.post("/notices/dismiss-all")
    @login_required
    def dismiss_all_notices():
        n = st.dismiss_all_notices()
        flash(f"Dismissed {n} notice{'s' if n != 1 else ''}.", "ok")
        return redirect(url_for("notices_page"))

    # ---------------------------------------------------------------- errors

    @app.errorhandler(400)
    def bad_request(e):
        return render_template("error.html", code=400, message=e.description), 400

    @app.errorhandler(401)
    def unauthorised(e):
        return redirect(url_for("login"))

    @app.errorhandler(404)
    def not_found(e):
        return render_template("error.html", code=404, message="Not found"), 404

    @app.errorhandler(TokenLocked)
    def token_locked(e):
        flash("Sign in to unlock the YNAB token.", "error")
        return redirect(url_for("login", next=request.path))

    @app.errorhandler(api.YnabError)
    def ynab_error(e):
        st.note("error", "ynab", str(e), f"HTTP {e.status}" if e.status else None)
        status = e.status if 400 <= (e.status or 0) < 600 else 502
        return render_template("error.html", code=status, message=str(e),
                               recorded=True), status

    @app.errorhandler(Exception)
    def unhandled(e):
        # HTTPExceptions (404, 400 …) keep their own handlers; anything else is
        # recorded so it shows up in the UI instead of only in `docker logs`
        from werkzeug.exceptions import HTTPException
        if isinstance(e, HTTPException):
            return e
        app.logger.exception("unhandled error")
        note_id = note_error(app, e)
        return render_template("error.html", code=500,
                               message="Something went wrong. It has been recorded - "
                                       "see Notices for the details.",
                               notice_id=note_id, recorded=True), 500

    if scheduler:
        start_scheduler(app)
    return app


def run_auto(app) -> list[dict]:
    """One pass over every account flagged auto, across all budgets."""
    st = app.store  # type: ignore[attr-defined]
    cfg = st.config()
    token = app.vault.get()  # type: ignore[attr-defined]
    if not token or not core.budgets(cfg):
        return []
    client = api.Ynab(token)
    done = []
    for ref in core.all_accounts(cfg):
        if not ref.meta.get("auto"):
            continue
        scoped = core.account_map((core.budgets(cfg).get(ref.plan_id) or {}).get("accounts"))
        pv = core.preview(client, ref.plan_id, ref.account_id, ref.currency, ref.base,
                          scoped, since=ref.meta.get("since"),
                          fee_category=ref.fee_category_id)
        if not pv.todo:
            continue
        result = core.apply(client, ref.plan_id, ref.account_id, ref.currency, ref.base,
                            scoped, pv.rate, pv.rate_date,
                            fee_category=ref.fee_category_id, rows=pv.todo)
        st.log_run(account_id=ref.account_id,
                   account_name=ref.meta.get("name") or ref.account_id[:8],
                   currency=ref.currency, base=ref.base, rate=pv.rate,
                   rate_date=pv.rate_date, source=pv.source, plan_id=ref.plan_id,
                   converted=result["converted"], skipped=len(pv.rows) - len(pv.todo),
                   fees=result["fees"], errors=result["errors"], trigger="auto")
        if result["errors"]:
            st.note("error", "auto",
                    f"{len(result['errors'])} transaction(s) failed in "
                    f"{ref.meta.get('name') or ref.account_id[:8]}",
                    "; ".join(f"{e.get('date')} {e.get('payee')}: {e['error']}"
                              for e in result["errors"][:5]))
        done.append({"account_id": ref.account_id, "converted": result["converted"]})
    return done


def scheduler_tick(app) -> list[dict]:
    """One evaluation of "is a pass due?", tested on its own.

    Also what makes intermittent use work: a laptop or a container started for
    ten minutes a day never accumulates six hours of uptime, but the first tick
    after start sees that the interval elapsed while the app was off and runs
    then. The cadence therefore means "no more often than N hours", not "exactly
    every N hours of uptime".
    """
    st = app.store  # type: ignore[attr-defined]
    vault = app.vault  # type: ignore[attr-defined]
    if vault.locked:
        st.note("warn", "auto",
                "Automatic conversion is paused: the YNAB token is locked. Sign in to unlock it.")
        return []
    if auto_due(st.config(), st.last_auto_at(), time.time()):
        return run_auto(app)
    return []


def start_scheduler(app) -> None:
    """One background thread, evaluating the config every 30 seconds.

    The interval lives in the config the Settings page writes, so changing it
    takes effect without restarting the container, and 0 means off. The last
    automatic pass comes from the run log, so a restart does not convert again
    unless the interval really has elapsed.

    The container runs a single gunicorn worker for exactly this reason; more
    than one worker would mean more than one scheduler.
    """

    def loop():
        while True:
            try:
                with app.app_context():
                    scheduler_tick(app)
            except Exception as e:                # never let the thread die
                app.logger.exception("auto conversion pass failed")
                try:
                    with app.app_context():
                        note_error(app, e, source="auto")
                except Exception:
                    pass
            time.sleep(30)

    threading.Thread(target=loop, daemon=True, name="ratefold-for-ynab-auto").start()
