import os
import stat
from pathlib import Path

from keyring.backends.SecretService import Keyring

from .config import FilePassword, ServicePassword
from .errors import ToolError


def _read_file(path: Path) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ValueError
        password = file.read().decode("utf-8")
    password = (
        password.removesuffix("\r\n")
        if password.endswith("\r\n")
        else password.removesuffix("\n")
    )
    if "\n" in password or "\r" in password:
        raise ValueError
    return password


def read_password(source: FilePassword | ServicePassword) -> str:
    try:
        password = (
            _read_file(source.path)
            if isinstance(source, FilePassword)
            else Keyring().get_password(source.service, source.account)  # type: ignore[no-untyped-call]
        )
        if isinstance(password, str) and password:
            return password
    except Exception:  # noqa: BLE001
        raise _unavailable() from None
    raise _unavailable()


def _unavailable() -> ToolError:
    return ToolError("SECRET_UNAVAILABLE", "Cannot read the configured SSH password.")
