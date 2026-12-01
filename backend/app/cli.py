"""Explicit management commands. Not reachable over HTTP.

Usage:
    python -m app.cli seed       exit 0 ok, 2 configuration error, 3 registry drift (nothing modified)
    python -m app.cli provision-admin [--update-password]   (admin-provision service only)
    python -m app.cli provision-databases [--include-test-databases]   (tools service only)
"""

import argparse
import asyncio
import sys

from sqlalchemy import func, select

from app.core.config import ConfigurationError, load_settings
from app.core.provisioning import load_admin_settings, provision
from app.identity.provisioning import load_provision_settings, provision_admin
from app.core.database import create_engine, create_session_factory
from app.organizations.models import Organization
from app.organizations.seed import DEMO_ORG_SLUG, seed_demo_organization
from app.delegation.demo_seed import seed_endpoint_controls
from app.policies.demo_seed import seed_demo_policies
from app.services.demo_seed import seed_merchanthub


async def _seed() -> tuple[str, int]:
    settings = load_settings()
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session:
            created = await seed_demo_organization(session)
            organization_id = await session.scalar(select(Organization.id).where(Organization.slug == DEMO_ORG_SLUG))
            report = await seed_merchanthub(session, organization_id, settings.merchanthub_base_url)
            demo = await seed_demo_policies(
                session, organization_id, default_ttl_seconds=settings.agent_credential_default_ttl_seconds,
                max_ttl_seconds=settings.agent_credential_max_ttl_seconds)
            controls = await seed_endpoint_controls(session, organization_id)
            await session.commit()
    finally:
        await engine.dispose()
    lines = [f"created organization {DEMO_ORG_SLUG}" if created else f"organization {DEMO_ORG_SLUG} already present"]
    lines.append(f"registry: {len(report.created)} created, {len(report.unchanged)} unchanged, {len(report.drift)} drifted")
    lines += [f"  created: {item}" for item in report.created]
    lines += [f"  DRIFT (left unchanged): {item}" for item in report.drift]
    lines.append(f"demo agents and policies: {len(demo.created)} created, {len(demo.unchanged)} unchanged, {len(demo.drift)} drifted")
    lines += [f"  created: {item}" for item in demo.created]
    lines += [f"  DRIFT (left unchanged): {item}" for item in demo.drift]
    created, unchanged, drifted = controls
    lines.append(f"execution controls: {len(created)} created, {len(unchanged)} unchanged, {len(drifted)} drifted")
    lines += [f"  DRIFT (left unchanged): {item}" for item in drifted]
    return "\n".join(lines), (3 if report.drift or demo.drift or drifted else 0)


async def _provision_admin(update_password: bool) -> int:
    settings, provision_settings = load_settings(), load_provision_settings()
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session:
            result = await provision_admin(
                session, provision_settings.admin_username,
                provision_settings.admin_password.get_secret_value(), update_password=update_password,
            )
            await session.commit()
    finally:
        await engine.dispose()
    print(f"administrator: {result.outcome}")
    return result.exit_code


# ---------------------------------------------------------------- hosted judge demonstration (Specification 10)
async def _demo_init() -> int:
    """Create the internal demo-operator administrator: disabled, with an unusable password. It can never sign in."""
    from app.demo.sessions import OPERATOR_USERNAME
    from app.identity.models import Administrator
    settings = load_settings()
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            org = await session.scalar(select(Organization.id).where(Organization.slug == DEMO_ORG_SLUG))
            if org is None:
                print("run seed first", file=sys.stderr)
                return 1
            existing = await session.scalar(select(Administrator).where(Administrator.username == OPERATOR_USERNAME))
            if existing is None:
                session.add(Administrator(organization_id=org, username=OPERATOR_USERNAME, password_hash="!no-login", enabled=False))
                print("demo-operator: created (disabled, no usable password)")
            else:
                if existing.enabled or existing.password_hash != "!no-login" or existing.organization_id != org:
                    existing.enabled, existing.password_hash, existing.organization_id = False, "!no-login", org
                    print("demo-operator: corrected to disabled, no usable password")
                else:
                    print("demo-operator: present (disabled, no usable password)")
    finally:
        await engine.dispose()
    return 0


async def _demo_set_code() -> int:
    import getpass
    from sqlalchemy import update
    from app.demo.accesscode import hash_code
    from app.demo.models import DemoControl
    code = getpass.getpass("New access code: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")
    try:
        hashed = hash_code(code)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    settings = load_settings()
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            await session.execute(update(DemoControl).where(DemoControl.id == 1).values(access_code_hash=hashed, updated_at=func.now()))
    finally:
        await engine.dispose()
    print("access code updated (stored as a scrypt hash; the code itself is not stored or printed)")
    return 0


async def _demo_status() -> int:
    from app.demo.models import DemoSession
    settings = load_settings()
    engine = create_engine(settings)
    try:
        async with create_session_factory(engine)() as session:
            rows = (await session.execute(select(DemoSession.id, DemoSession.status, DemoSession.created_at, DemoSession.expires_at,
                                                 DemoSession.last_seen_at, DemoSession.end_reason, DemoSession.warden_cleanup_done,
                                                 DemoSession.hub_cleanup_done).order_by(DemoSession.created_at.desc()).limit(10))).all()
    finally:
        await engine.dispose()
    for r in rows:
        print(f"{str(r.id)[:8]} {r.status:12} created {r.created_at:%Y-%m-%d %H:%M:%S} expires {r.expires_at:%H:%M:%S} "
              f"seen {r.last_seen_at:%H:%M:%S} reason {r.end_reason or '-'} cleanup warden={r.warden_cleanup_done} hub={r.hub_cleanup_done}")
    if not rows:
        print("no demonstration sessions")
    return 0


async def _demo_force_end() -> int:
    """Ends the live session from a separate process. The running backend refuses it on its next request."""
    from app.main import create_app
    settings = load_settings().model_copy(update={"demo_enabled": True})
    app = create_app(settings)
    try:
        ended = await app.state.demo.force_end(None)
    finally:
        await app.state.upstream.aclose()
        await app.state.engine.dispose()
    print(f"ended session {str(ended)[:8]}" if ended else "no live session; pending cleanups swept")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("seed", help="seed the demo organization")
    prov = commands.add_parser("provision-databases", help="create roles and databases (admin credentials)")
    prov.add_argument("--include-test-databases", action="store_true")
    admin = commands.add_parser("provision-admin", help="create or verify the administrator account")
    admin.add_argument("--update-password", action="store_true")
    commands.add_parser("demo-init", help="create the internal, disabled demo-operator identity")
    commands.add_parser("demo-set-code", help="set or rotate the demonstration access code (read without echo)")
    commands.add_parser("demo-status", help="show recent demonstration sessions (no secrets)")
    commands.add_parser("demo-force-end", help="end the live demonstration session and run cleanup")
    args = parser.parse_args(argv)
    try:
        if args.command == "provision-admin":
            return asyncio.run(_provision_admin(args.update_password))
        demo = {"demo-init": _demo_init, "demo-set-code": _demo_set_code, "demo-status": _demo_status, "demo-force-end": _demo_force_end}
        if args.command in demo:
            return asyncio.run(demo[args.command]())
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
