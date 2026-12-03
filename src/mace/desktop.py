"""Shows a page in the owner's desktop session. Only the real service wires this in."""

import os
import shutil
import subprocess
import sys
import threading


def launcher(url):
    if sys.platform == "darwin":
        return ["/usr/bin/open", url]
    # Without a display, generic launchers start a console browser inside the service.
    # A systemd unit is confined (read-only home, private /tmp), so a browser that it
    # starts cannot reach the owner's running browser and its profile.
    if os.environ.get("INVOCATION_ID") or not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        return None
    command = shutil.which("xdg-open")
    return [command, url] if command else None


def open_page(url):
    """Best effort. The workspace also shows each pending request, so a failure loses nothing."""
    command = launcher(url)
    if not command:
        return False

    def run():
        try:
            subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    threading.Thread(target=run, daemon=True).start()
    return True
