"""Updates: is there a newer tether release, and installing it (`tether update`).

The check is one anonymous request to github.com for the address of the latest release (no version, no identifier is sent),
made at most once a day, and only while the setting `update_check` is on. The answer is kept in <state dir>/update.json so asking
again costs nothing. Installing downloads the release's own get.sh and runs it: the same checksum-verified path as the one-line
install, so there is one way to install, not two."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

from tetherlib import core, usage
from tetherlib.core import TetherError, env, load_config, state_dir

REPO = "s4moore/tether"
LATEST_URL = f"https://github.com/{REPO}/releases/latest"
GET_URL = f"https://github.com/{REPO}/releases/latest/download/get.sh"
CHECK_EVERY = 24 * 3600   # seconds between looks at GitHub
RETRY_AFTER = 3600        # after a failed look (no network): try again in an hour, not on every poll
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


def enabled():
    flag = env("UPDATE_CHECK")
    if flag:
        return flag.lower() in ("1", "yes", "true", "on")
    return bool(load_config().get("update_check", True))


def dev_clone():
    """The git clone this tether was installed from (install.sh leaves its path in <state dir>/dev-install when run from a clone, and
    removes the file when run from a release), or None. A clone that has since been deleted does not count."""
    try:
        with open(os.path.join(state_dir(), "dev-install")) as f:
            path = f.readline().strip()
    except OSError:
        return None
    return path if path and os.path.isdir(path) else None


def clone_dirty(path):
    """Does the clone have uncommitted changes? True / False, or None when git cannot say (no git, not a repository)."""
    try:
        out = subprocess.run(["git", "-C", path, "status", "--porcelain"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return bool(out.stdout.strip()) if out.returncode == 0 else None


def clone_note(clone, dirty):
    """What to tell someone whose tether was installed from a clone, before an update replaces the installed copy."""
    return (f"This tether was installed from a clone ({clone}){' and it has uncommitted changes' if dirty else ''}. Updating replaces the installed copy with the "
            f"release; the clone itself is untouched, and `./install.sh` there puts your version back.")


def cache_path():
    return os.path.join(state_dir(), "update.json")


def read_cache():
    return core._json_file(cache_path(), {})


def write_cache(data):
    try:
        os.makedirs(state_dir(), exist_ok=True)
        tmp = cache_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, cache_path())
    except OSError:
        pass


def version_tuple(text):
    return tuple(int(x) for x in text.split(".")) if isinstance(text, str) and VERSION_RE.match(text) else None


def fetch_latest():
    """-> the newest released version, e.g. "0.5.5". GitHub redirects /releases/latest to /releases/tag/vX.Y.Z: the address is the answer
    (no API, so no rate limit and no token)."""
    url = env("UPDATE_URL") or LATEST_URL
    req = urllib.request.Request(url, headers={"User-Agent": "tether-update-check"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        final = resp.geturl()
    version = final.rsplit("/v", 1)[-1].strip("/")
    if not version_tuple(version):
        raise TetherError("could not read a version from the latest release (is there a release yet?)")
    return version


def status(now=False):
    """What `tether update --check` reports. `now` looks at GitHub even if the answer is fresh or the automatic check is off
    (an explicit "Check now"); otherwise it looks only when the check is on and the last answer is a day old."""
    cache = read_cache()
    on = enabled()
    t = time.time()
    due = t - float(cache.get("checked", 0) or 0) > CHECK_EVERY and t - float(cache.get("tried", 0) or 0) > RETRY_AFTER
    error = None
    if now or (on and due):
        t0 = time.time()
        try:
            cache = {"checked": t, "tried": t, "latest": fetch_latest()}
            write_cache(cache)
            usage.record("update.check", "ok", seconds=usage.since(t0), forced=now)
        except (OSError, ValueError, TetherError) as e:   # URLError and timeouts are OSErrors
            error = str(e) if isinstance(e, TetherError) else "could not reach github.com"
            cache = dict(cache, tried=t)
            write_cache(cache)
            usage.record("update.check", "error", seconds=usage.since(t0), forced=now)
    clone = dev_clone()
    latest = cache.get("latest") if version_tuple(cache.get("latest")) else None
    current = core.__version__
    return {"current": current, "latest": latest, "enabled": on, "error": error, "clone": clone, "clone_dirty": clone_dirty(clone) if clone else None,
            "available": bool(latest) and version_tuple(latest) > version_tuple(current),
            "checked": cache.get("checked"), "notes": f"https://github.com/{REPO}/releases/tag/v{latest}" if latest else None}


def herdr_mods_dir():
    return os.path.join(os.environ.get("HERDR_DIR") or os.path.expanduser("~/.config/herdr-app"), "mods")


def tether_mods():
    try:
        return {d for d in os.listdir(herdr_mods_dir()) if d.startswith("tether-")}
    except OSError:
        return set()


def install(to):
    """Download the release's get.sh and run it. -> (ok, output, restart_needed). The installer insists that Herdr is not running because
    it rewrites one key of Herdr's shared.json; on an update that key already has its value, so running Herdr cannot lose it and the
    check is lifted here. It runs with no terminal, so it can never stop to ask a question."""
    before = tether_mods()
    with tempfile.TemporaryDirectory(prefix="tether-update.") as tmp:
        script = os.path.join(tmp, "get.sh")
        try:
            req = urllib.request.Request(env("UPDATE_GET_URL") or GET_URL, headers={"User-Agent": "tether-update"})
            with urllib.request.urlopen(req, timeout=30) as resp, open(script, "wb") as f:
                f.write(resp.read())
        except OSError:
            raise TetherError("could not download the installer from github.com")
        run_env = dict(os.environ, TETHER_VERSION=to, HERDR_ALLOW_RUNNING="1")
        proc = subprocess.run(["sh", script], env=run_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, start_new_session=True, timeout=600)
    return proc.returncode == 0, proc.stdout, bool(tether_mods() - before)


def update_cmd(args):
    as_json, yes = "--json" in args, "-y" in args or "--yes" in args
    if "--check" in args:
        st = status(now="--now" in args)
        if as_json:
            print(json.dumps(st))
        elif st["error"]:
            print(f"{st['error']}" + (f" (the last answer, from {time.strftime('%Y-%m-%d', time.localtime(st['checked']))}, was tether {st['latest']})" if st["latest"] and st["checked"] else ""))
        elif st["available"]:
            print(f"tether {st['latest']} is available (you have {st['current']}): "
                  + "run `tether update`" + f". What changed: {st['notes']}")
            if st["clone"]:
                print(clone_note(st["clone"], st["clone_dirty"]))
        elif st["latest"]:
            print(f"tether {st['current']} is up to date")
        else:
            print(st["error"] or "no check made yet" + ("" if st["enabled"] else " (automatic checks are off: tether config set update_check on)"))
        return
    st = status(now=True)
    if st["error"] or not st["latest"]:   # installing is a deliberate act: never on the strength of an old answer
        raise TetherError(st["error"] or "could not find the latest release")
    if not st["available"]:
        print(json.dumps({"ok": True, "updated": False, **st}) if as_json else f"tether {st['current']} is already the latest")
        return
    if st["clone"] and not as_json:
        print(clone_note(st["clone"], st["clone_dirty"]))
    if not yes:
        if as_json or not sys.stdin.isatty():
            raise TetherError("add -y to update without being asked")
        if input(f"Update tether {st['current']} -> {st['latest']}? [y/N] ").strip().lower() not in ("y", "yes"):
            print("not updated")
            return
    t0 = time.time()
    ok, output, restart = install(st["latest"])
    usage.record("update.install", "ok" if ok else "error", seconds=usage.since(t0), restart=restart)
    if ok:
        write_cache({"checked": time.time(), "tried": time.time(), "latest": st["latest"]})
    if as_json:
        print(json.dumps({"ok": ok, "updated": ok, "from": st["current"], "to": st["latest"], "restart": restart, "output": output[-2000:]}))
        if not ok:
            sys.exit(1)
        return
    print(output.rstrip())
    if not ok:
        sys.exit("tether: the update failed (the messages above say why and what was put back; docs/troubleshooting.md has more)")
    print(f"\nUpdated to tether {st['latest']}." + (" Restart Herdr to load the new windows." if restart else " Open a window again to pick up the new version."))
