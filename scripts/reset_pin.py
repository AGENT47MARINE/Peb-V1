"""Set a new PIN for a user who forgot theirs: `uv run python scripts/reset_pin.py <username>`.

Also lifts a lockout and signs the user out everywhere.
"""

import argparse
import getpass
import sys

import psycopg

from pebblin_api.routes.auth import hash_pin, valid_pin
from pebblin_core.config import Settings


def reset_pin(database_url: str, username: str, pin: str) -> bool:
    """Return False if there is no such user."""
    with psycopg.connect(database_url) as conn:  # one transaction
        row = conn.execute(
            "UPDATE users SET pin_hash = %s WHERE username = %s RETURNING id",
            (hash_pin(pin), username),
        ).fetchone()
        if row is None:
            return False
        conn.execute("DELETE FROM pin_attempts WHERE user_id = %s", row)
        conn.execute("DELETE FROM sessions WHERE user_id = %s", row)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reset_pin.py")
    parser.add_argument("username")
    username = parser.parse_args(argv).username

    pin = getpass.getpass("New PIN (4-6 digits): ")
    if not valid_pin(pin):
        print("A PIN is 4 to 6 digits.", file=sys.stderr)
        return 1
    if getpass.getpass("Repeat it: ") != pin:
        print("The PINs do not match.", file=sys.stderr)
        return 1
    if not reset_pin(Settings().database_url, username, pin):
        print(f"No user named {username!r}.", file=sys.stderr)
        return 1
    print(f"PIN changed for {username}. They must sign in again.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
