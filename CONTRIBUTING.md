# Developing tether

A clone is the source of truth for the files; `./install.sh` copies it onto your machine.

## Where things are

```
bin/tether         the command: a dozen lines that run the package
lib/tetherlib/     the code (standard library only), one module per area: see docs/how-it-works.md#the-code
herdr/             the Herdr side: mods/ (the popups and menus) and layouts/
skills/            the two agent skills: tether (the commands) and tether-context (looking up facts)
docs/              what people read (install, using, context, configuration, troubleshooting) and how it works
tests/             unit tests, one file per module (helpers.py is shared), plus the installer, docs and module-structure checks
scripts/           for maintainers: test.sh, gen-help.sh, herdr-drift.sh, release.sh
install.sh get.sh  the installer, and the bootstrap behind the one-line install (both stay in the root: users run them)
VERSION            the version, read by the release workflow and the installer (a test keeps it equal to core.py)
```

The full table, with what each file installs to, is in [docs/how-it-works.md](docs/how-it-works.md#what-is-in-this-repository).

## Contributing a change

You do not need the installed copy to contribute, and the one-line install (a release download, no git history) is not a place to start from.
Work in a clone of your own fork:

1. **Fork** [s4moore/tether](https://github.com/s4moore/tether) on GitHub, clone your fork, and make a branch.
2. **Try the change** (below). Most changes can be tried without installing anything.
3. **Run the tests:** `python3 -m unittest discover -s tests` and `scripts/test.sh` (no Herdr or Claude needed).
4. **Keep the docs in step** (see *Changing behaviour?* below: `tests/test_docs.py` fails when a command or variable is undocumented).
5. **Open a pull request** to `main`. The `tests` workflow runs on it; the template lists what a reviewer will look for.

### Trying a change

- **A change to the `tether` command or `lib/tetherlib/`:** run it straight from the clone, no install: `./bin/tether <command>`. Point it at a
  scratch state folder so your real links and settings are untouched: `TETHER_STATE_DIR=$(mktemp -d) ./bin/tether list`. Commands that talk to
  Herdr (`open`, `delete`, `fork`) still reach your real Herdr.
- **A change to a popup or menu (`herdr/mods/`):** these only run inside Herdr, so install the clone: quit Herdr and run `./install.sh`
  (or, for an edit to an existing mod only, `HERDR_ALLOW_RUNNING=1 ./install.sh` with Herdr open: it reloads a changed `main.js` the next time
  the popup is opened; a *new* mod folder needs a restart). What it replaces is copied to `~/.tether-backups` first.
  `herdr-app do mod.open --name tether-settings` opens a mod and `herdr-app shot file.png` captures it.
- **To go back to a release:** `tether update` (or the one-line install) puts the released version over a clone's install.

### Keeping work safe

- **Edit the clone, never the installed files.** `./install.sh` copies the clone into `~/.local/bin`, `~/.local/lib` and Herdr's `mods` folder. An edit made
  to those copies is overwritten by the next install or `tether update` (the previous version is kept in `~/.tether-backups`, newest five).
- **`tether update` never touches your clone**, committed or not: it writes only to those installed locations. It replaces only
  the *installed* copy of your work, so run `./install.sh` from the clone again to carry on testing.
- **tether warns before updating over a clone's install.** `./install.sh` run from a git clone remembers that (`~/.local/state/tether/dev-install`).
  While that is so, `tether update` says so first, and whether the clone has uncommitted changes, and asks (as always, unless `-y`); Settings → Updates
  shows the same warning and the button reads **Update anyway**. Installing a release (the update, or the one-line command) ends the marker. To
  refresh your install from the clone instead, `git pull` there and run `./install.sh` again.
- Commit or stash before `git pull`, as usual: tether has no part in that.

## Day to day

- **Tests:** `python3 -m unittest discover -s tests` (no Herdr or Claude needed; the installer tests use a throwaway `HOME` and a fake
  `herdr-app`). `scripts/test.sh` also runs the unit tests with warnings as errors, and, when Herdr is installed, `herdr-app check` on every
  mod. In a test, patch the module that *defines* a name (`mock.patch.object(herdr, "herdr_ls")`).
- **Changing behaviour?** Update, in the same change: the README and the pages in `docs/`, `skills/tether/SKILL.md` (what agents read),
  `docs/how-it-works.md` and `docs/review.md`, then run `scripts/gen-help.sh` (regenerates `docs/tether-help.txt`).
  `tests/test_docs.py` fails when a command, an environment variable or a mod is missing from the docs.
- **Working on a popup?** `herdr-app do mod.open --name tether-settings` opens an installed mod (a running Herdr reloads a changed `main.js`
  the next time it is opened; a *new* mod folder needs a Herdr restart), `herdr-app shot file.png` saves the window and
  `herdr-app do overlay.close` closes it.
- **After upgrading Herdr:** `scripts/herdr-drift.sh` shows how each cloned mod differs from the Herdr original, and whether any shipped mod
  was edited in place (`--shipped` for only that).

## Releasing

Bump `VERSION` and `__version__` in `lib/tetherlib/core.py` (and the version in the README example), commit, then
`git tag vX.Y.Z && git push --tags`. The `release` workflow runs the tests, builds `tether-X.Y.Z.tar.gz` and its `.sha256` with
`scripts/release.sh`, and publishes them, which is what `get.sh` downloads.
