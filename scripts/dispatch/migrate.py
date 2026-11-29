#!/usr/bin/env python3
"""Apply the dispatch-plane schema to Postgres.

Usage:
    DISPATCH_DSN=postgresql://user:pass@127.0.0.1:5432/intent_plane \
        python -m scripts.dispatch.migrate [--create-database]

The database itself is created out-of-band (``createdb``) on the shared Postgres instance already
described in ``docs/INSTALL_GUIDE`` §6; this script owns the *schema* inside it. It is idempotent:
running it twice leaves the same tables, indexes and view in place.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import psycopg

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "src" / "dispatch" / "schema.sql"


def _admin_dsn(dsn: str) -> str:
    """Point at the maintenance database so the target can be created first."""
    head, _, _ = dsn.partition("?")
    scheme, _, remainder = head.partition("://")
    return f"{scheme}://{remainder.rsplit('/', 1)[0]}/postgres"


def create_database(dsn: str) -> None:
    target = dsn.rsplit("/", 1)[-1].split("?", 1)[0]
    with psycopg.connect(_admin_dsn(dsn), autocommit=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (target,)
        ).fetchone()
        if exists:
            print(f"database '{target}' already exists")
            return
        conn.execute(f'CREATE DATABASE "{target}"')
        print(f"created database '{target}'")


def apply_schema(dsn: str) -> None:
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(schema)
    print(f"applied schema from {SCHEMA_PATH.relative_to(REPO_ROOT)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dsn",
        default=None,
        help="Postgres DSN; falls back to the DISPATCH_DSN environment variable",
    )
    parser.add_argument(
        "--create-database",
        action="store_true",
        help="also create the target database on the connected instance",
    )
    args = parser.parse_args(argv)

    dsn = args.dsn or __import__("os").environ.get("DISPATCH_DSN", "")
    if not dsn:
        print("error: set --dsn or DISPATCH_DSN", file=sys.stderr)
        return 2

    if args.create_database:
        create_database(dsn)
    apply_schema(dsn)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())