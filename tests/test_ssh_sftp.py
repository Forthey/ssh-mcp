import os
import socket
import stat
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread
from time import sleep

import paramiko  # type: ignore[import-untyped]
import pytest

from ssh_mcp_server import ssh
from ssh_mcp_server.config import FilePassword, Profile
from ssh_mcp_server.download import download
from ssh_mcp_server.errors import ToolError

PASSWORD = "  fixture password  "
DATA = b"\0artifact\xff" * 100
LARGE = 128 * 1024


class Commands(paramiko.ServerInterface):  # type: ignore[misc]
    def __init__(self, transport: paramiko.Transport, stopping: Event) -> None:
        self.transport = transport
        self.stopping = stopping

    def check_auth_password(self, username: str, password: str) -> int:
        return int(
            paramiko.AUTH_SUCCESSFUL
            if (username, password) == ("diagnostics", PASSWORD)
            else paramiko.AUTH_FAILED
        )

    def check_channel_request(self, kind: str, chanid: int) -> int:
        return int(
            paramiko.OPEN_SUCCEEDED
            if kind == "session"
            else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        )

    def check_channel_exec_request(
        self, channel: paramiko.Channel, command: bytes
    ) -> bool:
        def reply() -> None:
            try:
                sleep(0.03)
                if command == b"large":
                    for _ in range(32):
                        channel.sendall(b"x" * LARGE)
                        channel.sendall_stderr(b"y" * LARGE)
                    channel.send_exit_status(7)
                elif command == b"timeout":
                    channel.sendall(b"partial")
                    self.stopping.wait(3)
                elif command == b"disconnect":
                    self.transport.close()
                elif command != b"no-status":
                    channel.sendall(command)
                    channel.send_exit_status(0)
            except (OSError, EOFError):
                return
            finally:
                channel.close()

        Thread(target=reply, daemon=True).start()
        return True


class FileHandle(paramiko.SFTPHandle):  # type: ignore[misc]
    def stat(self) -> paramiko.SFTPAttributes:
        return paramiko.SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))


class Files(paramiko.SFTPServerInterface):  # type: ignore[misc]
    def __init__(self, server: Commands, root: Path) -> None:
        super().__init__(server)
        self.root = root
        self.server = server

    def canonicalize(self, path: str) -> str:
        return "/" + str(
            (self.root / path.lstrip("/")).resolve().relative_to(self.root)
        )

    def stat(self, path: str) -> paramiko.SFTPAttributes | int:
        try:
            return paramiko.SFTPAttributes.from_stat(
                (self.root / path.lstrip("/")).stat()
            )
        except OSError as exc:
            return int(paramiko.SFTPServer.convert_errno(exc.errno))

    def open(
        self, path: str, flags: int, attr: paramiko.SFTPAttributes
    ) -> paramiko.SFTPHandle:
        if path.endswith("/break.bin"):
            self.server.transport.close()
        if path.endswith("/wait.bin"):
            self.server.stopping.wait(3)
        file = (self.root / path.lstrip("/")).open("rb")
        handle = FileHandle(flags)
        handle.readfile = file
        return handle


@pytest.fixture
def stand(tmp_path: Path) -> Iterator[tuple[Profile, Path]]:
    root = tmp_path / "remote"
    allowed = root / "logs"
    sibling = root / "logs-other"
    allowed.mkdir(parents=True)
    sibling.mkdir()
    for path in (
        allowed / "data.bin",
        allowed / "break.bin",
        allowed / "wait.bin",
        sibling / "data.bin",
    ):
        path.write_bytes(DATA)
    (allowed / "inside").symlink_to(allowed / "data.bin")
    (allowed / "outside").symlink_to(sibling / "data.bin")
    os.mkfifo(allowed / "fifo")
    key = paramiko.RSAKey.generate(2048)
    stopping = Event()
    workers: list[Thread] = []
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        listener.listen()
        listener.settimeout(0.1)

        def serve(peer: socket.socket) -> None:
            with peer, paramiko.Transport(peer) as transport:
                transport.add_server_key(key)
                transport.set_subsystem_handler(
                    "sftp", paramiko.SFTPServer, Files, root
                )
                transport.start_server(server=Commands(transport, stopping))
                channels = []
                while not stopping.is_set() and transport.is_active():
                    channel = transport.accept(0.05)
                    if channel is not None:
                        channels.append(channel)

        def accept() -> None:
            while not stopping.is_set():
                try:
                    peer, _ = listener.accept()
                except TimeoutError:
                    continue
                worker = Thread(target=serve, args=(peer,), daemon=True)
                workers.append(worker)
                worker.start()

        thread = Thread(target=accept, daemon=True)
        thread.start()
        known_hosts = tmp_path / "known_hosts"
        known_hosts.write_text(
            f"[127.0.0.1]:{port} {key.get_name()} {key.get_base64()}\n"
        )
        secret = tmp_path / "password"
        secret.touch(mode=0o600)
        secret.write_text(PASSWORD + "\n")
        profile = Profile(
            "127.0.0.1",
            port,
            "diagnostics",
            known_hosts,
            FilePassword(secret),
            (),
            {},
            ("/missing",),
            ("/logs",),
        )
        try:
            yield profile, secret
        finally:
            stopping.set()
            thread.join()
            for worker in workers:
                worker.join(timeout=3)


def test_ssh_output_and_failures(
    stand: tuple[Profile, Path],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    profile, secret = stand
    assert ssh.run(profile, "large") == {
        "exit_code": 7,
        "stdout": "x" * ssh.OUTPUT_LIMIT,
        "stderr": "y" * ssh.OUTPUT_LIMIT,
        "truncated": True,
    }
    for command, code in (
        ("no-status", "COMMAND_STATUS_UNAVAILABLE"),
        ("disconnect", "SSH_UNAVAILABLE"),
    ):
        with pytest.raises(ToolError) as error:
            ssh.run(profile, command)
        assert error.value.payload["code"] == code
    monkeypatch.setattr(ssh, "COMMAND_TIMEOUT", 0.3)
    with pytest.raises(ToolError) as timeout:
        ssh.run(profile, "timeout")
    assert timeout.value.payload["code"] == "COMMAND_TIMEOUT"
    assert timeout.value.payload["stdout"] == "partial"
    secret.write_text("wrong\n")
    with pytest.raises(ToolError) as auth:
        ssh.run(profile, "large")
    assert auth.value.payload["code"] == "AUTH_FAILED"
    assert PASSWORD not in caplog.text
    secret.write_text(PASSWORD)
    for pin in ("", "a", paramiko.RSAKey.generate(2048).get_base64()):
        profile.known_hosts.write_text(
            f"[{profile.host}]:{profile.port} ssh-rsa {pin}\n" if pin else ""
        )
        with pytest.raises(ToolError) as key_error:
            ssh.run(profile, "large")
        assert key_error.value.payload["code"] == "HOST_KEY_ERROR"


def test_sftp_paths_and_atomic_write(
    stand: tuple[Profile, Path], tmp_path: Path
) -> None:
    profile, _ = stand
    for remote, code in (
        ("/logs/outside", "NOT_ALLOWED"),
        ("/logs-other/data.bin", "NOT_ALLOWED"),
        ("/logs/fifo", "REMOTE_FILE_UNAVAILABLE"),
        ("/logs/break.bin", "REMOTE_FILE_UNAVAILABLE"),
    ):
        with pytest.raises(ToolError) as error:
            download(profile, remote, str(tmp_path / "output"))
        assert error.value.payload["code"] == code
        assert not (tmp_path / "output").exists()
    destination = tmp_path / "output"
    with ThreadPoolExecutor(2) as pool:
        calls = [
            pool.submit(download, profile, "/logs/inside", str(destination))
            for _ in range(2)
        ]
        outcomes = [call.exception() for call in calls]
    failures = [item for item in outcomes if isinstance(item, ToolError)]
    assert outcomes.count(None) == 1
    assert len(failures) == 1 and failures[0].payload["code"] == "DESTINATION_EXISTS"
    assert destination.read_bytes() == DATA
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    for allowed in (
        replace(profile, download_dirs=("/",)),
        replace(profile, download_files=("/logs-other/data.bin",), download_dirs=()),
    ):
        result = download(allowed, "/logs-other/data.bin", None)
        saved = Path(str(result["local_path"]))
        try:
            assert saved.read_bytes() == DATA
            assert result["bytes_written"] == len(DATA)
            assert stat.S_IMODE(saved.parent.stat().st_mode) == 0o700
        finally:
            saved.unlink()
            saved.parent.rmdir()
    destination.unlink()
    destination.symlink_to(tmp_path / "absent")
    with pytest.raises(ToolError) as conflict:
        download(profile, "/logs/data.bin", str(destination))
    assert conflict.value.payload["code"] == "DESTINATION_EXISTS"
    assert destination.is_symlink()
    assert {item.name for item in tmp_path.iterdir()} == {
        "remote",
        "known_hosts",
        "password",
        "output",
    }


def test_sftp_limits_and_cleanup(
    stand: tuple[Profile, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile, _ = stand
    monkeypatch.setattr(
        "ssh_mcp_server.download.mkdtemp", lambda **_: str(tmp_path / "private")
    )
    (tmp_path / "private").mkdir()
    monkeypatch.setattr("ssh_mcp_server.download.TRANSFER_LIMIT", 4)
    with pytest.raises(ToolError) as limit:
        download(profile, "/logs/data.bin", None)
    assert limit.value.payload["code"] == "TRANSFER_LIMIT"
    assert not (tmp_path / "private").exists()
    monkeypatch.setattr("ssh_mcp_server.download.TRANSFER_TIMEOUT", 0.5)
    with pytest.raises(ToolError) as timeout:
        download(profile, "/logs/wait.bin", str(tmp_path / "output"))
    assert timeout.value.payload["code"] == "TRANSFER_TIMEOUT"
    assert {item.name for item in tmp_path.iterdir()} == {
        "remote",
        "known_hosts",
        "password",
    }


def test_sftp_resolves_destination_parent(
    stand: tuple[Profile, Path], tmp_path: Path
) -> None:
    profile, _ = stand
    actual = tmp_path / "actual"
    (actual / "nested").mkdir(parents=True)
    (tmp_path / "alias").symlink_to(actual / "nested", target_is_directory=True)
    result = download(
        profile, "/logs/data.bin", str(tmp_path / "alias" / ".." / "output")
    )
    assert result["local_path"] == str(actual / "output")
    assert (actual / "output").read_bytes() == DATA
    assert not (tmp_path / "output").exists()
