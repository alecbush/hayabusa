"""hayabusa.db: databases and models for hayabusa, on PostgreSQL, MySQL/MariaDB, SQLite, SQL Server and Oracle.

    from datetime import date, datetime
    from decimal import Decimal
    from hayabusa.db import Database, Model, col, ref, many, fn, sql, migrate
    db = Database("postgresql://user:pass@localhost/app")    # or sqlite:///app.db, mysql://..., mssql://..., oracle://...

    class Author(Model):
        name: str = col(max_length=100)
        email: str = col(max_length=200, unique=True)
        joined: datetime = col(auto_now_add=True)

    class Book(Model):
        title: str = col(max_length=200, index=True)
        price: Decimal = col(digits=10, places=2, default=0)
        published: date | None                                    # nullable
        author: Author = ref(backref="books", on_delete="cascade")
        tags: list[str] = []                                      # JSON

    db.bind(Author, Book)                                         # these models use db
    migrate([Author, Book])                                       # create/add only; never drops

    ann = Author.create(name="Ann", email="ann@example.com")
    Book.create(title="Go", price=12, author=ann)
    Author.upsert({"email": "ann@example.com", "name": "Ann B."}, conflict=[Author.email])   # insert, or update
    cheap = Book.where(Book.price < 20, Book.author.name.icontains("an")).order(-Book.price).limit(10)
    for b in cheap.include(Book.author):                          # nothing runs before the loop (or .all())
        print(b.title, b.author.name)
    Book.where(author=ann).update(price=Book.price * 2)           # name=value is an equality
    Book.where((Book.price > 10) | ~Book.title.startswith("G")).count()
    Book.where().select(Book.author.name, n=fn.count(), avg=fn.avg(Book.price)).all()   # grouped: [{"name": ...}]
    db.table("books b").join("authors a", on="a.id = b.author_id").where(sql("b.price < :p", p=20)) \
        .select("a.name", "b.title").all()                        # the same Query on tables by name -> dicts
    db.sql("SELECT title FROM books WHERE price < :max", max=20).all()   # native SQL -> [{"title": "Go"}]
    with db.transaction():
        ...

Drivers: SQLite uses the stdlib sqlite3. PostgreSQL needs psycopg 3, MySQL/MariaDB needs PyMySQL
(or mysqlclient), SQL Server needs pyodbc, Oracle needs python-oracledb. Identifiers only ever come from
model definitions or are checked and quoted; every value is sent as a bound parameter.
"""
# flake8: noqa: F401
from .errors import Conflict, DbError, MultipleFound, NotFound, NotLoaded, PreconditionFailed, Unavailable, ValidationError
from .dialects import Dialect, MSSQLDialect, MySQLDialect, OracleDialect, PostgresDialect, SQLiteDialect
from .pool import Database, Result
# the field classes are what annotations become; migration files name them (db.Text(max_length=200))
from .model import (
    AutoField, BigInt, Bool, Bytes, Date, DateTime, Decimal, Field, Float, ForeignKey, Int, JSON, ManyToMany, Model,
    Text, Time, UUID, col, many, ref,
)
from .expr import Col, Func, Ident, Node, SQL, _Compiler, fn, ident, sql
from .query import M2MQuery, Query
from .migrate import (
    AddIndex, AlterColumn, ColumnExists, CreateTables, DropColumn, DropIndex, DropTable, Migration, Not, Operation,
    Precondition, RebuildTable, RenameColumn, RenameTable, RunPython, RunSQL, SQLCheck, TableExists,
    _applied, _AppliedMigration, apply_migrations, create_table_sql, diff, downgrade, drop_tables, make_migration,
    migrate, table, upgrade,
)

__all__ = ["Database", "Model", "col", "ref", "many", "fn", "sql", "ident", "Query",
           "migrate", "drop_tables", "diff", "Migration", "apply_migrations", "RenameColumn", "DropColumn",
           "AlterColumn", "RenameTable", "DropTable", "AddIndex", "CreateTables", "RunSQL", "RebuildTable",
           "upgrade", "downgrade", "DropIndex", "RunPython", "table", "make_migration",
           "TableExists", "ColumnExists", "SQLCheck", "Not", "PreconditionFailed",
           "DbError", "NotFound", "MultipleFound", "Conflict", "Unavailable", "NotLoaded", "ValidationError"]
