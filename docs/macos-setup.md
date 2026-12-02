# macOS setup

MACE runs as a local Python service with a browser interface on Intel and Apple Silicon Macs. Use a current macOS release with Python 3.11+ and Node.js 22+; the CI configuration targets macOS 15 on both architectures with Python 3.14. The named-vault backend, OCR size fix, synthetic PNG/PDF check, browser journeys, and packaging passed on both Mac architectures in [GitHub Actions](https://github.com/mhl42/mace/actions/runs/41806873568). Login-time LaunchAgent behavior still needs verification on a desktop.

## Install and run

1. Install Apple's Command Line Tools if you do not already have them:

   ```bash
   xcode-select --install
   ```

   Complete the installer before continuing. If the tools are already installed, skip this step.

2. Install [Homebrew](https://brew.sh/) using its official instructions. Follow its shell setup instructions so `brew` is on your PATH. Use a native terminal and native Homebrew installation: `/opt/homebrew` on Apple Silicon, `/usr/local` on Intel. Avoid mixing Rosetta and native packages.

3. Install the build tools and OCR engine:

   ```bash
   brew install python@3.14 node@22 tesseract
   export PATH="$(brew --prefix node@22)/bin:$PATH"
   python3.14 --version
   node --version
   tesseract --list-langs
   ```

   The [Python formula](https://formulae.brew.sh/formula/python@3.14) provides `python3.14`. [Node 22](https://formulae.brew.sh/formula/node@22) needs the explicit PATH entry because it is keg-only. [Tesseract](https://formulae.brew.sh/formula/tesseract) includes English (`eng`) data. Add the Node PATH line to `~/.zprofile` if you want it in future terminal sessions. Homebrew availability varies by OS/architecture; if a formula is unsupported on your Intel Mac, use native [Python](https://www.python.org/downloads/macos/) and [Node.js](https://nodejs.org/en/download) installers and a working Tesseract installation, then use that Python executable to create the virtual environment.

4. Clone the repository, or enter your existing checkout:

   ```bash
   mkdir -p ~/Developer
   cd ~/Developer
   git clone https://github.com/mhl42/mace.git
   cd mace
   ```

5. Install MACE and build the browser interface:

   ```bash
   python3.14 -m venv .venv
   .venv/bin/python -m pip install --require-hashes -r requirements.lock
   .venv/bin/python -m pip install --no-deps --no-build-isolation -e .
   cd frontend
   npm ci
   npm run build
   cd ..
   ```

6. Start MACE:

   ```bash
   .venv/bin/mace serve
   ```

   Open [http://127.0.0.1:7820](http://127.0.0.1:7820) and enter the pairing code printed in Terminal. Leave that terminal running; Ctrl-C stops MACE. Reading, manual editing, search, and export work without an API key. To synthesize imported sources, enter your OpenAI key and choose a model from the dropdown under **Settings & agents**. Save settings before testing the connection. The connection test makes a small billable request.

## Data and pairing

Pair each browser profile once, using the same site address (for example `http://127.0.0.1:7820`). MACE remembers that browser across service restarts and renews its one-year session when the workspace opens. **Disconnect this browser** in Settings forgets it; cleared cookies or a year without use require a new pairing. For a new pairing code, run this in a second terminal from the repository directory:

```bash
.venv/bin/mace pair
```

Codes expire after ten minutes and work once. Type the code yourself and do not give it to an agent. Pairing is necessary because loopback access proves nothing: each local process, and each agent that can send an HTTP request, can reach the port. The code travels through an owner-only socket in the data directory. OAuth approval for agents and unlocking/consent for vault contents stay separate, explicit steps.

The default data directory is `~/Library/Application Support/MACE`. If `XDG_DATA_HOME` is set, MACE instead uses `$XDG_DATA_HOME/mace`. Keep data outside the repository, and always quote paths containing spaces:

```bash
.venv/bin/mace serve --data-dir "$HOME/Library/Application Support/MACE"
```

Use the same `--data-dir` on `serve`, `pair`, and the service installer if you choose a custom location. Existing data in `~/.local/share/mace` can still be used by explicitly passing that directory. Do not run two MACE processes against the same data directory. To back up, stop MACE and copy the entire directory, including SQLite and settings; keep this backup private.

## Background service (optional)

Keep the repository and `.venv` at a stable location. Stop the foreground server first, then run as your normal logged-in user, without `sudo`:

```bash
.venv/bin/python scripts/install-user-service.py --start
launchctl print "gui/$(id -u)/local.mace"
```

The installer creates `~/Library/LaunchAgents/local.mace.plist`. MACE starts at login, restarts after failure, and stops at logout. This follows Apple's [per-user LaunchAgent model](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html). Both standard Homebrew binary directories are included in the service PATH so OCR also works outside your interactive shell. Moving the checkout or virtual environment requires rerunning the installer.

Logs are `service.stdout.log` and `service.stderr.log` inside the selected data directory. They are local files and are not automatically rotated. For the default location:

```bash
tail -n 50 "$HOME/Library/Application Support/MACE/service.stderr.log"
```

Restart after configuration changes:

```bash
launchctl kickstart -k "gui/$(id -u)/local.mace"
```

To configure persistent `MACE_*` limits, edit the plist's `EnvironmentVariables` dictionary, retaining its PATH, then reload it:

```bash
launchctl bootout "gui/$(id -u)/local.mace"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.mace.plist"
```

Rerunning the installer rewrites the plist, so reapply custom environment settings afterward. To stop and remove automatic startup (data is preserved):

```bash
launchctl bootout "gui/$(id -u)/local.mace"
rm "$HOME/Library/LaunchAgents/local.mace.plist"
```

## Troubleshooting and checks

- **Blank/missing interface:** run `npm ci` and `npm run build` inside `frontend`, then restart MACE.
- **Port 7820 or data directory already in use:** stop the previous foreground process or unload the LaunchAgent before starting another copy. Foreground use supports `--port 7822`.
- **OCR unavailable:** check `command -v tesseract` and `tesseract --list-langs`; `eng` must be present. If using a nonstandard installation, add its binary directory to the LaunchAgent PATH and reload it.
- **No approval page opens for a vault request:** check **Settings & agents → Vault requests**. MACE opens at most one page each 10 seconds; find other requests under **Vault**.
- **Pairing code refused:** codes work once and expire after ten minutes; run `.venv/bin/mace pair` (with your `--data-dir`, if custom) for a new one. Five incorrect codes in one minute cause a one-minute wait. `mace pair` needs the service to be running.
- **Extraction isolation unavailable:** macOS extraction requires `/usr/bin/sandbox-exec`. It denies network access to converters and their children, lets them write only to a temporary work directory, and denies reads of `/Users`, `/Volumes`, and the MACE data directory. If the OS removes it or disallows its use, extraction fails rather than running without isolation. Other workspace features remain available.
- **Large document failures:** split documents before importing. CPU, elapsed-time, output, page, and input-size limits apply on both platforms. Unlike Linux, macOS does not have an enforced 1.5-GiB address-space limit here.

If PDF/image extraction fails, run this safe check from the repository directory:

```bash
.venv/bin/python scripts/check-ocr.py
```

It generates its own PNG and scanned PDF, exercises the same isolated converter
used by the vault, and reports the failing stage. It never opens vaults or private
files and makes no model calls. Use the same Python environment and PATH as the
running service. Check `tesseract --list-langs` if the result says language data
is unavailable; a standard [Homebrew Tesseract installation](https://formulae.brew.sh/formula/tesseract)
includes English data. Restart the service after repairing OCR dependencies.
Extraction failures appear beside the vault import button. New versions stream
images directly to Tesseract, avoiding temporary PNG path and file-size failures.

To run development checks from the repository directory:

```bash
cd frontend
npx playwright install chromium
cd ..
TMPDIR=/tmp PYTEST_ADDOPTS="--basetemp=/tmp/mace-tests" ./scripts/check.sh
```

The fixed test directory makes temporary test files predictable. Pytest clears `/tmp/mace-tests` for each run; reserve it for these tests. The checks include real converter/OCR execution, network-denial probes for the converter and its children, API/MCP tests, browser journeys, and wheel packaging. They do not call a paid model or install a background service.

For next steps, see [agent connections](agent-connections.md) and [adding sources and knowledge](ingestion.md).
