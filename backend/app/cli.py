"""Explicit management commands. Not reachable over HTTP.

Usage:
    python -m app.cli seed       exit 0 ok, 2 configuration error, 3 registry drift (nothing modified)
    python -m app.cli provision-databases [--include-test-databases]   (tools service only)
"""

import argparse
import asyncio
import sys

from sqlalchemy import select

from app.core.config import ConfigurationError, load_settings
from app.core.provisioning import load_admin_settings, provision
from app.core.database import create_engine, create_session_factory
from app.organizations.models import Organization
from app.organizations.seed import DEMO_ORG_SLUG, seed_demo_organization
from app.services.demo_seed import seed_merchanthub


async def _seed() -> tuple[str, int]:
    settings = load_settings()
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session:
            created = await seed_demo_organization(session)
            organization_id = await session.scalar(select(Organization.id).where(Organization.slug == DEMO_ORG_SLUG))
            report = await seed_merchanthub(session, organization_id, settings.merchanthub_base_url)
            await session.commit()
    finally:
        await engine.dispose()
    lines = [f"created organization {DEMO_ORG_SLUG}" if created else f"organization {DEMO_ORG_SLUG} already present"]
    lines.append(f"registry: {len(report.created)} created, {len(report.unchanged)} unchanged, {len(report.drift)} drifted")
    lines += [f"  created: {item}" for item in report.created]
    lines += [f"  DRIFT (left unchanged): {item}" for item in report.drift]
    return "\n".join(lines), (3 if report.drift else 0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("seed", help="seed the demo organization")
    prov = commands.add_parser("provision-databases", help="create roles and databases (admin credentials)")
    prov.add_argument("--include-test-databases", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "provision-databases":
            provision(load_admin_settings(), args.include_test_databases)
            return 0
        message, code = asyncio.run(_seed())
        print(message)
        return code
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"{args.command} failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
