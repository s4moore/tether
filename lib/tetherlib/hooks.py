"""Hooks: have Claude Code and Copilot CLI copy a conversation to the backup just before they compact it (`tether hooks`).

Both agents run a command before compaction and tell it which session it is. The hook is `tether backup --hook --agent <agent>`; this module
adds it to, and removes it from, the agents' own configuration: an entry in Claude's settings.json (shared with whatever else is there,
so only tether's entry is ever added or removed) and a file of tether's own in Copilot's hooks folder."""

import json
import os
import shlex
import shutil
import sys

from tetherlib import core, store
from tetherlib.core import TetherError

TIMEOUT = 60
MARKER = "backup --hook"


def tether_command():
    installed = os.path.expanduser("~/.local/bin/tether")
    return shlex.quote(installed if os.path.exists(installed) else os.path.abspath(sys.argv[0]))


def claude_settings():
    return os.path.join(store._claude_home(), "settings.json")


def copilot_hook_file():
    return os.path.join(store._copilot_home(), "hooks", "tether.json")


def _ours(command):
    return isinstance(command, str) and MARKER in command and "tether" in command


def _read_settings(path):
    try:
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise TetherError(f"{path} is not valid JSON; fix it (nothing was changed)")
    if not isinstance(data, dict):
        raise TetherError(f"{path} is not a JSON object; nothing was changed")
    return data


def _entries(data):
    """tether's hook commands in a Claude settings object."""
    hooks = data.get("hooks")
    entries = hooks.get("PreCompact") if isinstance(hooks, dict) else None
    return [h for e in entries or [] if isinstance(e, dict) for h in e.get("hooks") or [] if isinstance(h, dict) and _ours(h.get("command"))]


def status():
    """-> {"claude": bool, "copilot": bool}: is the hook in place for each agent. Never raises."""
    try:
        claude = bool(_entries(_read_settings(claude_settings())))
    except TetherError:
        claude = False
    copilot = False
    try:
        with open(copilot_hook_file()) as f:
            copilot = any(_ours(h.get("bash")) for h in json.load(f).get("hooks", {}).get("preCompact", []))
    except (OSError, ValueError, AttributeError):
        pass
    return {"claude": claude, "copilot": copilot}


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        shutil.copy2(path, path + ".tether-bak")   # the last version before tether changed it
    tmp = path + ".tether-tmp"
    mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o600
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def plan():
    """What install would add, as (agent, file, text) rows, for showing before anything is written."""
    cmd = tether_command()
    rows = []
    if os.path.isdir(store._claude_home()):
        rows.append(("claude", claude_settings(), f'"PreCompact" hook: {cmd} backup --hook --agent claude'))
    if os.path.isdir(store._copilot_home()):
        rows.append(("copilot", copilot_hook_file(), f'"preCompact" hook: {cmd} backup --hook --agent copilot'))
    return rows


def install():
    """Add the hook for every agent that is installed. -> sentences saying what was done."""
    cmd, done = tether_command(), []
    if os.path.isdir(store._claude_home()):
        path = claude_settings()
        data = _read_settings(path)
        if _entries(data):
            done.append("Claude: already in place")
        else:
            hooks, lst = data.get("hooks", {}), None
            lst = hooks.get("PreCompact", []) if isinstance(hooks, dict) else None
            if not isinstance(hooks, dict) or not isinstance(lst, list):
                raise TetherError(f"{path} has a \"hooks\" section tether does not understand; nothing was changed")
            data["hooks"], hooks["PreCompact"] = hooks, lst
            lst.append({"matcher": "manual|auto", "hooks": [{"type": "command", "command": f"{cmd} backup --hook --agent claude", "timeout": TIMEOUT}]})
            _write(path, data)
            done.append(f"Claude: added a PreCompact hook to {path}")
    if os.path.isdir(store._copilot_home()):
        path = copilot_hook_file()
        _write(path, {"version": 1, "hooks": {"preCompact": [{"type": "command", "bash": f"{cmd} backup --hook --agent copilot", "timeoutSec": TIMEOUT}]}})
        done.append(f"Copilot: wrote {path}")
    if not done:
        raise TetherError("neither Claude Code nor Copilot CLI was found, so there is nothing to hook into")
    return done


def remove():
    """Take tether's hook out of both agents; anything else in their configuration is left exactly as it was. -> sentences."""
    done = []
    path = claude_settings()
    if os.path.exists(path):
        data = _read_settings(path)
        hooks = data.get("hooks")
        entries = hooks.get("PreCompact") if isinstance(hooks, dict) else None
        if _entries(data):
            kept = []
            for e in entries:
                if isinstance(e, dict) and isinstance(e.get("hooks"), list):
                    e = dict(e, hooks=[h for h in e["hooks"] if not (isinstance(h, dict) and _ours(h.get("command")))])
                    if not e["hooks"]:
                        continue
                kept.append(e)
            if kept:
                hooks["PreCompact"] = kept
            else:
                del hooks["PreCompact"]
                if not hooks:
                    del data["hooks"]
            _write(path, data)
            done.append(f"Claude: removed the PreCompact hook from {path}")
    path = copilot_hook_file()
    if os.path.exists(path):
        os.remove(path)
        done.append(f"Copilot: removed {path}")
    return done or ["no tether hook was installed"]


def hooks_cmd(args):
    flags, vals, words = core.parse_opts(args, flags=("--json", "-y", "--yes"))
    action = words[0] if words else "status"
    if action == "status":
        st = status()
        print(json.dumps(st) if "--json" in flags else "\n".join(f"{a:<8} {'on' if on else 'off'}" for a, on in st.items()))
    elif action == "install":
        if "-y" not in flags and "--yes" not in flags:
            if not sys.stdin.isatty():
                raise TetherError("add -y to install without being asked")
            for agent, path, text in plan():
                print(f"{agent}: {path}\n    {text}")
            if input("Back up a conversation just before it is compacted? [y/N] ").strip().lower() not in ("y", "yes"):
                print("nothing changed")
                return
        print("\n".join(install()))
    elif action == "remove":
        print("\n".join(remove()))
    else:
        sys.exit("usage: tether hooks [status | install [-y] | remove] [--json]")
