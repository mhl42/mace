"""Platform branches plus installer output; native isolation is tested in boundaries."""

import importlib.util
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


def test_macos_requires_sandbox_without_fallback(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(extract.os, "access", lambda *args: False)
    with pytest.raises(MaceError, match="Network isolation is unavailable"):
        extract.converter_command([sys.executable, "-m", "mace.extract", "document.txt"])


def test_macos_keeps_paths_with_spaces_as_arguments(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(extract.os, "access", lambda *args: True)
    command = ["/Users/example/MACE App/.venv/bin/python", "-m", "mace.extract", "/tmp/source file.txt"]
    wrapped = extract.converter_command(command)
    assert wrapped[:3] == ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"]
    assert wrapped[3:] == command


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
