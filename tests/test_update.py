"""Updates: the check (cached, switchable, quiet offline) and `tether update`. Run: python3 -m unittest discover -s tests"""
import contextlib
import io
import json
import os
import time
import unittest
from unittest import mock

import helpers  # noqa: F401  (puts lib/ on the path)
from helpers import TetherTestCase
from tetherlib import cli, core, settings, update


class Fake:
    """urlopen stand-in: reports the address GitHub redirected to."""
    def __init__(self, url, body=b""):
        self.url, self.body = url, body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def geturl(self):
        return self.url

    def read(self):
        return self.body


def tag(v):
    return Fake(f"https://github.com/s4moore/tether/releases/tag/v{v}")


class UpdateCheck(TetherTestCase):
    def check(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            update.update_cmd(["--check", *args])
        return out.getvalue()

    def test_a_newer_release_is_reported_and_an_equal_or_older_one_is_not(self):
        with mock.patch.object(update.urllib.request, "urlopen", return_value=tag("99.0.0")):
            st = update.status()
        self.assertEqual((st["available"], st["latest"], st["current"]), (True, "99.0.0", core.__version__))
        self.assertTrue(st["notes"].endswith("/tag/v99.0.0"))
        for v in (core.__version__, "0.0.1"):
            os.remove(update.cache_path())
            with mock.patch.object(update.urllib.request, "urlopen", return_value=tag(v)):
                self.assertFalse(update.status()["available"], v)

    def test_versions_compare_as_numbers_not_text(self):
        self.assertGreater(update.version_tuple("0.10.0"), update.version_tuple("0.9.0"))
        self.assertIsNone(update.version_tuple("latest"))

    def test_the_answer_is_cached_for_a_day(self):
        with mock.patch.object(update.urllib.request, "urlopen", return_value=tag("99.0.0")) as op:
            update.status()
            update.status()
            self.assertEqual(op.call_count, 1)
            update.write_cache({"checked": time.time() - 2 * 86400, "tried": time.time() - 2 * 86400, "latest": "99.0.0"})
            update.status()
            self.assertEqual(op.call_count, 2)

    def test_it_never_asks_github_when_switched_off_but_check_now_still_does(self):
        settings.config_set("update_check", "off")
        with mock.patch.object(update.urllib.request, "urlopen", return_value=tag("99.0.0")) as op:
            st = update.status()
            self.assertEqual((op.call_count, st["enabled"], st["available"]), (0, False, False))
            self.assertTrue(update.status(now=True)["available"])
            self.assertEqual(op.call_count, 1)
        with mock.patch.dict(os.environ, {"TETHER_UPDATE_CHECK": "0"}), mock.patch.object(update.urllib.request, "urlopen") as op:
            update.status()
            self.assertEqual(op.call_count, 0)

    def test_no_network_is_quiet_keeps_the_last_answer_and_retries_in_an_hour(self):
        update.write_cache({"checked": time.time() - 2 * 86400, "tried": time.time() - 2 * 86400, "latest": "99.0.0"})
        with mock.patch.object(update.urllib.request, "urlopen", side_effect=OSError("offline")) as op:
            st = update.status()
            self.assertEqual((st["latest"], st["available"], bool(st["error"])), ("99.0.0", True, True))
            update.status()
            self.assertEqual(op.call_count, 1)   # not asked again on every poll

    def test_check_says_so_when_it_could_not_look_and_update_refuses_to_act_on_an_old_answer(self):
        update.write_cache({"checked": time.time() - 100, "tried": time.time() - 100, "latest": "99.0.0"})
        with mock.patch.object(update.urllib.request, "urlopen", side_effect=OSError("offline")):
            self.assertIn("could not reach", self.check("--now"))
            with self.assertRaises(core.TetherError):
                update.update_cmd(["-y"])

    def test_an_unreadable_redirect_is_an_error_not_a_version(self):
        with mock.patch.object(update.urllib.request, "urlopen", return_value=Fake("https://github.com/s4moore/tether/releases")):
            st = update.status(now=True)
        self.assertEqual((st["latest"], st["available"]), (None, False))
        self.assertTrue(st["error"])

    def test_check_prints_a_sentence_or_json(self):
        with mock.patch.object(update.urllib.request, "urlopen", return_value=tag("99.0.0")):
            self.assertIn("99.0.0 is available", self.check())
            self.assertTrue(json.loads(self.check("--json"))["available"])

    def test_the_setting_is_listed_and_on_by_default(self):
        row = next(r for r in settings.config_rows() if r["key"] == "update_check")
        self.assertEqual((row["value"], row["source"], row["group"]), (True, "default", "Updates"))


class UpdateInstall(TetherTestCase):
    def run_update(self, *args, latest="99.0.0", proc=None):
        out = io.StringIO()
        proc = proc or mock.Mock(returncode=0, stdout="==> done\nDone: tether 99.0.0\n")
        with mock.patch.object(update.urllib.request, "urlopen", side_effect=[tag(latest), Fake("", b"#!/bin/sh\n")]), \
                mock.patch.object(update.subprocess, "run", return_value=proc) as run, contextlib.redirect_stdout(out):
            try:
                update.update_cmd(list(args))
                code = 0
            except SystemExit as e:
                code = e.code
            except core.TetherError as e:
                code = str(e)
        return out.getvalue(), run, code

    def test_it_runs_the_release_installer_with_no_terminal_and_the_target_version(self):
        out, run, code = self.run_update("-y")
        self.assertEqual(code, 0)
        (cmd,), kw = run.call_args
        self.assertEqual(cmd[0], "sh")
        self.assertEqual((kw["env"]["TETHER_VERSION"], kw["env"]["HERDR_ALLOW_RUNNING"]), ("99.0.0", "1"))
        self.assertIs(kw["stdin"], update.subprocess.DEVNULL)
        self.assertTrue(kw["start_new_session"])   # no controlling terminal: the installer cannot stop to ask
        self.assertIn("Updated to tether 99.0.0", out)

    def test_it_asks_first_and_refuses_when_nobody_can_answer(self):
        with mock.patch.object(update.sys.stdin, "isatty", return_value=False):
            out, run, code = self.run_update()
        self.assertIn("-y", str(code))
        run.assert_not_called()
        with mock.patch.object(update.sys.stdin, "isatty", return_value=True), mock.patch("builtins.input", return_value="n"):
            out, run, code = self.run_update()
        self.assertIn("not updated", out)
        run.assert_not_called()

    def test_already_up_to_date_does_nothing(self):
        out, run, code = self.run_update("-y", latest=core.__version__)
        self.assertIn("already the latest", out)
        run.assert_not_called()

    def test_a_failed_install_exits_with_an_error_and_keeps_the_old_version_cached(self):
        out, run, code = self.run_update("-y", proc=mock.Mock(returncode=1, stdout="error: Herdr mods do not load\n"))
        self.assertIn("failed", str(code))
        self.assertIn("Herdr mods do not load", out)

    def mark_clone(self, path=None):
        path = path or self.dir   # any folder that exists
        with open(os.path.join(self.dir, "dev-install"), "w") as f:
            f.write(path + "\n")
        return path

    def test_an_install_from_a_clone_is_warned_about_and_then_updated_like_any_other(self):
        clone = self.mark_clone()
        with mock.patch.object(update, "clone_dirty", return_value=True):
            out, run, code = self.run_update("-y")
        self.assertEqual(code, 0)
        run.assert_called_once()   # a warning, not a block
        self.assertIn(clone, out)
        self.assertIn("uncommitted changes", out)
        self.assertIn("the clone itself is untouched", out)

    def test_without_y_the_warning_comes_before_the_question(self):
        self.mark_clone()
        with mock.patch.object(update, "clone_dirty", return_value=False), mock.patch.object(update.sys.stdin, "isatty", return_value=True), \
                mock.patch("builtins.input", return_value="n"):
            out, run, code = self.run_update()
        self.assertIn("installed from a clone", out)
        self.assertNotIn("uncommitted", out)
        self.assertIn("not updated", out)
        run.assert_not_called()

    def test_clone_dirty_reads_git_and_says_nothing_when_git_cannot(self):
        with mock.patch.object(update.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=" M a.py\n")):
            self.assertTrue(update.clone_dirty("/x"))
        with mock.patch.object(update.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="")):
            self.assertFalse(update.clone_dirty("/x"))
        with mock.patch.object(update.subprocess, "run", return_value=mock.Mock(returncode=128, stdout="")):
            self.assertIsNone(update.clone_dirty("/x"))
        with mock.patch.object(update.subprocess, "run", side_effect=OSError):
            self.assertIsNone(update.clone_dirty("/x"))

    def test_status_and_check_carry_the_clone_without_hiding_the_update(self):
        clone = self.mark_clone()
        with mock.patch.object(update.urllib.request, "urlopen", return_value=tag("99.0.0")), mock.patch.object(update, "clone_dirty", return_value=True):
            text = self.check_text()
            st = update.status()
        self.assertIn("run `tether update`", text)
        self.assertIn("installed from a clone", text)
        self.assertEqual((st["clone"], st["clone_dirty"], st["available"]), (clone, True, True))

    def check_text(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            update.update_cmd(["--check"])
        return out.getvalue()

    def test_a_marker_for_a_clone_that_is_gone_is_ignored(self):
        self.mark_clone(os.path.join(self.dir, "deleted"))
        self.assertIsNone(update.dev_clone())
        out, run, code = self.run_update("-y")
        self.assertEqual(code, 0)

    def test_json_reports_whether_herdr_needs_a_restart(self):
        mods = os.path.join(self.dir, "mods")
        os.makedirs(mods)
        with mock.patch.dict(os.environ, {"HERDR_DIR": self.dir}):
            def install(*a, **k):
                os.makedirs(os.path.join(mods, "tether-new-thing"))
                return mock.Mock(returncode=0, stdout="ok")
            out, run, code = self.run_update("-y", "--json", proc=None)
            self.assertFalse(json.loads(out)["restart"])
            with mock.patch.object(update.urllib.request, "urlopen", side_effect=[tag("99.1.0"), Fake("", b"x")]), \
                    mock.patch.object(update.subprocess, "run", side_effect=install), contextlib.redirect_stdout(io.StringIO()) as buf:
                update.update_cmd(["-y", "--json"])
            self.assertTrue(json.loads(buf.getvalue())["restart"])


if __name__ == "__main__":
    unittest.main()
