#!/usr/bin/env python3
"""Install a user-level systemd service or macOS LaunchAgent."""

import argparse
import os
import plistlib
import subprocess
import sys
from pathlib import Path

from mace.cli import default_data_dir
from mace.util import atomic_write

LABEL = "local.mace"


def quote(value):
    return (
        '"' + str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'
    )


def launch_agent(executable, data_dir):
    # launchd does not read shell profiles. Include both Homebrew install prefixes.
    search_path = os.pathsep.join(
        [
            str(executable.parent),
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
        ]
    )
    return {
        "Label": LABEL,
        "ProgramArguments": [
            str(executable),
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            "7820",
            "--data-dir",
            str(data_dir),
        ],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 3,
        "Umask": 0o077,
        "EnvironmentVariables": {"PATH": search_path},
        "StandardOutPath": str(data_dir / "service.stdout.log"),
        "StandardErrorPath": str(data_dir / "service.stderr.log"),
    }


def install_macos(executable, data_dir, start):
    path = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    atomic_write(path, plistlib.dumps(launch_agent(executable, data_dir)))
    target = f"gui/{os.getuid()}"
    if start:
        # A loaded job must be removed before a replacement plist can be loaded.
        loaded = subprocess.run(["launchctl", "print", f"{target}/{LABEL}"], capture_output=True)
        if loaded.returncode == 0:
            subprocess.run(["launchctl", "bootout", f"{target}/{LABEL}"], check=True)
        subprocess.run(["launchctl", "enable", f"{target}/{LABEL}"], check=True)
        subprocess.run(["launchctl", "bootstrap", target, str(path)], check=True)
    print(f"Installed {path}")
    print(f"Status: launchctl print {target}/{LABEL}")
    print(f"Logs: {data_dir / 'service.stderr.log'}")


def install_linux(executable, data_dir, start):
    unit = f"""[Unit]
Description=MACE local knowledge service
After=network.target

[Service]
Type=simple
ExecStart={quote(executable)} serve --host 127.0.0.1 --port 7820 --data-dir {quote(data_dir)}
Restart=on-failure
RestartSec=3
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths={quote(data_dir)}

[Install]
WantedBy=default.target
"""
    path = Path.home() / ".config/systemd/user/mace.service"
    atomic_write(path, unit.encode())
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    if start:
        subprocess.run(["systemctl", "--user", "enable", "--now", "mace.service"], check=True)
    print(f"Installed {path}")
    print("Status: systemctl --user status mace")


def main():
    parser = argparse.ArgumentParser(description="Install the MACE user service on Linux or macOS")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir())
    parser.add_argument(
        "--start", action="store_true", help="Enable and start the service after installation"
    )
    args = parser.parse_args()
    if sys.platform not in {"linux", "darwin"}:
        parser.error("User services require Linux (systemd) or macOS (launchd).")
    executable = Path(sys.executable).parent / "mace"
    if not executable.is_file():
        parser.error("Run this script using the Python environment where mace-local is installed.")
    data_dir = args.data_dir.expanduser().resolve()
    if any((p / ".git").exists() for p in [data_dir, *data_dir.parents]):
        parser.error("Runtime data must be outside a source repository.")
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    installer = install_macos if sys.platform == "darwin" else install_linux
    installer(executable, data_dir, args.start)
    print(f'Pair your browser using: "{executable}" pair --data-dir "{data_dir}"')


if __name__ == "__main__":
    main()
