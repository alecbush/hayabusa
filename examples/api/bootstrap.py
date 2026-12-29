"""One-shot setup for the dedicated Postgres database in deploy/compose.yml."""
import os

import psycopg
from psycopg import sql

from app import db, migrate


if __name__ == "__main__":
    password = os.environ["APP_DB_PASSWORD"]
    if not password or password == os.environ["PGPASSWORD"]:
        raise SystemExit("Set a separate APP_DB_PASSWORD for the application role")
    migrate(db.models)
    db.close()
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        role = conn.execute("SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
                            "FROM pg_roles WHERE rolname = 'hayabusa_api'").fetchone()
        if role is None:
            conn.execute(sql.SQL("CREATE ROLE hayabusa_api LOGIN PASSWORD {}").format(sql.Literal(password)))
        elif any(role):
            raise SystemExit("Refusing to run with a privileged hayabusa_api role")
        conn.execute("GRANT USAGE ON SCHEMA public TO hayabusa_api")
        conn.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON authors, books TO hayabusa_api")
        conn.execute("GRANT USAGE ON SEQUENCE authors_id_seq, books_id_seq TO hayabusa_api")
    # Catch mismatched secrets on an existing volume before starting the app.
    with psycopg.connect(os.environ["DATABASE_URL"], user="hayabusa_api", password=password):
        pass
