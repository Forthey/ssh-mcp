import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from .errors import ToolError


@dataclass(frozen=True)
class FilePassword:
    path: Path


@dataclass(frozen=True)
class ServicePassword:
    service: str
    account: str


@dataclass(frozen=True)
class Operation:
    description: str
    script: str
    parameters: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class Profile:
    host: str
    port: int
    username: str
    known_hosts: Path
    password: FilePassword | ServicePassword
    commands: tuple[str, ...]
    operations: dict[str, Operation]
    download_files: tuple[str, ...]
    download_dirs: tuple[str, ...]


def string(value: object) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError
    return value


def absolute_path(value: object) -> str:
    path = string(value)
    if not path.startswith("/"):
        raise ValueError
    return path


def integer(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError
    return value


def array(value: object) -> list[object]:
    if not isinstance(value, list):
        raise TypeError
    return cast(list[object], value)


def table(value: object, fields: str | None = None) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError
    result = cast(dict[str, object], value)
    if fields is not None and result.keys() - fields.split():
        raise ValueError
    return result


def _password(value: object) -> FilePassword | ServicePassword:
    config = table(value)
    match config.get("source"):
        case "file" if config.keys() == {"source", "path"}:
            return FilePassword(Path(absolute_path(config["path"])))
        case "secret_service" if config.keys() == {"source", "service", "account"}:
            return ServicePassword(string(config["service"]), string(config["account"]))
    raise ValueError


def _parameter(value: object) -> dict[str, object]:
    config = table(value)
    name = string(config["name"])
    match config.get("type"):
        case "enum" if config.keys() == {"name", "type", "values"}:
            values = [string(item) for item in array(config["values"])]
            if values:
                return {"name": name, "type": "enum", "values": values}
        case "integer" if config.keys() == {"name", "type", "min", "max"}:
            minimum, maximum = integer(config["min"]), integer(config["max"])
            if minimum <= maximum:
                return {"name": name, "type": "integer", "min": minimum, "max": maximum}
    raise ValueError


def _operation(value: object) -> Operation:
    config = table(value, "description script parameters")
    parameters = tuple(_parameter(item) for item in array(config.get("parameters", [])))
    if len({item["name"] for item in parameters}) != len(parameters):
        raise ValueError
    return Operation(
        string(config["description"]), string(config["script"]), parameters
    )


def _profile(value: object) -> Profile:
    config = table(
        value,
        "host port username known_hosts password commands operations download_files download_dirs",
    )
    port = integer(config.get("port", 22))
    if not 1 <= port <= 65535:
        raise ValueError
    return Profile(
        host=string(config["host"]),
        port=port,
        username=string(config["username"]),
        known_hosts=Path(absolute_path(config["known_hosts"])),
        password=_password(config["password"]),
        commands=tuple(string(item) for item in array(config.get("commands", []))),
        operations={
            string(name): _operation(operation)
            for name, operation in table(config.get("operations", {})).items()
        },
        download_files=tuple(
            absolute_path(p) for p in array(config.get("download_files", []))
        ),
        download_dirs=tuple(
            absolute_path(p) for p in array(config.get("download_dirs", []))
        ),
    )


def load_config(path: Path) -> dict[str, Profile]:
    try:
        with path.open("rb") as file:
            config = table(tomllib.load(file), "servers")
        return {
            string(alias): _profile(server)
            for alias, server in table(config["servers"]).items()
        }
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        raise ToolError(
            "INVALID_CONFIG", "Cannot read or validate the TOML profile."
        ) from None
