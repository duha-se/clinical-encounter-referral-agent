"""Account administration on the server itself (there is deliberately no web route for this).

Signing up or signing in never grants clinical access. A person with access to this computer and its database
decides who may see patients and visits:

    python -m api.admin list
    python -m api.admin approve doctor@example.org     # grant clinical access (the email must be verified)
    python -m api.admin revoke  doctor@example.org     # remove it and end the doctor's sessions
    python -m api.admin set-email dr.amal doctor@example.org   # an account from before email sign-in

Uses RAFIQ_APP_DB like the server (default data/encounters/rafiq_app.db). Every change is an auth_events row.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime

from api.security import Accounts, AuthError
from api.store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m api.admin", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="accounts and their access")
    for name in ("approve", "revoke"):
        sub.add_parser(name).add_argument("email")
    p = sub.add_parser("set-email", help="give an account from before email sign-in its address")
    p.add_argument("username")
    p.add_argument("email")
    args = parser.parse_args(argv)

    accounts = Accounts(Store())
    try:
        if args.command == "list":
            rows = accounts.store.all("SELECT * FROM doctors ORDER BY id")
            print(f"{'id':>4}  {'clinician id':<16} {'email':<36} {'verified':<8} {'google':<6} {'clinical access':<15} created")
            for r in rows:
                print(f"{r['id']:>4}  {r['username']:<16} {(r['email'] or '-'):<36} "
                      f"{'yes' if r['email_verified_at'] else 'no':<8} {'yes' if r['google_sub'] else 'no':<6} "
                      f"{'granted' if r['clinician_approved'] else 'not granted':<15} "
                      f"{datetime.fromtimestamp(r['created_at']):%Y-%m-%d}")
        elif args.command in ("approve", "revoke"):
            doc = accounts.set_approval(args.email, args.command == "approve")
            print(f"{doc['username']}: clinical access {'granted' if doc['clinician_approved'] else 'removed'}")
        else:
            doc = accounts.set_email(args.username, args.email)
            print(f"{doc['username']}: email set; the doctor must verify it (Sign in -> resend the verification email)")
    except AuthError as exc:
        print(f"refused: {exc.code}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
