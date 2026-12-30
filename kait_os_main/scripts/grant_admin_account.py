"""Promote an existing user account to admin after credential verification.

Usage:
    python kait_os_main/scripts/grant_admin_account.py
    python kait_os_main/scripts/grant_admin_account.py --identifier user@example.com
    python kait_os_main/scripts/grant_admin_account.py --identifier alice --by username
    python kait_os_main/scripts/grant_admin_account.py --identifier user@example.com --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import pathlib
import sys
from dataclasses import dataclass

if __package__ in (None, ""):
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    repo_root_str = str(repo_root)
    if repo_root_str not in sys.path:
        sys.path.insert(0, repo_root_str)

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.config.bootstrap import load_env
from kait_os_main.core.security.hashing import verify_password
from kait_os_main.db_models.database import AsyncSessionLocal, ensure_database_schema
from kait_os_main.db_models.user import User

IDENTIFIER_MODE_AUTO = "auto"
IDENTIFIER_MODE_EMAIL = "email"
IDENTIFIER_MODE_USERNAME = "username"
IDENTIFIER_MODES = (IDENTIFIER_MODE_AUTO, IDENTIFIER_MODE_EMAIL, IDENTIFIER_MODE_USERNAME)


@dataclass(frozen=True)
class LookupResult:
    user: User | None
    error: str | None = None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Grant admin permission to a user account. "
            "Credentials are verified with the same password hash logic as login."
        )
    )
    parser.add_argument("--identifier", type=str, default="", help="Account identifier (email or username)")
    parser.add_argument(
        "--by",
        type=str,
        choices=IDENTIFIER_MODES,
        default=IDENTIFIER_MODE_AUTO,
        help="Identifier mode (auto=email or username lookup)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Validate credentials but do not update DB")
    return parser.parse_args(argv)


def _read_identifier(preset: str) -> str:
    candidate = (preset or "").strip()
    if candidate:
        return candidate
    return input("아이디(email 또는 username): ").strip()


def _read_password() -> str:
    return getpass.getpass("비밀번호: ")


async def _lookup_user_by_identifier(db: AsyncSession, identifier: str, mode: str) -> LookupResult:
    normalized = identifier.strip()
    if not normalized:
        return LookupResult(user=None, error="identifier is empty")

    if mode == IDENTIFIER_MODE_EMAIL:
        result = await db.execute(select(User).where(User.email == normalized))
        user = result.scalar_one_or_none()
        if user is None:
            return LookupResult(user=None, error=f"user not found for email '{normalized}'")
        return LookupResult(user=user)

    if mode == IDENTIFIER_MODE_USERNAME:
        result = await db.execute(select(User).where(User.username == normalized))
        user = result.scalar_one_or_none()
        if user is None:
            return LookupResult(user=None, error=f"user not found for username '{normalized}'")
        return LookupResult(user=user)

    result = await db.execute(select(User).where(or_(User.email == normalized, User.username == normalized)))
    users = result.scalars().all()
    if not users:
        return LookupResult(user=None, error=f"user not found for identifier '{normalized}'")
    if len(users) > 1:
        return LookupResult(
            user=None,
            error=(
                "identifier is ambiguous. "
                "Use --by email or --by username with an explicit identifier."
            ),
        )
    return LookupResult(user=users[0])


def _verify_login_password_or_error(password: str, hashed_password: str) -> tuple[bool, str | None]:
    try:
        return verify_password(password, hashed_password), None
    except Exception as exc:  # pragma: no cover - passlib backend/runtime issues
        return False, f"password verification failed: {exc}"


def _display_user(user: User) -> str:
    username = user.username if user.username else "-"
    return f"user_id={user.user_id}, email={user.email}, username={username}, active={bool(user.is_active)}"


async def _grant_admin(args: argparse.Namespace) -> int:
    load_env()
    await ensure_database_schema()

    identifier = _read_identifier(args.identifier)
    if not identifier:
        print("[ERROR] identifier is required")
        return 2

    password = _read_password()
    if not password:
        print("[ERROR] password is required")
        return 2

    async with AsyncSessionLocal() as db:
        lookup = await _lookup_user_by_identifier(db, identifier=identifier, mode=args.by)
        if lookup.error:
            await db.rollback()
            print(f"[ERROR] {lookup.error}")
            return 2

        user = lookup.user
        if user is None:
            await db.rollback()
            print("[ERROR] user lookup failed")
            return 2

        verified, verify_error = _verify_login_password_or_error(password, user.hashed_password)
        if verify_error:
            await db.rollback()
            print(f"[ERROR] {verify_error}")
            return 3
        if not verified:
            await db.rollback()
            print("[ERROR] invalid credentials")
            return 3

        if bool(user.is_admin):
            await db.rollback()
            print("[OK] account is already admin")
            print(f"  {_display_user(user)}")
            return 0

        if args.dry_run:
            await db.rollback()
            print("[DRY-RUN] credentials verified. account can be promoted to admin.")
            print(f"  {_display_user(user)}")
            return 0

        user.is_admin = True
        await db.commit()
        await db.refresh(user)

        print("[OK] admin permission granted")
        print(f"  {_display_user(user)}")
        return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    return asyncio.run(_grant_admin(args))


if __name__ == "__main__":
    raise SystemExit(main())
