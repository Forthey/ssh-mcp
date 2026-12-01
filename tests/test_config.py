import subprocess
from pathlib import Path

import pytest

from ssh_mcp_server.config import Operation, load_config
from ssh_mcp_server.errors import ToolError
from ssh_mcp_server.server import _operation_command

EXAMPLE = Path(__file__).resolve().parents[1] / "config.example.toml"


def test_example_config() -> None:
    profile = load_config(EXAMPLE)["qa"]
    assert profile.port == 22
    assert profile.download_dirs == ("/srv/example/artifacts",)
    assert "service_logs" in profile.operations


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('host = "qa.example.test"', 'host = "qa.example.test"\nport = true'),
        ('host = "qa.example.test"', 'host = "qa.example.test"\nport = 65536'),
        ('source = "file"', 'source = "file"\nservice = "ssh"\naccount = "qa"'),
        ('known_hosts = "/home', 'known_hosts = "home'),
        ("min = 1, max = 200", "min = 201, max = 200"),
        ('name = "lines"', 'name = "service"'),
    ],
)
def test_invalid_config(tmp_path: Path, old: str, new: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(EXAMPLE.read_text().replace(old, new))
    with pytest.raises(ToolError) as error:
        load_config(path)
    assert error.value.payload["code"] == "INVALID_CONFIG"


def test_operation_passes_arguments_as_ordered_data() -> None:
    value = "'; printf extra; # $(printf substitution)\n"
    command = _operation_command(
        Operation(
            "Echo the arguments",
            'printf "%s|%s" "$1" "$2"',
            (
                {"name": "value", "type": "enum", "values": [value]},
                {"name": "count", "type": "integer", "min": -1, "max": 10},
            ),
        ),
        {"count": -1, "value": value},
    )
    result = subprocess.run(
        ["sh", "-c", command], check=True, capture_output=True, text=True
    )
    assert result.stdout == f"{value}|-1"
