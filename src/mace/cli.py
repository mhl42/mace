import argparse
import os
import socket
import sys
from pathlib import Path

from .errors import MaceError


def default_data_dir():
    if os.environ.get("XDG_DATA_HOME"):
        return Path(os.environ["XDG_DATA_HOME"]) / "mace"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/MACE"
    return Path.home() / ".local/share/mace"


def main():
    parser = argparse.ArgumentParser(prog="mace", description="Local knowledge for people and agents")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Run the localhost service")
    serve.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1", "::1"])
    serve.add_argument("--port", type=int, default=7820)
    serve.add_argument("--data-dir", type=Path, default=default_data_dir())
    pair = commands.add_parser("pair", help="Print a fresh short-lived browser pairing code")
    pair.add_argument("--data-dir", type=Path, default=default_data_dir())
    args = parser.parse_args()
    data_dir = args.data_dir.expanduser().resolve()
    if args.command == "pair":
        try:
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(3)
                pointer = data_dir / "control.path"
                target = pointer.read_text() if pointer.exists() else str(data_dir / "control.sock")
                sock.connect(target)
                sock.sendall(b"pair\n")
                print(sock.recv(256).decode().strip())
        except OSError:
            parser.error("MACE is not running at this data directory.")
        return
    if not 1 <= args.port <= 65535:
        parser.error("Port must be 1–65535.")
    if any((p / ".git").exists() for p in [data_dir, *data_dir.parents]):
        parser.error("Keep runtime data outside a source repository.")
    import uvicorn

    from .api import create_app

    try:
        app = create_app(data_dir, args.port, announce=True, host=args.host)
        uvicorn.run(app, host=args.host, port=args.port, access_log=False, proxy_headers=False)
    except MaceError as exc:
        parser.error(exc.message)
