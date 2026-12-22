# Backups and upgrades

## Where your data is

MACE keeps everything in one data directory:

| System | Default |
| --- | --- |
| macOS | `~/Library/Application Support/MACE` |
| Linux | `~/.local/share/mace` |

`--data-dir` on `mace serve` and `mace install-service` sets another one.

## Back up everything

For a full backup, including settings, agent connections, jobs and every vault (still encrypted), copy the whole data directory while MACE is stopped.

macOS, with the background service:

```bash
launchctl bootout "gui/$(id -u)/local.mace"
cp -R "$HOME/Library/Application Support/MACE" ~/mace-backup-$(date +%F)
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.mace.plist"
```

Linux, with the background service:

```bash
systemctl --user stop mace
cp -a ~/.local/share/mace ~/mace-backup-$(date +%F)
systemctl --user start mace
```

The backup holds API keys and connection records: keep it private. To restore, stop MACE, put the directory back, and start MACE.

## Export and import a project

Exports move one project between installations, or keep a portable copy of its knowledge. Both buttons are at the foot of the project's page list.

- **Export OKF bundle:** the pages as portable Markdown, with the captured sources.
- **Export project:** the same, plus the project's settings in MACE.

Both are ZIP files. They leave out page history, settings, API keys, agent connections, running jobs and vaults.

To import, choose **Import bundle** on **All projects** and pick an export or another OKF bundle. The import is checked first and becomes a **new** project; it never merges into an existing one. Broken links show as warnings. A bundle with a folder named `index.md` or `log.md` (names of files MACE writes), or named like the file of one of its pages, is refused with the path named; rename the folder and import again.

Each vault has its own backup: see [Vaults](vaults.md#back-up-and-restore-a-vault).

## Upgrade MACE

1. Run the two `pip install` lines from the [install guide](../get-started/install.md) again, with the new `VERSION`.
2. Restart MACE:

   ```bash
   launchctl kickstart -k "gui/$(id -u)/local.mace"   # macOS service
   systemctl --user restart mace                     # Linux service
   ```

   Or stop the foreground `mace serve` with Ctrl-C and start it again.
3. Reconnect your agents so they see new tools: start a new session, or reconnect MACE in the client (`/mcp` in Claude Code).

Releases and their notes are on the [releases page](https://github.com/mhl42/mace/releases); changes are summarised in the [changelog](../../CHANGELOG.md). Back up the data directory before a major upgrade.
