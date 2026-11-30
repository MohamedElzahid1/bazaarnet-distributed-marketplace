"""Creates the three BazaarNet databases from database/schema.sql and the admin account.

Usage:
    python tools/setup_database.py                 (asks for the MariaDB root password)
    python tools/setup_database.py --host 127.0.0.1 --port 3306 --user root --password xxx

If the sites are on different MariaDB servers, run database/schema.sql on each
server (e.g. from HeidiSQL) and then run this script with --skip-schema.
"""
import argparse
import getpass
import os
import sys

import pymysql

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bazaarnet.config import load_settings          # noqa: E402
from bazaarnet.db import Database                     # noqa: E402
from bazaarnet.services import accounts               # noqa: E402


def run_schema(host, port, user, password):
    path = os.path.join(ROOT, "database", "schema.sql")
    with open(path, encoding="utf-8") as fh:
        lines = [ln for ln in fh if not ln.strip().startswith("--")]
    statements = [s.strip() for s in "".join(lines).split(";\n") if s.strip()]
    conn = pymysql.connect(host=host, port=port, user=user, password=password,
                           autocommit=True, charset="utf8mb4")
    with conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt.rstrip(";"))
    conn.close()
    print(f"Executed {len(statements)} statements from database/schema.sql")


def create_admin(username, password):
    db = Database(load_settings())
    if db.query_one("central", "SELECT 1 FROM user_directory WHERE username = %s", (username,)):
        print(f"Admin '{username}' already exists")
        return
    accounts.register(db, {"username": username, "email": f"{username}@bazaarnet.local",
                           "password": password, "full_name": "System Administrator",
                           "region": "Cairo"})
    db.query("central", "UPDATE user_directory SET role = 'ADMIN' WHERE username = %s",
             (username,))
    print(f"Admin account created: {username} / {password}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=3306)
    ap.add_argument("--user", default="root")
    ap.add_argument("--password")
    ap.add_argument("--skip-schema", action="store_true")
    ap.add_argument("--admin-user", default="admin")
    ap.add_argument("--admin-password", default="Admin@2026")
    args = ap.parse_args()

    if not args.skip_schema:
        pw = args.password if args.password is not None else \
            getpass.getpass(f"MariaDB password for {args.user}@{args.host}: ")
        run_schema(args.host, args.port, args.user, pw)
    create_admin(args.admin_user, args.admin_password)
    print("Database setup complete.")


if __name__ == "__main__":
    main()
