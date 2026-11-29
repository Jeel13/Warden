"""Explicit commands. Not reachable over HTTP.

Usage: python -m merchant_hub.cli init-schema | seed
"""

import argparse
import asyncio
import sys

from merchant_hub.config import ConfigurationError, load_settings
from merchant_hub.database import create_engine, init_schema, session_factory
from merchant_hub.seed import seed


async def _run(command: str) -> str:
    engine = create_engine(load_settings())
    try:
        if command == "init-schema":
            await init_schema(engine)
            return "schema ready"
        async with session_factory(engine)() as session:
            await seed(session, load_settings())
        return "seed applied (existing rows left unchanged)"
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="merchant_hub.cli")
    parser.add_argument("command", choices=["init-schema", "seed"])
    args = parser.parse_args(argv)
    try:
        print(asyncio.run(_run(args.command)))
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"{args.command} failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
