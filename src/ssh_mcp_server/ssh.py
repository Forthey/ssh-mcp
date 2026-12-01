import logging
import socket
from collections.abc import Iterator
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from threading import BoundedSemaphore, Event, Thread, Timer
from time import monotonic, sleep
from typing import cast

import paramiko  # type: ignore[import-untyped]

from .config import Profile
from .errors import ToolError
from .secrets import read_password

CONNECT_TIMEOUT = 10.0
COMMAND_TIMEOUT = 30.0
OUTPUT_LIMIT = 64 * 1024
Address = tuple[
    socket.AddressFamily,
    socket.SocketKind,
    int,
    str,
    tuple[str, int] | tuple[str, int, int, int] | tuple[int, bytes],
]
_resolver_slots = BoundedSemaphore(8)

# Диагностика библиотеки может содержать данные, полученные от удалённой стороны.
_LOG_CHANNEL = "ssh_mcp_server.ssh_wire"
logging.getLogger(_LOG_CHANNEL).setLevel(logging.CRITICAL + 1)


def remaining(deadline: float) -> float:
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


def _resolve(host: str, port: int, deadline: float) -> list[Address]:
    if not _resolver_slots.acquire(timeout=remaining(deadline)):
        raise TimeoutError
    answer: Future[list[Address]] = Future()

    def lookup() -> None:
        try:
            answer.set_result(
                list(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
            )
        except (OSError, UnicodeError) as exc:
            answer.set_exception(exc)
        finally:
            _resolver_slots.release()

    try:
        Thread(target=lookup, daemon=True).start()
    except RuntimeError:
        _resolver_slots.release()
        raise
    return answer.result(timeout=remaining(deadline))


def _connect_socket(profile: Profile, deadline: float) -> socket.socket:
    for family, kind, protocol, _, address in _resolve(
        profile.host, profile.port, deadline
    ):
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(remaining(deadline))
            sock.connect(address)
        except TimeoutError:
            sock.close()
            remaining(deadline)
        except OSError:
            sock.close()
        else:
            return sock
    raise OSError("No reachable SSH address")


@contextmanager
def watchdog(sock: socket.socket, deadline: float) -> Iterator[None]:
    def interrupt() -> None:
        # exec и подтверждение SFTP-подсистемы в Paramiko ждут без тайм-аута канала.
        with suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)

    timer = Timer(remaining(deadline), interrupt)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        timer.join()


def ssh_unavailable() -> ToolError:
    return ToolError(
        "SSH_UNAVAILABLE", "The SSH connection is unavailable or timed out."
    )


@contextmanager
def connect(profile: Profile) -> Iterator[tuple[paramiko.Transport, socket.socket]]:
    password = read_password(profile.password)
    host_name = (
        profile.host if profile.port == 22 else f"[{profile.host}]:{profile.port}"
    )
    key_error = ToolError(
        "HOST_KEY_ERROR", "Could not verify the configured SSH host key."
    )
    pins = paramiko.HostKeys()
    try:
        pins.load(str(profile.known_hosts))
        expected = pins.lookup(host_name)
        if not expected:
            raise key_error
    except (
        OSError,
        ValueError,
        EOFError,
        IndexError,
        AssertionError,
        paramiko.SSHException,
        paramiko.hostkeys.InvalidHostKey,
    ):
        raise key_error from None

    deadline = monotonic() + CONNECT_TIMEOUT
    try:
        sock = _connect_socket(profile, deadline)
    except (OSError, UnicodeError):
        raise ssh_unavailable() from None
    with sock:
        try:
            transport = paramiko.Transport(sock)
        except (OSError, paramiko.SSHException):
            raise ssh_unavailable() from None
        try:
            transport.set_log_channel(_LOG_CHANNEL)
            try:
                with watchdog(sock, deadline):
                    options = transport.get_security_options()
                    preferred = tuple(
                        key
                        for key in options.key_types
                        if key in expected
                        or (
                            key in ("rsa-sha2-256", "rsa-sha2-512")
                            and "ssh-rsa" in expected
                        )
                    )
                    if not preferred:
                        raise key_error
                    options.key_types = preferred
                    negotiated = Event()
                    transport.start_client(event=negotiated)
                    if not negotiated.wait(remaining(deadline)):
                        raise TimeoutError
                    if not transport.is_active():
                        raise transport.get_exception() or ssh_unavailable()
                    key = transport.get_remote_server_key()
                    if key is None or expected.get(key.get_name()) != key:
                        raise key_error
                    authenticated = Event()
                    transport.auth_password(
                        profile.username, password, event=authenticated, fallback=False
                    )
                    if (
                        not authenticated.wait(remaining(deadline))
                        or not transport.is_active()
                    ):
                        raise ssh_unavailable()
                    remaining(deadline)
                    if not transport.is_authenticated():
                        raise ToolError(
                            "AUTH_FAILED", "SSH password authentication was rejected."
                        )
            except paramiko.IncompatiblePeer as error:
                # Несовместимый алгоритм ключа не даёт проверить закреплённый ключ.
                if "host key" in str(error).lower():
                    raise key_error from None
                raise ssh_unavailable() from None
            except (OSError, EOFError, paramiko.SSHException):
                raise ssh_unavailable() from None
            yield transport, sock
        finally:
            transport.close()


def run(profile: Profile, command: str) -> dict[str, object]:
    stdout, stderr = bytearray(), bytearray()
    truncated = False

    def output() -> dict[str, object]:
        return {
            "stdout": stdout.decode("utf-8", errors="replace"),
            "stderr": stderr.decode("utf-8", errors="replace"),
            "truncated": truncated,
        }

    with connect(profile) as (transport, sock):
        deadline = monotonic() + COMMAND_TIMEOUT
        try:
            with (
                watchdog(sock, deadline),
                transport.open_session(timeout=remaining(deadline)) as channel,
            ):
                channel.exec_command(command)
                channel.shutdown_write()
                while True:
                    remaining(deadline)
                    progressed = False
                    for buffer, ready, receive in (
                        (stdout, channel.recv_ready, channel.recv),
                        (stderr, channel.recv_stderr_ready, channel.recv_stderr),
                    ):
                        if ready():
                            block = receive(32768)
                            available = OUTPUT_LIMIT - len(buffer)
                            buffer.extend(block[:available])
                            truncated |= len(block) > available
                            progressed = True
                    finished = channel.closed or (
                        channel.eof_received and channel.exit_status_ready()
                    )
                    if finished and not (
                        channel.recv_ready() or channel.recv_stderr_ready()
                    ):
                        if channel.exit_status_ready():
                            status = cast(int, channel.recv_exit_status())
                            if status != -1:
                                return {"exit_code": status, **output()}
                        if not transport.is_active():
                            raise ssh_unavailable()
                        raise ToolError(
                            "COMMAND_STATUS_UNAVAILABLE",
                            "The channel closed without an exit code.",
                            **output(),
                        )
                    if not transport.is_active():
                        raise ssh_unavailable()
                    if not progressed:
                        sleep(min(0.01, remaining(deadline)))
        except (OSError, EOFError, paramiko.SSHException):
            if monotonic() < deadline:
                raise ssh_unavailable() from None
        except ToolError as exc:
            if exc.payload["code"] != "SSH_UNAVAILABLE" or monotonic() < deadline:
                raise
        raise ToolError(
            "COMMAND_TIMEOUT",
            "The command timed out. Remote process completion is unknown.",
            **output(),
        )
