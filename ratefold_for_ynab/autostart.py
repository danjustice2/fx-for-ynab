"""Running ratefold-for-ynab without Docker, and making it start on login."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import webbrowser
from pathlib import Path

APP = "ratefold-for-ynab"
LAUNCH = f"{sys.executable} -m ratefold_for_ynab serve"


def _home(home: Path | None = None) -> Path:
    return Path(home) if home else Path.home()


# ---------------------------------------------------------------- renderers

def render_systemd(exec_cmd: str = LAUNCH) -> str:
    return textwrap.dedent(f"""\
        [Unit]
        Description=ratefold-for-ynab - convert foreign-currency YNAB accounts
        After=network-online.target

        [Service]
        Type=simple
        ExecStart={exec_cmd}
        Restart=on-failure
        RestartSec=5

        [Install]
        WantedBy=default.target
        """)


def render_launchd(exec_cmd: str = LAUNCH) -> str:
    args = "".join(f"        <string>{part}</string>\n" for part in exec_cmd.split())
    return textwrap.dedent(f"""\
        <?xml version="1.0" encoding="UTF-8"?>
        <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
          "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
        <plist version="1.0">
        <dict>
            <key>Label</key><string>dk.clippy.ratefold_for_ynab</string>
            <key>ProgramArguments</key>
            <array>
        {args}    </array>
            <key>RunAtLoad</key><true/>
            <key>KeepAlive</key><true/>
            <key>StandardOutPath</key><string>/tmp/ratefold-for-ynab.log</string>
            <key>StandardErrorPath</key><string>/tmp/ratefold-for-ynab.err</string>
        </dict>
        </plist>
        """)


def render_windows(exec_cmd: str = LAUNCH) -> str:
    return f"@echo off\r\nstart \"ratefold-for-ynab\" /min {exec_cmd}\r\n"


# ---------------------------------------------------------------- paths

def target(platform: str, home: Path | None = None) -> Path:
    home = _home(home)
    if platform == "linux":
        return home / ".config/systemd/user/ratefold-for-ynab.service"
    if platform == "darwin":
        return home / "Library/LaunchAgents/dk.clippy.ratefold_for_ynab.plist"
    if platform == "win32":
        return home / "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/ratefold-for-ynab.cmd"
    raise SystemExit(f"ratefold-for-ynab: automatic startup is not supported on {platform}")


def render(platform: str) -> str:
    if platform == "linux":
        return render_systemd()
    if platform == "darwin":
        return render_launchd()
    if platform == "win32":
        return render_windows()
    raise SystemExit(f"ratefold-for-ynab: automatic startup is not supported on {platform}")


# ---------------------------------------------------------------- commands

def _activate(platform: str, path: Path) -> str:
    if platform == "linux":
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        r = subprocess.run(["systemctl", "--user", "enable", "--now", "ratefold-for-ynab.service"],
                           check=False, capture_output=True, text=True)
        return "enabled and started" if r.returncode == 0 else \
            f"written, but systemctl said: {r.stderr.strip() or r.returncode}"
    if platform == "darwin":
        r = subprocess.run(["launchctl", "load", "-w", str(path)], check=False,
                           capture_output=True, text=True)
        return "loaded" if r.returncode == 0 else f"written, but launchctl said: {r.stderr.strip()}"
    return "installed (runs at your next sign-in)"


def install(platform: str | None = None, home: Path | None = None,
            dry_run: bool = False) -> str:
    platform = platform or sys.platform
    path = target(platform, home)
    content = render(platform)
    if dry_run:
        return f"would write {path}:\n\n{content}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    if platform == "win32":
        return _activate(platform, path) + f" as {path}"
    return f"{_activate(platform, path)} ({path})"


def remove(platform: str | None = None, home: Path | None = None) -> str:
    platform = platform or sys.platform
    path = target(platform, home)
    if not path.exists():
        return f"nothing installed at {path}"
    if platform == "linux":
        subprocess.run(["systemctl", "--user", "disable", "--now", "ratefold-for-ynab.service"],
                       check=False, capture_output=True)
    elif platform == "darwin":
        subprocess.run(["launchctl", "unload", "-w", str(path)], check=False,
                       capture_output=True)
    path.unlink()
    return f"removed {path}"


def status(platform: str | None = None, home: Path | None = None) -> str:
    platform = platform or sys.platform
    path = target(platform, home)
    if not path.exists():
        return "not installed"
    extra = ""
    if platform == "linux":
        r = subprocess.run(["systemctl", "--user", "is-enabled", "ratefold-for-ynab.service"],
                           check=False, capture_output=True, text=True)
        extra = f" - {r.stdout.strip() or 'unknown'}"
    return f"installed at {path}{extra}"


# ---------------------------------------------------------------- serving

def serve(host: str, port: int, open_browser: bool) -> int:
    """Run the app the way a desktop user expects: one process, no Docker."""
    app = __import__("ratefold_for_ynab.web", fromlist=["create_app"]).create_app()
    url = f"http://{'localhost' if host in ('0.0.0.0', '127.0.0.1', '::') else host}:{port}/"
    print(f"{APP}: {url}")
    if not app.store.has_password:
        print(f"{APP}: first run - set a password and paste your YNAB token at {url}")
    if open_browser:
        import threading
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        from waitress import serve as waitress_serve
        waitress_serve(app, host=host, port=port, threads=8)
    except ImportError:
        print(f"{APP}: waitress is not installed, using the development server")
        app.run(host=host, port=port, threaded=True)
    return 0


def default_port() -> int:
    return int(os.environ.get("YNAB_FX_PORT", "8098"))
