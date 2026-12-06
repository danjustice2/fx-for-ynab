"""ynab-fx web app: connect a budget, map accounts, preview, convert."""
from __future__ import annotations

import json
import secrets
import threading
import time
from functools import wraps

from flask import (Flask, abort, flash, redirect, render_template, request,
                   session, url_for)

from . import __version__, api, core
from .store import Store


def auto_due(cfg: dict, last_auto_at: float | None, now: float) -> bool:
    """Is an automatic pass due? Every input comes from the config the UI writes."""
    try:
        interval = int(cfg.get("auto_interval_min") or 0)
    except (TypeError, ValueError):
        interval = 0
    if interval <= 0:
        return False
    if not any(core.entry_meta(e).get("auto")
               for e in (cfg.get("accounts") or {}).values()):
        return False
    return last_auto_at is None or now - last_auto_at >= interval * 60


def create_app(store: Store | None = None, scheduler: bool = True) -> Flask:
    st = store or Store()
    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.config.update(
        SECRET_KEY=st.new_session_secret(),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # set per request from the actual scheme; see secure_cookie() below
        SESSION_COOKIE_SECURE=False,
        MAX_CONTENT_LENGTH=1 * 1024 * 1024,
    )
    app.store = st  # type: ignore[attr-defined]
    app.add_template_filter(lambda s: json.loads(s or "[]"), "fromjson")

    # ---------------------------------------------------------------- helpers

    def ynab() -> api.Ynab:
        tok = st.token()
        if not tok:
            abort(401)
        return api.Ynab(tok)

    def cfg() -> dict:
        return st.config()

    def plan_id() -> str:
        pid = cfg().get("plan_id")
        if not pid:
            raise RuntimeError("no plan configured")
        return pid

    def base_currency() -> str:
        return (cfg().get("base") or "DKK").upper()

    def current_plan() -> dict:
        try:
            return ynab().plan(plan_id())
        except api.YnabError:
            return {}

    def ensure_csrf() -> str:
        tok = session.get("csrf")
        if not tok:
            tok = secrets.token_urlsafe(24)
            session["csrf"] = tok
        return tok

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
        if not session.get("ok"):
            return redirect(url_for("login", next=request.path))
        if request.method == "POST":
            sent = request.form.get("csrf") or request.headers.get("X-CSRF-Token")
            if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
                abort(400, "CSRF token missing or stale - reload the page")
        return None

    @app.context_processor
    def inject():
        return {"csrf": ensure_csrf, "plan_name": cfg().get("plan_name", ""),
                "base": base_currency(), "data_dir": str(st.root)}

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
        return {"ok": True, "configured": bool(cfg().get("plan_id") and st.has_password)}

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
                    st.put_token(token)
                    st.set_password(pw)
                    st.update_config(plans_seen=[{"id": p["id"], "name": p.get("name", "")}
                                                 for p in plans])
                    session.clear()
                    session["ok"] = True
                    session["csrf"] = secrets.token_urlsafe(24)
                    return redirect(url_for("choose_plan"))
        return render_template("setup.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not st.has_password:
            return redirect(url_for("setup"))
        if request.method == "POST":
            if st.check_password(request.form.get("password") or ""):
                session.clear()
                session["ok"] = True
                session["csrf"] = secrets.token_urlsafe(24)
                nxt = request.args.get("next") or ""
                if not nxt.startswith("/") or nxt.startswith("//"):
                    nxt = url_for("dashboard")
                return redirect(nxt)
            flash("Wrong password.", "error")
        return render_template("login.html")

    @app.post("/logout")
    @login_required
    def logout():
        session.clear()
        return redirect(url_for("login"))

    # ---------------------------------------------------------------- plan

    @app.route("/plan", methods=["GET", "POST"])
    @login_required
    def choose_plan():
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
            p = next(p for p in plans if p["id"] == chosen)
            base = client.base_currency(chosen, "DKK")
            old = cfg().get("plan_id")
            if old and old != chosen and (cfg().get("accounts") or {}):
                st.update_config(plan_id=chosen, plan_name=p.get("name", ""), base=base,
                                 accounts={})
                flash("Budget changed. Account mappings were cleared: YNAB account ids "
                      "belong to one budget, so the old ones would be meaningless here. "
                      "Nothing in YNAB was touched.", "ok")
            else:
                st.update_config(plan_id=chosen, plan_name=p.get("name", ""), base=base)
            return redirect(url_for("dashboard"))
        return render_template("choose_plan.html", plans=plans,
                               current=cfg().get("plan_id"))

    # ---------------------------------------------------------------- dashboard

    @app.get("/")
    @login_required
    def dashboard():
        if not cfg().get("plan_id"):
            return redirect(url_for("choose_plan"))
        accounts_cfg = cfg().get("accounts") or {}
        client = ynab()
        try:
            ynab_accounts = {a["id"]: a for a in client.accounts(plan_id())}
        except api.YnabError as e:
            flash(str(e), "error")
            ynab_accounts = {}
        cards = []
        for acc_id, entry in sorted(accounts_cfg.items(),
                                    key=lambda kv: (ynab_accounts.get(kv[0], {}).get("name") or "")):
            meta = core.entry_meta(entry)
            cards.append({
                "id": acc_id,
                "name": ynab_accounts.get(acc_id, {}).get("name") or meta.get("name") or acc_id[:8],
                "currency": core.entry_currency(entry),
                "auto": bool(meta.get("auto")),
                "closed": bool(ynab_accounts.get(acc_id, {}).get("closed")),
                "last": st.last_run(acc_id),
            })
        return render_template("dashboard.html", cards=cards,
                               plan=current_plan(), runs=st.runs(limit=5))

    # ---------------------------------------------------------------- accounts

    @app.route("/accounts/new", methods=["GET", "POST"])
    @login_required
    def add_account():
        client = ynab()
        try:
            accounts = [a for a in client.accounts(plan_id())
                        if not a.get("closed") and not a.get("deleted")]
        except api.YnabError as e:
            flash(str(e), "error")
            accounts = []
        configured = set((cfg().get("accounts") or {}).keys())
        base = base_currency()
        cur_table = api.currencies()
        ecb = api.ecb_currencies()
        ecb_list = {c: n for c, n in cur_table.items() if c in ecb}
        other_list = {c: n for c, n in cur_table.items() if c not in ecb}

        if request.method == "POST":
            acc_id = request.form.get("account_id") or ""
            currency = (request.form.get("currency") or "").upper()
            if acc_id not in {a["id"] for a in accounts}:
                abort(400, "unknown account")
            if not currency or currency == base:
                flash(f"Pick the currency that account is really kept in - "
                      f"not {base}, that is the budget's own.", "error")
            elif currency not in cur_table:
                flash("Pick a currency from the list.", "error")
            else:
                entry = {"currency": currency,
                         "auto": request.form.get("auto") == "on"}
                since = (request.form.get("since") or "").strip()
                if since:
                    entry["since"] = since
                c = cfg()
                c.setdefault("accounts", {})[acc_id] = entry
                st.save_config(c)
                flash("Account added. Preview it, then convert.", "ok")
                return redirect(url_for("preview", account_id=acc_id))
        return render_template("account_new.html", accounts=accounts,
                               configured=configured, base=base,
                               currencies=ecb_list, other_currencies=other_list)

    @app.route("/accounts/<account_id>/edit", methods=["GET", "POST"])
    @login_required
    def edit_account(account_id):
        c = cfg()
        accounts = c.get("accounts") or {}
        entry = accounts.get(account_id)
        if entry is None:
            abort(404)
        meta = core.entry_meta(entry)
        currency = core.entry_currency(entry)
        client = ynab()
        try:
            name = next((a["name"] for a in client.accounts(plan_id())
                         if a["id"] == account_id), account_id[:8])
        except api.YnabError:
            name = account_id[:8]
        cur_table = api.currencies()
        ecb = api.ecb_currencies()
        if request.method == "POST":
            new_cur = (request.form.get("currency") or currency).upper()
            since = (request.form.get("since") or "").strip()
            if new_cur not in cur_table:
                flash("Pick a currency from the list.", "error")
            elif new_cur == base_currency():
                flash(f"{new_cur} is the budget's own currency, so there is nothing to "
                      f"convert.", "error")
            else:
                entry = {"currency": new_cur,
                         "auto": request.form.get("auto") == "on"}
                if since:
                    entry["since"] = since
                if meta.get("name"):
                    entry["name"] = meta["name"]
                accounts[account_id] = entry
                c["accounts"] = accounts
                st.save_config(c)
                if new_cur != currency:
                    flash(f"Currency is now {new_cur}. Transactions already converted keep "
                          f"the rate recorded in their memo; nothing is re-converted.", "ok")
                else:
                    flash("Account saved.", "ok")
                return redirect(url_for("dashboard"))
        return render_template("account_edit.html", name=name, account_id=account_id,
                               currency=currency, meta=meta, base=base_currency(),
                               currencies={k: v for k, v in cur_table.items() if k in ecb},
                               other_currencies={k: v for k, v in cur_table.items()
                                                 if k not in ecb})

    @app.post("/accounts/<account_id>/auto")
    @login_required
    def toggle_auto(account_id):
        c = cfg()
        accounts = c.get("accounts") or {}
        entry = accounts.get(account_id)
        if entry is None:
            abort(404)
        if isinstance(entry, str):
            entry = {"currency": entry}
        entry["auto"] = not entry.get("auto")
        accounts[account_id] = entry
        c["accounts"] = accounts
        st.save_config(c)
        flash("Automatic conversion " + ("enabled." if entry["auto"] else "disabled."), "ok")
        return redirect(url_for("dashboard"))

    @app.post("/accounts/<account_id>/delete")
    @login_required
    def delete_account(account_id):
        c = cfg()
        if (c.get("accounts") or {}).pop(account_id, None) is None:
            abort(404)
        st.save_config(c)
        flash("Removed from this app. Nothing in YNAB was touched.", "ok")
        return redirect(url_for("dashboard"))

    # ---------------------------------------------------------------- convert

    @app.get("/accounts/<account_id>")
    @login_required
    def preview(account_id):
        c = cfg()
        entry = (c.get("accounts") or {}).get(account_id)
        if entry is None:
            abort(404)
        meta = core.entry_meta(entry)
        currency = core.entry_currency(entry)
        client = ynab()
        try:
            pv = core.preview(client, plan_id(), account_id, currency, base_currency(),
                              core.account_map(c), since=meta.get("since"),
                              fee_category=c.get("fee_category_id"))
        except api.YnabError as e:
            flash(str(e), "error")
            return redirect(url_for("dashboard"))
        name = next((a["name"] for a in client.accounts(plan_id()) if a["id"] == account_id),
                    account_id[:8])
        return render_template("preview.html", pv=pv, name=name, account_id=account_id,
                               last=st.last_run(account_id), meta=meta)

    @app.post("/accounts/<account_id>/convert")
    @login_required
    def convert(account_id):
        c = cfg()
        entry = (c.get("accounts") or {}).get(account_id)
        if entry is None:
            abort(404)
        currency = core.entry_currency(entry)
        rate = 0.0
        try:
            rate = float(request.form.get("rate") or 0)
        except ValueError:
            abort(400, "bad rate")
        rate_date = (request.form.get("rate_date") or "").strip()
        if rate <= 0:
            abort(400, "bad rate")
        client = ynab()
        pv = core.preview(client, plan_id(), account_id, currency, base_currency(),
                          core.account_map(c), since=core.entry_meta(entry).get("since"))
        if abs(rate / pv.rate - 1) > 0.2:
            flash("The rate moved more than 20% since that preview was opened - "
                  "reload it and convert again.", "error")
            return redirect(url_for("preview", account_id=account_id))
        result = core.apply(client, plan_id(), account_id, currency, base_currency(),
                            core.account_map(c), rate, rate_date,
                            fee_category=c.get("fee_category_id"), rows=pv.todo)
        name = next((a["name"] for a in client.accounts(plan_id()) if a["id"] == account_id),
                    account_id[:8])
        run_id = st.log_run(account_id=account_id, account_name=name, currency=currency,
                            base=base_currency(), rate=rate, rate_date=rate_date,
                            source=pv.source,
                            converted=result["converted"], skipped=len(pv.rows) - len(pv.todo),
                            fees=result["fees"], errors=result["errors"],
                            trigger="manual")
        if result["errors"]:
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
        cats = []
        try:
            cats = [x for x in client.categories(plan_id()) if not x["hidden"]]
        except api.YnabError:
            pass
        cur_table = api.currencies()
        if request.method == "POST":
            action = request.form.get("action")
            if action == "general":
                base = (request.form.get("base") or base_currency()).upper()
                fee_cat = request.form.get("fee_category_id") or None
                raw_interval = (request.form.get("auto_interval_min") or "0").strip()
                try:
                    interval = max(0, min(int(raw_interval), 10080))   # 0 = off, 7 days max
                except ValueError:
                    interval = 0
                if base not in cur_table:
                    flash(f"{base} is not a currency this app can fetch rates for.", "error")
                else:
                    st.update_config(base=base, fee_category_id=fee_cat,
                                     auto_interval_min=interval)
                    flash("Settings saved.", "ok")
            elif action == "token":
                tok = (request.form.get("token") or "").strip()
                try:
                    api.Ynab(tok).plans()
                except api.YnabError as e:
                    flash(f"That token did not work: {e}", "error")
                else:
                    st.put_token(tok)
                    flash("Token replaced.", "ok")
            elif action == "password":
                new = request.form.get("password") or ""
                if len(new) < 8:
                    flash("Password needs at least 8 characters.", "error")
                elif new != (request.form.get("password2") or ""):
                    flash("The two passwords do not match.", "error")
                else:
                    st.set_password(new)
                    session.clear()
                    session["ok"] = True
                    session["csrf"] = secrets.token_urlsafe(24)
                    flash("Password changed.", "ok")
                    return redirect(url_for("settings"))
            return redirect(url_for("settings"))
        interval = c.get("auto_interval_min") or 0
        return render_template("settings.html", cats=cats, cfg=c,
                               token_hint=(st.token()[-4:] if st.token() else ""),
                               auto_interval=interval, currencies=cur_table,
                               auto_accounts=[core.entry_currency(e) for e in
                                              (c.get("accounts") or {}).values()
                                              if core.entry_meta(e).get("auto")],
                               version=__version__)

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

    @app.errorhandler(api.YnabError)
    def ynab_error(e):
        return render_template("error.html", code=e.status or 502, message=str(e)), 502

    if scheduler:
        start_scheduler(app)
    return app


def run_auto(app) -> list[dict]:
    """One pass over the accounts flagged auto. Used by the scheduler and tests."""
    st = app.store  # type: ignore[attr-defined]
    cfg = st.config()
    if not cfg.get("plan_id"):
        return []
    token = st.token()
    if not token:
        return []
    client = api.Ynab(token)
    accounts = core.account_map(cfg)
    done = []
    for acc_id, entry in (cfg.get("accounts") or {}).items():
        meta = core.entry_meta(entry)
        if not meta.get("auto"):
            continue
        currency = core.entry_currency(entry)
        pv = core.preview(client, cfg["plan_id"], acc_id, currency,
                          (cfg.get("base") or "DKK").upper(), accounts,
                          since=meta.get("since"), fee_category=cfg.get("fee_category_id"))
        if not pv.todo:
            continue
        result = core.apply(client, cfg["plan_id"], acc_id, currency,
                            (cfg.get("base") or "DKK").upper(), accounts,
                            pv.rate, pv.rate_date, fee_category=cfg.get("fee_category_id"),
                            rows=pv.todo)
        st.log_run(account_id=acc_id, account_name=meta.get("name") or acc_id[:8],
                   currency=currency, base=(cfg.get("base") or "DKK").upper(),
                   rate=pv.rate, rate_date=pv.rate_date, source=pv.source,
                   converted=result["converted"],
                   skipped=len(pv.rows) - len(pv.todo), fees=result["fees"],
                   errors=result["errors"], trigger="auto")
        done.append({"account_id": acc_id, "converted": result["converted"]})
    return done


def start_scheduler(app) -> None:
    """One background thread that re-reads the config every 30 seconds.

    The interval lives in the config the Settings page writes, so changing it
    takes effect without restarting the container, and 0 means off. The last
    automatic pass is read from the run log, so a restart does not trigger an
    immediate conversion.

    The container runs a single gunicorn worker for exactly this reason; more
    than one worker would mean more than one scheduler.
    """

    def loop():
        time.sleep(5)
        while True:
            try:
                with app.app_context():
                    st = app.store                      # type: ignore[attr-defined]
                    cfg = st.config()
                    if auto_due(cfg, st.last_auto_at(), time.time()):
                        run_auto(app)
            except Exception:                     # never let the thread die
                app.logger.exception("auto conversion pass failed")
            time.sleep(30)

    threading.Thread(target=loop, daemon=True, name="ynab-fx-auto").start()
