import subprocess
import sysconfig
from pathlib import Path

CLI = Path(sysconfig.get_path("scripts")) / "ssh-mcp-server"


def test_cli_help_lists_config() -> None:
    result = subprocess.run([CLI, "--help"], capture_output=True, text=True, check=True)

    assert "--config" in result.stdout


def test_cli_requires_config() -> None:
    result = subprocess.run([CLI], capture_output=True, text=True, check=False)

    assert result.returncode == 2
    assert "--config" in result.stderr


def test_cli_requires_absolute_config_path() -> None:
    result = subprocess.run(
        [CLI, "--config", "config.toml"], capture_output=True, text=True, check=False
    )

    assert result.returncode == 2
    assert "--config must be an absolute path" in result.stderr
