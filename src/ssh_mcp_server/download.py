import logging
import os
import stat
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile, mkdtemp
from time import monotonic
from typing import cast

import paramiko  # type: ignore[import-untyped]

from .config import Profile
from .errors import ToolError, denied
from .ssh import connect, remaining, watchdog

TRANSFER_LIMIT = 64 * 1024 * 1024
TRANSFER_TIMEOUT = 120.0
logger = logging.getLogger(__name__)


def _remote_unavailable() -> ToolError:
    return ToolError(
        "REMOTE_FILE_UNAVAILABLE", "Cannot read the remote file over SFTP."
    )


def _local_write_failed() -> ToolError:
    return ToolError("LOCAL_WRITE_FAILED", "Cannot write to the local destination.")


def _destination_exists() -> ToolError:
    return ToolError("DESTINATION_EXISTS", "The local destination already exists.")


def _allowed(
    client: paramiko.SFTPClient, target: PurePosixPath, profile: Profile
) -> bool:
    for rules, is_dir in (
        (profile.download_files, False),
        (profile.download_dirs, True),
    ):
        for path in rules:
            try:
                allowed = PurePosixPath(client.normalize(path))
                matches = (
                    target.is_relative_to(allowed) if is_dir else target == allowed
                )
                if matches:
                    mode = client.stat(str(allowed)).st_mode
                    if mode is not None and (
                        stat.S_ISDIR(mode) if is_dir else stat.S_ISREG(mode)
                    ):
                        return True
            except OSError as exc:
                if isinstance(exc, TimeoutError):
                    raise
    return False


def _copy(profile: Profile, remote_path: str, write: Callable[[bytes], int]) -> int:
    with connect(profile) as (transport, sock):
        deadline = monotonic() + TRANSFER_TIMEOUT
        try:
            with watchdog(sock, deadline), transport.open_sftp_client() as client:
                target = PurePosixPath(client.normalize(remote_path))
                if not target.is_absolute():
                    raise _remote_unavailable()
                if not _allowed(client, target, profile):
                    raise denied("Downloading the remote path")
                info = client.stat(str(target))
                if info.st_mode is None or not stat.S_ISREG(info.st_mode):
                    raise _remote_unavailable()
                total = 0
                with client.open(str(target), "rb") as source:
                    opened = source.stat()
                    if opened.st_mode is None or not stat.S_ISREG(opened.st_mode):
                        raise _remote_unavailable()
                    while True:
                        remaining(deadline)
                        block = cast(
                            bytes, source.read(min(65536, TRANSFER_LIMIT - total + 1))
                        )
                        if not block:
                            break
                        total += len(block)
                        if total > TRANSFER_LIMIT:
                            raise ToolError(
                                "TRANSFER_LIMIT", "The download exceeds the size limit."
                            )
                        try:
                            write(block)
                        except OSError:
                            raise _local_write_failed() from None
            remaining(deadline)
        except (
            OSError,
            EOFError,
            paramiko.SSHException,
            paramiko.SFTPError,
            ToolError,
        ) as exc:
            if isinstance(exc, TimeoutError) or monotonic() >= deadline:
                raise ToolError(
                    "TRANSFER_TIMEOUT", "The SFTP transfer timed out."
                ) from None
            if isinstance(exc, ToolError):
                raise
            raise _remote_unavailable() from None
        return total


def download(
    profile: Profile, remote_path: str, local_path: str | None
) -> dict[str, object]:
    if not (profile.download_files or profile.download_dirs):
        raise denied("Downloading files")
    directory: Path | None = None
    temporary: str | None = None
    published = False
    try:
        if local_path is None:
            directory = Path(mkdtemp(prefix="ssh-mcp-", dir="/tmp"))
            destination = str(directory / PurePosixPath(remote_path).name)
        else:
            destination = local_path
        parent = Path(destination).parent.resolve(strict=True)
        target = parent / Path(destination).name
        if os.path.lexists(target):
            raise _destination_exists()
        with NamedTemporaryFile(dir=parent, delete=False) as file:
            temporary = file.name
            total = _copy(profile, remote_path, file.write)
        try:
            os.link(temporary, target)
        except FileExistsError:
            raise _destination_exists() from None
        published = True
        return {"local_path": str(target), "bytes_written": total}
    except (OSError, RuntimeError):
        raise _local_write_failed() from None
    finally:
        try:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)
            if directory is not None and not published:
                directory.rmdir()
        except OSError:
            logger.warning("Cannot remove temporary download files.")
