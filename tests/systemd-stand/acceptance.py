"""Проверка MVP через MCP-клиент на локальном Docker-стенде."""

import asyncio
import json
import secrets
import subprocess
from pathlib import Path
from sysconfig import get_path
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter, sleep

from mcp.client import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from ssh_mcp_server.config import load_config
from ssh_mcp_server.ssh import connect

IMAGE = "ssh-mcp-systemd-mvp:local"
SERVICE = "ssh-mcp-demo.service"
STATUS = f"systemctl is-active {SERVICE}"
EXTRA = "id -un"
ARTIFACT = "/srv/artifacts/control.bin"


def docker(*args: str, data: str | None = None, check: bool = True) -> str:
    result = subprocess.run(
        ["docker", *args], input=data, capture_output=True, text=True, check=False
    )
    if check and result.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


async def verify(config: Path, folder: Path, profile: str) -> None:
    params = StdioServerParameters(
        command=str(Path(get_path("scripts")) / "ssh-mcp-server"),
        args=["--config", str(config)],
    )
    async with (
        stdio_client(params) as streams,
        ClientSession(*streams, read_timeout_seconds=15) as client,
    ):
        await client.initialize()
        started = perf_counter()
        listing = await client.call_tool("describe_access")
        print(f"describe_access: {(perf_counter() - started) * 1000:.1f} ms")
        assert listing.structured_content == {"servers": ["qa"]}
        rules = await client.call_tool("describe_access", {"server": "qa"})
        assert rules.structured_content["commands"] == [STATUS]

        ssh_profile = load_config(config)["qa"]
        started = perf_counter()
        with connect(ssh_profile):
            print(f"SSH connect/auth: {(perf_counter() - started) * 1000:.1f} ms")

        started = perf_counter()
        status = await client.call_tool(
            "run_command", {"server": "qa", "command": STATUS}
        )
        print(f"run_command: {(perf_counter() - started) * 1000:.1f} ms")
        assert not status.is_error and status.structured_content["exit_code"] == 3, (
            status
        )
        assert status.structured_content["stdout"].strip() == "failed"

        started = perf_counter()
        logs = await client.call_tool(
            "run_operation",
            {
                "server": "qa",
                "operation": "service_logs",
                "args": {"service": SERVICE, "lines": 20},
            },
        )
        print(f"run_operation: {(perf_counter() - started) * 1000:.1f} ms")
        assert not logs.is_error and logs.structured_content["exit_code"] == 0, logs
        assert (
            "ssh-mcp-demo-intentional-failure" in logs.structured_content["stdout"]
        ), logs

        destination = folder / "download.bin"
        started = perf_counter()
        saved = await client.call_tool(
            "download",
            {
                "server": "qa",
                "remote_path": ARTIFACT,
                "local_path": str(destination),
            },
        )
        print(f"download: {(perf_counter() - started) * 1000:.1f} ms")
        expected = b"ssh-mcp\0artifact\xff\n"
        assert saved.structured_content == {
            "local_path": str(destination),
            "bytes_written": len(expected),
        }, saved
        assert destination.read_bytes() == expected

        request = {"server": "qa", "command": EXTRA}
        rejected = await client.call_tool("run_command", request)
        assert (
            rejected.is_error and rejected.structured_content["code"] == "NOT_ALLOWED"
        )
        replacement = folder / "replacement.toml"
        replacement.write_text(
            profile.replace(
                f"commands = [{json.dumps(STATUS)}]",
                f"commands = [{json.dumps(STATUS)}, {json.dumps(EXTRA)}]",
            )
        )
        replacement.replace(config)
        admitted = await client.call_tool("run_command", request)
        assert (
            not admitted.is_error
            and admitted.structured_content["stdout"].strip() == "diagnostics"
        ), admitted
        replacement.write_text(profile)
        replacement.replace(config)
        revoked = await client.call_tool("run_command", request)
        assert revoked.is_error and revoked.structured_content["code"] == "NOT_ALLOWED"
        print("MVP acceptance passed")


def main() -> None:
    container = docker(
        "run",
        "--rm",
        "-d",
        "--privileged",
        "--cgroupns=private",
        "--tmpfs",
        "/run",
        "-p",
        "127.0.0.1::22",
        IMAGE,
    )
    try:
        until = monotonic() + 30
        while (
            docker(
                "exec", container, "systemctl", "is-active", "ssh.service", check=False
            )
            != "active"
        ):
            if monotonic() >= until:
                raise RuntimeError("OpenSSH did not start in the systemd container.")
            sleep(0.25)
        port = int(docker("port", container, "22/tcp").rsplit(":", 1)[1])
        key_type, key, *_ = docker(
            "exec", container, "cat", "/etc/ssh/ssh_host_ed25519_key.pub"
        ).split()
        password = secrets.token_urlsafe(24)
        docker("exec", "-i", container, "chpasswd", data=f"diagnostics:{password}\n")
        docker("exec", container, "systemctl", "start", SERVICE, check=False)
        assert docker("exec", container, "systemctl", "is-failed", SERVICE) == "failed"
        with TemporaryDirectory(prefix="ssh-mcp-acceptance-") as directory:
            folder = Path(directory)
            password_file = folder / "password"
            password_file.touch(mode=0o600)
            password_file.write_text(password + "\n")
            pins = folder / "known_hosts"
            pins.write_text(f"[127.0.0.1]:{port} {key_type} {key}\n")
            config = folder / "config.toml"
            profile = f"""
[servers.qa]
host = "127.0.0.1"
port = {port}
username = "diagnostics"
known_hosts = {json.dumps(str(pins))}
commands = [{json.dumps(STATUS)}]
download_files = [{json.dumps(ARTIFACT)}]

[servers.qa.password]
source = "file"
path = {json.dumps(str(password_file))}

[servers.qa.operations.service_logs]
description = "Read fixture journal"
script = 'journalctl --no-pager -u "$1" -n "$2"'
parameters = [
    {{name = "service", type = "enum", values = [{json.dumps(SERVICE)}]}},
    {{name = "lines", type = "integer", min = 1, max = 200}},
]
"""
            config.write_text(profile)
            asyncio.run(verify(config, folder, profile))
    finally:
        docker("stop", "--time", "3", container)


if __name__ == "__main__":
    main()
