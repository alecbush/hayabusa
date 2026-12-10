"""orm: the old name of the models and lookups, which now live in hayabusa.db. Removed once everything uses
hayabusa.db (step 7 of docs/design/data-layer.md)."""
from .db import *  # noqa: F401,F403
from .db import __all__  # noqa: F401
from .db.dialects import Dialect, MSSQLDialect, MySQLDialect, OracleDialect, PostgresDialect, SQLiteDialect  # noqa: F401
from .db.model import _Compiler, _with_links  # noqa: F401
from .db.schema import _drop_column_sql, create_table_sql  # noqa: F401


def _dialect(db):
    return db.dialect
