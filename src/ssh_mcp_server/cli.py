import argparse
import asyncio
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Local MCP server for SSH diagnostics")
    parser.add_argument(
        "--config", required=True, type=Path, help="Absolute path to the TOML config"
    )
    config_path: Path = parser.parse_args().config

    if not config_path.is_absolute():
        parser.error("--config must be an absolute path")

    from .server import serve

    asyncio.run(serve(config_path))
