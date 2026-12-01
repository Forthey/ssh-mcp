import asyncio
import json
import logging
import shlex
from pathlib import Path
from typing import cast

from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import MCPError

from . import ssh
from .config import Operation, absolute_path, integer, load_config, string, table
from .download import download
from .errors import ToolError, denied

logger = logging.getLogger(__name__)


def _tool(
    name: str,
    description: str,
    required: tuple[str, ...],
    optional: tuple[str, ...] = (),
) -> types.Tool:
    return types.Tool(
        name=name,
        description=description,
        input_schema={
            "type": "object",
            "properties": {
                **{
                    key: {"type": "object" if key == "args" else "string"}
                    for key in required
                },
                **{key: {"type": ["string", "null"]} for key in optional},
            },
            "required": list(required),
            "additionalProperties": False,
        },
    )


TOOLS = {
    tool.name: tool
    for tool in (
        _tool(
            "describe_access",
            "List server aliases or permissions on one server.",
            (),
            ("server",),
        ),
        _tool(
            "run_command",
            "Execute an exact command allowed for the server.",
            ("server", "command"),
        ),
        _tool(
            "run_operation",
            "Execute an allowed named operation with arguments.",
            ("server", "operation", "args"),
        ),
        _tool(
            "download",
            "Download an allowed remote file to a new local file.",
            ("server", "remote_path"),
            ("local_path",),
        ),
    )
}


def _operation_command(operation: Operation, data: object) -> str:
    args = table(data)
    if args.keys() != {item["name"] for item in operation.parameters}:
        raise ValueError
    positional: list[str] = []
    for parameter in operation.parameters:
        value = args[cast(str, parameter["name"])]
        if parameter["type"] == "enum":
            if string(value) not in cast(list[str], parameter["values"]):
                raise ValueError
        elif (
            not cast(int, parameter["min"])
            <= integer(value)
            <= cast(int, parameter["max"])
        ):
            raise ValueError
        positional.append(str(value))
    return shlex.join(["sh", "-c", operation.script, "ssh-mcp-operation", *positional])


def _dispatch(path: Path, name: str, arguments: dict[str, object]) -> dict[str, object]:
    profiles = load_config(path)
    schema = TOOLS[name].input_schema
    if (
        arguments.keys() - schema["properties"].keys()
        or set(schema["required"]) - arguments.keys()
    ):
        raise ValueError
    if name == "describe_access" and arguments.get("server") is None:
        return {"servers": sorted(profiles)}
    alias = string(arguments["server"])
    profile = profiles.get(alias)
    if profile is None:
        raise ToolError(
            "UNKNOWN_SERVER",
            "Unknown server alias. Use describe_access to list aliases.",
        )
    if name == "describe_access":
        return {
            "server": alias,
            "commands": list(profile.commands),
            "operations": {
                key: {
                    "description": value.description,
                    "parameters": list(value.parameters),
                }
                for key, value in profile.operations.items()
            },
            "download_files": list(profile.download_files),
            "download_dirs": list(profile.download_dirs),
        }
    if name == "run_command":
        command = string(arguments["command"])
        if command not in profile.commands:
            raise denied("Executing the exact command")
        return ssh.run(profile, command)
    if name == "run_operation":
        operation = profile.operations.get(string(arguments["operation"]))
        if operation is None:
            raise denied("Executing the named operation")
        return ssh.run(profile, _operation_command(operation, arguments["args"]))

    remote = absolute_path(arguments["remote_path"])
    local = (
        absolute_path(arguments["local_path"])
        if arguments.get("local_path") is not None
        else None
    )
    for path_value in (remote, local):
        if path_value is not None and path_value.rsplit("/", 1)[-1] in ("", ".", ".."):
            raise ValueError
    return download(profile, remote, local)


async def serve(path: Path) -> None:
    async def list_tools(
        _context: ServerRequestContext[None],
        _params: types.PaginatedRequestParams | None,
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=list(TOOLS.values()))

    async def call_tool(
        _context: ServerRequestContext[None], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        if params.name not in TOOLS:
            raise MCPError(code=types.INVALID_PARAMS, message="Unknown tool.")
        error = True
        try:
            payload = await asyncio.to_thread(
                _dispatch, path, params.name, params.arguments or {}
            )
        except ToolError as exc:
            payload = exc.payload
        except (TypeError, ValueError):
            payload = {"code": "INVALID_ARGUMENT", "message": "Invalid tool arguments."}
        except Exception:  # noqa: BLE001
            logger.error("Unexpected failure while handling an SSH MCP tool call.")
            payload = {
                "code": "INTERNAL_ERROR",
                "message": "Unexpected SSH MCP failure.",
            }
        else:
            error = False
        return types.CallToolResult(
            content=[
                types.TextContent(
                    type="text", text=json.dumps(payload, ensure_ascii=True)
                )
            ],
            structured_content=payload,
            is_error=error,
        )

    server = Server[None](
        "ssh-mcp-server", on_list_tools=list_tools, on_call_tool=call_tool
    )
    async with stdio_server() as (reader, writer), writer:
        await server.run(reader, writer, server.create_initialization_options())
