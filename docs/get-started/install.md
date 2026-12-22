# Install MACE

MACE runs on macOS and Linux with Python 3.11 or later. Each release includes the built browser app, so you don't need Node.js unless you build from source.

## Prerequisites

| System | Command |
| --- | --- |
| macOS | `brew install python@3.14 tesseract` |
| Ubuntu or Debian | `sudo apt-get install python3-venv tesseract-ocr tesseract-ocr-eng libseccomp2` |

- **Tesseract** with English data reads scanned PDFs and images. Without it MACE still works, but it can't read text from images.
- **libseccomp2** (Linux) isolates the document converters. macOS uses the built-in `/usr/bin/sandbox-exec`.
- **Intel Macs:** Homebrew builds Python and Tesseract from source there, which can take an hour. The installer from [python.org](https://www.python.org/downloads/macos/) is faster.

## Install a release

```bash
VERSION=0.5.2
URL=https://github.com/mhl42/mace/releases/download/v$VERSION
python3 -m venv ~/.local/share/mace-app
~/.local/share/mace-app/bin/pip install --require-hashes -r "$URL/requirements.lock"
~/.local/share/mace-app/bin/pip install --no-deps "$URL/mace_local-$VERSION-py3-none-any.whl"
```

On macOS with Homebrew, use `python3.14` instead of `python3`.

The first `pip install` takes the exact dependency versions the release was tested with, checked against their hashes. Releases are listed on the [releases page](https://github.com/mhl42/mace/releases). To check a download, compare it with the release's `SHA256SUMS`, or run `gh attestation verify <file> --repo mhl42/mace`.

## Start MACE

```bash
~/.local/share/mace-app/bin/mace serve
```

Open <http://127.0.0.1:7820> and enter the pairing code that MACE prints. Then continue with [your first project](first-project.md).

`mace serve` accepts these options:

| Option | Default | Meaning |
| --- | --- | --- |
| `--data-dir PATH` | see below | Where MACE keeps its data. |
| `--port N` | `7820` | Port on the loopback address. |
| `--host` | `127.0.0.1` | `127.0.0.1` or `::1`. MACE never binds a public address. |
| `--public-origin URL` | none | Reach MACE through a private HTTPS proxy. See [remote access](../guides/remote-access.md). |

The default data directory is `~/Library/Application Support/MACE` on macOS and `~/.local/share/mace` on Linux. If `XDG_DATA_HOME` is set, MACE uses `$XDG_DATA_HOME/mace` on either system. MACE refuses a data directory inside a Git repository, and only one MACE process may use a data directory. Quote paths that contain spaces.

## Run MACE as a service

Stop a foreground `mace serve` with Ctrl-C. Then, as your normal user and without `sudo`:

```bash
~/.local/share/mace-app/bin/mace install-service --start
```

Pass the same `--data-dir` and `--public-origin` you would give `mace serve`. The service runs the `mace` that installed it, so keep that environment where it is; if you move it, run the installer again.

### macOS

The installer writes `~/Library/LaunchAgents/local.mace.plist`. MACE starts at login, restarts after a failure and stops at logout.

```bash
launchctl print "gui/$(id -u)/local.mace"          # status
launchctl kickstart -k "gui/$(id -u)/local.mace"   # restart
```

Logs are `service.stdout.log` and `service.stderr.log` in the data directory. They aren't rotated.

To stop MACE and remove the service (your data stays):

```bash
launchctl bootout "gui/$(id -u)/local.mace"
rm ~/Library/LaunchAgents/local.mace.plist
```

### Linux

The installer writes a systemd user unit, `~/.config/systemd/user/mace.service`. With `--start` it enables the unit, so MACE starts at login, and starts it now. Without `--start`, run `systemctl --user enable --now mace` yourself.

```bash
systemctl --user status mace
systemctl --user restart mace
journalctl --user -u mace      # logs
```

User services usually stop when you log out. To keep MACE running after logout or before login, enable lingering for your user (`loginctl enable-linger`, which may need an administrator).

### Settings for the service

`MACE_*` environment variables change limits such as the largest input. See [configuration](../reference/configuration.md). To set them for the service:

- **macOS:** add them to the plist's `EnvironmentVariables` dictionary (keep its `PATH`), then run `launchctl bootout "gui/$(id -u)/local.mace"` and `launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/local.mace.plist`. Running the installer again rewrites the plist, so add them again afterwards.
- **Linux:** run `systemctl --user edit mace`, add the variables under `[Service]` as `Environment=NAME=value`, then restart.

## Build from source

For development or unreleased changes you also need Node.js 22 or later.

```bash
# macOS:  brew install python@3.14 node@22 tesseract
#         export PATH="$(brew --prefix node@22)/bin:$PATH"
git clone https://github.com/mhl42/mace.git
cd mace
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.lock
.venv/bin/pip install --no-deps --no-build-isolation -e .
(cd frontend && npm ci && npm run build)
.venv/bin/mace serve
```

After pulling changes, rebuild the frontend and restart MACE. To work on MACE, see [CONTRIBUTING](../../CONTRIBUTING.md).

## Update

See [backups and upgrades](../guides/backups-and-upgrades.md).
