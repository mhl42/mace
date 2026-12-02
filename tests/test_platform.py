"""Platform branches plus installer output; native isolation is tested in boundaries."""

import importlib.util
import os
import plistlib
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from mace import cli, extract
from mace.errors import MaceError


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_default_data_location(monkeypatch, tmp_path, platform):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    expected = "Library/Application Support/MACE" if platform == "darwin" else ".local/share/mace"
    assert cli.default_data_dir() == tmp_path / expected
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "custom"))
    assert cli.default_data_dir() == tmp_path / "custom/mace"


def test_macos_requires_sandbox_without_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(extract.os, "access", lambda *args: False)
    with pytest.raises(MaceError, match="Converter isolation is unavailable"):
        extract.converter_command([sys.executable, "-m", "mace.extract", "document.txt"], tmp_path)


def test_macos_profile_confines_files_and_keeps_paths_as_arguments(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(extract.os, "access", lambda *args: True)
    monkeypatch.setattr(extract, "PRIVATE_PATHS", {"/Users/example/Library/MACE (data)"})
    command = ["/Users/example/MACE App/.venv/bin/python", "-m", "mace.extract", "/tmp/source file.txt"]
    wrapped = extract.converter_command(command, tmp_path)
    assert wrapped[0] == "/usr/bin/sandbox-exec" and wrapped[-len(command) :] == command
    profile = wrapped[wrapped.index("-p") + 1]
    assert profile.startswith("(version 1)(allow default)(deny network*)(deny file-write*)")
    assert "(deny file-read* " in profile and '(allow file-write* (subpath (param "WORK"))' in profile
    # Paths travel as parameters, never inside the profile text, so no quoting can break it.
    defines = dict(item.split("=", 1) for item in wrapped[1 : wrapped.index("-p")] if item != "-D")
    assert defines["WORK"] == extract.os.path.realpath(tmp_path)
    assert "/Users/example/Library/MACE (data)" in defines.values()
    assert "MACE (data)" not in profile


def test_macos_limits_do_not_require_linux_memory_limit(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    setlimit = Mock()
    monkeypatch.setattr(extract.resource, "setrlimit", setlimit)
    extract.sandbox_limits()
    limits = {args[0] for args, _ in setlimit.call_args_list}
    assert limits == {
        extract.resource.RLIMIT_CPU,
        extract.resource.RLIMIT_FSIZE,
        extract.resource.RLIMIT_NOFILE,
    }


@pytest.fixture
def installer():
    spec = importlib.util.spec_from_file_location(
        "mace_service_installer", Path(__file__).parents[1] / "scripts/install-user-service.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("loaded", [False, True])
def test_launchagent_install_and_restart(installer, monkeypatch, tmp_path, loaded):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    run = Mock(return_value=subprocess.CompletedProcess([], 0 if loaded else 113))
    monkeypatch.setattr(installer.subprocess, "run", run)
    executable = tmp_path / "MACE App/.venv/bin/mace"
    data = tmp_path / "Library/Application Support/MACE"
    installer.install_macos(executable, data, True)
    path = tmp_path / "Library/LaunchAgents/local.mace.plist"
    config = plistlib.loads(path.read_bytes())
    assert config["ProgramArguments"] == [
        str(executable),
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        "7820",
        "--data-dir",
        str(data),
    ]
    assert config["RunAtLoad"] and config["KeepAlive"] == {"SuccessfulExit": False}
    assert config["Umask"] == 0o077
    assert path.stat().st_mode & 0o777 == 0o600
    assert "/opt/homebrew/bin" in config["EnvironmentVariables"]["PATH"].split(":")
    assert "/usr/local/bin" in config["EnvironmentVariables"]["PATH"].split(":")
    assert Path(config["StandardErrorPath"]).parent == data
    commands = [call.args[0][1] for call in run.call_args_list]
    assert commands == (
        ["print", "bootout", "enable", "bootstrap"] if loaded else ["print", "enable", "bootstrap"]
    )


def test_linux_installer_respects_selected_data_directory(installer, monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    run = Mock()
    monkeypatch.setattr(installer.subprocess, "run", run)
    installer.install_linux(tmp_path / ".venv/bin/mace", tmp_path / "data folder", True)
    unit = (tmp_path / ".config/systemd/user/mace.service").read_text()
    assert f'--data-dir "{tmp_path}/data folder"' in unit
    assert "UMask=0077" in unit
    assert run.call_args.args[0] == ["systemctl", "--user", "enable", "--now", "mace.service"]


def test_approval_page_launcher_per_platform(monkeypatch):
    from mace import desktop

    url = "http://127.0.0.1:7820/?vault_request=abc"
    monkeypatch.setattr(sys, "platform", "darwin")
    assert desktop.launcher(url) == ["/usr/bin/open", url]
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(desktop.shutil, "which", lambda name: "/usr/bin/" + name)
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "INVOCATION_ID"):
        monkeypatch.delenv(name, raising=False)
    # No display: a generic launcher would start a console browser inside the service.
    assert desktop.launcher(url) is None and desktop.open_page(url) is False
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert desktop.launcher(url) == ["/usr/bin/xdg-open", url]
    # A confined systemd unit cannot reach the owner's running browser.
    monkeypatch.setenv("INVOCATION_ID", "unit")
    assert desktop.launcher(url) is None
    monkeypatch.delenv("INVOCATION_ID")
    monkeypatch.setattr(desktop.shutil, "which", lambda name: None)
    assert desktop.launcher(url) is None


def test_only_the_announced_service_opens_pages_and_obeys_the_setting(monkeypatch, tmp_path):
    from mace import api

    opened = []
    monkeypatch.setattr(api.desktop, "open_page", lambda url: opened.append(url) or True)
    quiet = api.create_app(tmp_path / "quiet", start_workers=False)
    assert quiet.state.service.vault.opener is None
    app = api.create_app(tmp_path / "served", start_workers=False, announce=True)
    vault = app.state.service.vault
    vault.opener("page-1")
    app.state.credentials.save_settings(open_vault_requests=False)
    vault.opener("page-2")
    assert opened == ["page-1"]


def test_ocr_program_directory_stays_readable_beside_private_data(monkeypatch, tmp_path):
    program = tmp_path / "case" / "tesseract"
    program.parent.mkdir()
    program.write_text("#!/bin/sh\n")
    program.chmod(0o700)
    monkeypatch.setenv("PATH", str(program.parent))
    # The program's prefix also holds private data, so the prefix as a whole stays closed.
    paths = extract.runtime_paths([os.path.realpath(tmp_path / "other" / "data")])
    assert os.path.realpath(program.parent) in paths
    assert os.path.realpath(tmp_path) not in paths
