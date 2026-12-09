# Installing tether

The short version is in the [README](../README.md#install). This page has the details.

## Requirements

| Needed | Why | Notes |
|---|---|---|
| macOS | what tether is developed on (see *Developed and tried with*) | Linux is untested; tether uses `fcntl` and `ps`, so Windows is out. |
| [Herdr](https://herdr.dev/download) | spaces, `herdr-app`, `hc` | `curl -fsSL https://releases.herdr.dev/app/install.sh \| sh`. Launch it once (it creates its config folder), then quit it. The installer shows this command if Herdr is missing |
| Python 3.9+ | runs `tether` (standard library only) | the macOS system `python3` is fine; on a new Mac the first use prompts to install the Xcode Command Line Tools (`xcode-select --install`) |
| `claude` CLI | the agent | `copilot` is optional (only `tether copilot` needs it) |
| `curl`, `tar`, `bash` | the installer | already on macOS |

## Install

**One line** (installs the latest release):

```
curl -fsSL https://raw.githubusercontent.com/s4moore/tether/main/get.sh | sh
```

Quit Herdr first: it rewrites its `shared.json` when it quits, and the installer refuses to run while it is
open. The script downloads the release tarball, **checks it against the published SHA-256**, and runs the
installer from it. For a specific version: `curl -fsSL .../get.sh | TETHER_VERSION=0.7.0 sh`.

**Prefer to read it first?** Piping a script into a shell asks you to trust it. Either read `get.sh`
([source](../get.sh)) and `install.sh`, or do it by hand:

```
git clone https://github.com/s4moore/tether && cd tether
./install.sh
```

(or download a release from the [releases page](https://github.com/s4moore/tether/releases), check the
`.sha256` file with `shasum -a 256 -c`, unpack it and run `./install.sh`).

**Make sure `tether` is on your `PATH`.** It is installed to `~/.local/bin`. If `tether` is "not found", add
that folder to your shell profile, then open a new terminal. Herdr restores tabs by typing `tether resume`
into them, so this matters:

```
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc
```

## What the installer changes

**What the installer changes** (nothing outside this list):

| Where | What |
|---|---|
| `~/.local/bin/tether`, `~/.local/lib/tetherlib/` | the tool: a small entry point, and the Python package it runs (replaced whole on upgrade) |
| `~/.claude/skills/tether/`, `~/.claude/skills/tether-context/`, links in `~/.agents/skills/` | the two skills, for Claude Code and Copilot CLI |
| `~/.config/herdr-app/mods/tether-*`, `layouts/tether.json` | the mods and the layout |
| `~/.config/herdr-app/shared.json` | sets `"layout": "tether"`; no other key is touched |
| `~/.local/state/tether/config.json` | `auto`: whether to back up in the background (asked; default no without a terminal) |
| `~/.claude/settings.json` | **only if you say yes** to "keep transcripts for 365 days": sets `cleanupPeriodDays` (an admin-managed setting would override it) |
| `~/.claude/settings.json`, `~/.copilot/hooks/tether.json` | **only if you say yes** to "back up a conversation just before it is compacted" (answer ahead of time with `TETHER_COMPACT_HOOK=yes`): adds tether's own `PreCompact` entry to Claude's file (nothing else in it is touched; the previous file is kept as `settings.json.tether-bak`) and writes Copilot's file if Copilot is installed. Uninstall removes both. Settings turns it on and off later |
| `~/.tether-backups/<time>/` | a copy of every file it replaced (the newest 5 runs are kept; identical files are not copied again) |

It checks every mod with `herdr-app check`; **if one does not load, it puts your previous mods, layout and
setting back** and tells you. It does not judge your Herdr by its version number: the mod load check above is the test. It asks
two optional questions on the terminal (never when there is none, so `curl | sh` in a script asks nothing;
answer ahead of time with `TETHER_AUTO_BACKUP=yes` and `CLAUDE_RETENTION_DAYS=365`). It is safe to re-run.

## Check it worked, upgrade, uninstall

**Check it worked.** Start Herdr (the sidebar changes to tether's) and, in a space, run `tether status`: you
should see the space name and what is linked (or "nothing linked yet"). `tether claude` starts a session that
the same command resumes later. `tether doctor` checks the whole setup and says how to fix each problem.

**Upgrade.** In Herdr: when a new release is out, the **gear** gets a blue dot; open it, go to *Updates* and press **Update**. From a terminal:
`tether update` (`tether update --check` only looks; `-y` skips the question). Both download the release's `get.sh` and run it, so it is the
same checksum-verified install as the one-line command, and it works while Herdr is running (it says so if a new window was added and Herdr
needs a restart to show it). If tether was installed from a git clone (`./install.sh` in a clone), `tether update` and Settings warn first (naming the clone and whether it has uncommitted changes; the button reads **Update anyway**), because an update
replaces the installed copy of work in progress. The clone itself is never touched: `./install.sh` there puts your version back. Or quit Herdr, run the install line again, or `git pull` and `./install.sh`. Your links and conversation backups are
not touched.

**The update check.** Once a day, tether asks github.com for the address of the latest release (an anonymous request: no version, no
identifier, nothing about you; GitHub sees your IP address like any server). The answer is kept in `~/.local/state/tether/update.json`. Off:
`tether config set update_check off` (or `TETHER_UPDATE_CHECK=0`, or the switch in Settings); `tether update --check --now` still looks when you ask.
Why running Herdr is fine for an update: the installer normally refuses because it rewrites one key of Herdr's `shared.json`, and on an update
that key already has its value.

**Uninstall.** Quit Herdr, then:

```
curl -fsSL https://raw.githubusercontent.com/s4moore/tether/main/get.sh | sh -s -- --uninstall
```

(or `./install.sh --uninstall` from a clone). It removes the tool, the skill, the mods and the layout, and
takes the `"layout"` line out of `shared.json` so Herdr uses its own again. It **keeps** your space links
(`~/.local/state/tether`) and your conversation backups (`~/.local/share/tether/backups`): delete them
yourself if you will not use tether again. A `cleanupPeriodDays` you let it set stays in
`~/.claude/settings.json`.

**Developed and tried with:** Herdr 0.1.16 to 0.1.18, macOS, Python 3.9, Claude Code 2.1. The mods are modified copies of Herdr's own (from
0.1.15 and 0.1.16), so a newer Herdr may change things underneath them. tether does not compare version numbers to find out: the installer
runs `herdr-app check` on each mod and puts your previous ones back if one does not load, and `tether doctor` checks that Herdr still has the
commands and the `ls` fields tether uses (it names whatever is missing). `./install.sh --uninstall` puts Herdr's own sidebar back.

Trouble? See [troubleshooting](troubleshooting.md).
