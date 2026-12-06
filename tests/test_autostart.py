"""Starting on login: the three platform files, without touching the real ones."""

import tempfile
import unittest
from pathlib import Path

from ratefold_for_ynab import autostart


class Renderers(unittest.TestCase):
    def test_linux_unit_runs_the_module(self):
        unit = autostart.render_systemd("/usr/bin/python3 -m ratefold_for_ynab serve")
        self.assertIn("ExecStart=/usr/bin/python3 -m ratefold_for_ynab serve", unit)
        self.assertIn("WantedBy=default.target", unit)      # user unit, no root
        self.assertIn("Restart=on-failure", unit)

    def test_macos_launchagent_splits_the_command(self):
        plist = autostart.render_launchd("/usr/bin/python3 -m ratefold_for_ynab serve")
        self.assertIn("<string>/usr/bin/python3</string>", plist)
        self.assertIn("<key>RunAtLoad</key><true/>", plist)
        self.assertIn("dk.clippy.ratefold_for_ynab", plist)

    def test_windows_startup_batch(self):
        cmd = autostart.render_windows("python -m ratefold_for_ynab serve")
        self.assertTrue(cmd.startswith("@echo off"))
        self.assertIn("python -m ratefold_for_ynab serve", cmd)

    def test_unsupported_platform_is_an_error_not_a_silent_noop(self):
        with self.assertRaises(SystemExit):
            autostart.target("plan9")
        with self.assertRaises(SystemExit):
            autostart.render("plan9")


class Paths(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_paths_are_the_normal_user_locations(self):
        self.assertEqual(autostart.target("linux", self.home),
                         self.home / ".config/systemd/user/ratefold-for-ynab.service")
        self.assertEqual(autostart.target("darwin", self.home),
                         self.home / "Library/LaunchAgents/dk.clippy.ratefold_for_ynab.plist")
        self.assertIn("Startup", str(autostart.target("win32", self.home)))

    def test_dry_run_writes_nothing(self):
        out = autostart.install("linux", home=self.home, dry_run=True)
        self.assertIn("would write", out)
        self.assertFalse(autostart.target("linux", self.home).exists())

    def test_install_then_remove(self):
        # install() would call systemctl; only the file part is exercised here
        path = autostart.target("linux", self.home)
        path.parent.mkdir(parents=True)
        path.write_text(autostart.render("linux"))
        self.assertEqual(autostart.status("linux", home=self.home).split(" - ")[0],
                         f"installed at {path}")
        self.assertIn("removed", autostart.remove("linux", home=self.home))
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
