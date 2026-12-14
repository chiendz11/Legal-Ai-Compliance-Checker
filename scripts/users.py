"""Manage local web accounts (AUTH_MODE=on). Run from repository root.

    python -m scripts.users add luatsu.a --kind lawyer --name "Luật sư A" --email a@example.com
    python -m scripts.users add khach.b --kind client --name "Khách B" --email b@example.com
    python -m scripts.users add luatsu.c --kind lawyer --name C --email c@example.com --google-only
    python -m scripts.users email reviewer1 luatsu.a@example.com  # link a Google sign-in
    python -m scripts.users kind a@example.com lawyer   # make a registered account a lawyer
    python -m scripts.users list
    python -m scripts.users passwd reviewer1
    python -m scripts.users disable reviewer1   # or: enable

--kind lawyer may upload, review and publish; --kind client may upload and read their own
contracts. --roles sets an exact list instead. --tenant defaults to the office that new Google
accounts join. Google clients need no command: their account is made at the first sign-in.

Passwords are read from a hidden prompt (or APP_USER_PASSWORD for scripted setups),
never from command-line arguments, and stored as scrypt hashes.
"""

import argparse
import getpass
import os
from pathlib import Path

from dotenv import load_dotenv
from legal_checker.core.config import Settings
from legal_checker.modules.accounts.repository import (
    CLIENT_ROLES,
    ROLES,
    UserRepository,
)
from psycopg.errors import UniqueViolation

KINDS = {"lawyer": ROLES, "client": CLIENT_ROLES}


def read_password() -> str:
    password = os.environ.get("APP_USER_PASSWORD")
    if password:
        return password
    print("The password stays hidden while you type.")
    first = getpass.getpass("Password (min 8 chars): ")
    if first != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords differ")
    return first


def main() -> None:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add")
    add.add_argument("user_id")
    add.add_argument(
        "--tenant", help="law office; default: the one Google accounts join"
    )
    add.add_argument("--name", required=True)
    access = add.add_mutually_exclusive_group(required=True)
    access.add_argument("--kind", choices=sorted(KINDS))
    access.add_argument("--roles", help=f"comma-separated: {', '.join(ROLES)}")
    add.add_argument(
        "--email", help="Google sign-in with this e-mail opens this account"
    )
    add.add_argument(
        "--google-only", action="store_true", help="no password; needs --email"
    )
    email = commands.add_parser("email")
    email.add_argument("user_id")
    email.add_argument("email")
    kind = commands.add_parser("kind")
    kind.add_argument("login", help="user ID or e-mail")
    kind.add_argument("kind", choices=sorted(KINDS))
    commands.add_parser("list")
    for name in ("passwd", "disable", "enable"):
        commands.add_parser(name).add_argument("user_id")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("Set DATABASE_URL in .env or pass --database-url")
    users = UserRepository(args.database_url)

    if args.command == "add":
        if args.google_only and not args.email:
            parser.error("--google-only needs --email")
        if args.kind:
            roles = list(KINDS[args.kind])
        else:
            roles = [r.strip() for r in args.roles.split(",") if r.strip()]
        tenant = args.tenant or Settings.from_env().google_tenant_id
        password = None if args.google_only else read_password()
        try:
            user = users.create(
                args.user_id, tenant, args.name, roles, password, email=args.email
            )
        except UniqueViolation:
            raise SystemExit("That user ID or e-mail already has an account") from None
        except ValueError as problem:
            raise SystemExit(str(problem)) from None
        print(f"Created {user.user_id} ({user.tenant_id}) roles={','.join(user.roles)}")
    elif args.command == "list":
        for user in users.list():
            state = "disabled" if user.disabled else "active"
            email = user.email or "-"
            print(
                f"{user.user_id}\t{email}\t{user.tenant_id}\t{','.join(user.roles)}\t{state}"
            )
    elif args.command == "email":
        users.set_email(args.user_id, args.email)
        print(f"E-mail set for {args.user_id}")
    elif args.command == "kind":
        user = users.set_roles(args.login, list(KINDS[args.kind]))
        if user is None:
            raise SystemExit("No account with that user ID or e-mail")
        print(f"{user.user_id}: roles={','.join(user.roles)}")
    elif args.command == "passwd":
        users.set_password(args.user_id, read_password())
        print(f"Password changed for {args.user_id}")
    else:
        users.set_disabled(args.user_id, args.command == "disable")
        print(f"{args.user_id}: {args.command}d")


if __name__ == "__main__":
    main()
