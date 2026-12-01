from pathlib import Path

import pytest

from ssh_mcp_server.config import FilePassword, ServicePassword
from ssh_mcp_server.errors import ToolError
from ssh_mcp_server.secrets import read_password


@pytest.mark.parametrize("data", [b"", b"two\nlines", b"double\n\n", b"\xff"])
def test_invalid_password_file(tmp_path: Path, data: bytes) -> None:
    secret = tmp_path / "secret"
    secret.touch(mode=0o600)
    secret.write_bytes(data)
    with pytest.raises(ToolError) as error:
        read_password(FilePassword(secret))
    assert error.value.payload["code"] == "SECRET_UNAVAILABLE"


def test_password_file_permissions_and_symlink(tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.touch(mode=0o600)
    secret.write_bytes(b"  password  \r\n")
    assert read_password(FilePassword(secret)) == "  password  "
    link = tmp_path / "link"
    link.symlink_to(secret)
    with pytest.raises(ToolError) as error:
        read_password(FilePassword(link))
    assert error.value.payload["code"] == "SECRET_UNAVAILABLE"
    secret.chmod(0o640)
    with pytest.raises(ToolError) as error:
        read_password(FilePassword(secret))
    assert error.value.payload["code"] == "SECRET_UNAVAILABLE"


@pytest.mark.parametrize("broken", [False, True])
def test_secret_service_errors_are_sanitized(
    monkeypatch: pytest.MonkeyPatch, broken: bool
) -> None:
    class Backend:
        def get_password(self, service: str, account: str) -> None:
            assert (service, account) == ("service", "account")
            if broken:
                raise RuntimeError("internal detail")

    monkeypatch.setattr("ssh_mcp_server.secrets.Keyring", Backend)
    with pytest.raises(ToolError) as error:
        read_password(ServicePassword("service", "account"))
    assert error.value.payload["code"] == "SECRET_UNAVAILABLE"
    assert "internal detail" not in str(error.value)
