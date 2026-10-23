#!/usr/bin/env python3
"""Install a user-level service for the environment running this script."""

import argparse
import subprocess
import sys
from pathlib import Path

parser = argparse.ArgumentParser(description="Install the MACE Linux user service")
parser.add_argument("--data-dir", type=Path, default=Path.home() / ".local/share/mace")
parser.add_argument("--start", action="store_true", help="Enable and start the service after installation")
args = parser.parse_args()
executable = Path(sys.executable).parent / "mace"
if not executable.is_file():
    parser.error("Run this script using the Python environment where mace-local is installed.")
data_dir = args.data_dir.expanduser().resolve()
if any((p / ".git").exists() for p in [data_dir, *data_dir.parents]):
    parser.error("Runtime data must be outside a source repository.")


def quote(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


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
data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
path = Path.home() / ".config/systemd/user/mace.service"
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(unit)
subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
if args.start:
    subprocess.run(["systemctl", "--user", "enable", "--now", "mace.service"], check=True)
print(f"Installed {path}")
print("Pair your browser using: mace pair --data-dir " + str(data_dir))
print("Status: systemctl --user status mace")
