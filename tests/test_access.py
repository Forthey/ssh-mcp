import asyncio
from pathlib import Path
from sysconfig import get_path

from mcp.client import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

PROFILE = """
[servers.qa]
host = "127.0.0.1"
username = "diagnostics"
known_hosts = "/missing/known_hosts"
commands = ["true"]

[servers.qa.password]
source = "file"
path = "/missing/password"

[servers.qa.operations.count]
description = "Count lines"
script = 'printf "%s" "$1"'
parameters = [{name = "lines", type = "integer", min = 1, max = 10}]
"""


def test_access_and_reload(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(PROFILE)

    async def check() -> None:
        params = StdioServerParameters(
            command=str(Path(get_path("scripts")) / "ssh-mcp-server"),
            args=["--config", str(config)],
        )
        async with (
            stdio_client(params) as streams,
            ClientSession(*streams, read_timeout_seconds=6) as client,
        ):
            await client.initialize()
            tools = await client.list_tools()
            assert {tool.name for tool in tools.tools} == {
                "describe_access",
                "run_command",
                "run_operation",
                "download",
            }
            listing = await client.call_tool("describe_access")
            assert listing.structured_content == {"servers": ["qa"]}
            rights = await client.call_tool("describe_access", {"server": "qa"})
            assert rights.structured_content == {
                "server": "qa",
                "commands": ["true"],
                "operations": {
                    "count": {
                        "description": "Count lines",
                        "parameters": [
                            {"name": "lines", "type": "integer", "min": 1, "max": 10}
                        ],
                    }
                },
                "download_files": [],
                "download_dirs": [],
            }
            denied = await client.call_tool(
                "run_command", {"server": "qa", "command": "true "}
            )
            assert (
                denied.is_error and denied.structured_content["code"] == "NOT_ALLOWED"
            )
            invalid = await client.call_tool(
                "run_operation",
                {
                    "server": "qa",
                    "operation": "count",
                    "args": {"lines": True},
                },
            )
            assert (
                invalid.is_error
                and invalid.structured_content["code"] == "INVALID_ARGUMENT"
            )
            config.write_text(PROFILE.replace('["true"]', '["true "]'))
            admitted = await client.call_tool(
                "run_command", {"server": "qa", "command": "true "}
            )
            assert (
                admitted.is_error
                and admitted.structured_content["code"] == "SECRET_UNAVAILABLE"
            )
            config.write_text(PROFILE)
            revoked = await client.call_tool(
                "run_command", {"server": "qa", "command": "true "}
            )
            assert (
                revoked.is_error and revoked.structured_content["code"] == "NOT_ALLOWED"
            )
            config.write_text(PROFILE + "extra = 1\n")
            broken = await client.call_tool("describe_access")
            assert (
                broken.is_error
                and broken.structured_content["code"] == "INVALID_CONFIG"
            )

    asyncio.run(check())
