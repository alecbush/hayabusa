"""db: the database, its models, and queries.

    from hayabusa.db import Database, Text, ForeignKey
    db = Database("postgresql://user:pass@localhost/app")    # or sqlite:///app.db, mysql://..., mssql://..., oracle://...

    class Author(db.Model):                                   # bound to db
        name = Text(max_length=100)

    class Book(db.Model):
        title = Text(max_length=200)
        author = ForeignKey(Author, related_name="books")    # column author_id

    Book.objects.filter(author__name="Ann").order_by("-id")[:10]
    db.query("SELECT title FROM books WHERE id = :id", id=1)  # raw SQL -> [{"title": "Go"}]
    with db.transaction():
        ...

Drivers: SQLite uses the stdlib sqlite3. PostgreSQL needs psycopg 3, MySQL/MariaDB needs PyMySQL
(or mysqlclient), SQL Server needs pyodbc, Oracle needs python-oracledb. Identifiers only ever come from
model definitions and are quoted; every value is sent as a bound parameter.
"""
from .columns import (UUID, AutoField, BigInt, Bool, Bytes, Date, DateTime, Decimal, Field, Float, ForeignKey, Int, JSON,
                      Text, Time)
from .engine import FAIL_FAST_SECONDS, Database, DatabaseError, IntegrityError, MultipleObjectsReturned, Result
from .model import (F, Q, Avg, Count, DoesNotExist, ManyToMany, Max, Min, Model, QuerySet, Sum, ValidationError)
from .schema import diff, drop_tables, make_migration, migrate

__all__ = ["Database", "Result", "Model", "Field", "AutoField", "Int", "BigInt", "Float", "Decimal", "Text", "Bool",
           "DateTime", "Date", "Time", "JSON", "Bytes", "UUID", "ForeignKey", "ManyToMany", "QuerySet", "Q", "F",
           "Count", "Sum", "Avg", "Min", "Max", "migrate", "drop_tables", "diff", "make_migration",
           "DatabaseError", "IntegrityError", "MultipleObjectsReturned", "DoesNotExist", "ValidationError",
           "FAIL_FAST_SECONDS"]
