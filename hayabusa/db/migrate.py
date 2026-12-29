"""the schema: creating tables from models, comparing, and migrations (named, applied once, reversible)"""
import contextlib
import copy
import decimal as _decimal
import hashlib
import logging
import os
import re
import runpy
import time

from .errors import Conflict, DbError, PreconditionFailed
from .model import AutoField, Bool, DateTime, Decimal, ForeignKey, Model, Text, _with_links
from .pool import _db
from .query import Query

_log = logging.getLogger("hayabusa")


# =====================================================================================================
# schema
# =====================================================================================================
def _literal(v, dia=None):
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float, _decimal.Decimal)):
        return str(v)
    if isinstance(v, str):
        if dia is not None and dia.name == "mysql":  # MySQL reads \ in a string as an escape (unless NO_BACKSLASH_ESCAPES)
            v = v.replace("\\", "\\\\")
        return "'" + v.replace("'", "''") + "'"
    raise ValueError("unsupported default literal %r" % (v,))


def _column_def(dia, f, for_add=False):
    if isinstance(f, AutoField):
        return "%s %s" % (dia.quote(f.column), dia.autoinc_pk(f.big))
    typ = dia.column_type(f)
    if dia.name == "postgresql" and f.kind == "bool":
        typ = "BOOLEAN"
    sql = "%s %s" % (dia.quote(f.column), typ)
    if f.primary_key:
        sql += " PRIMARY KEY"
    elif f.unique:
        sql += " UNIQUE"
    if for_add and f.has_default() and not callable(f.default) and f.default is not None:
        d = f.default
        if dia.name == "postgresql" and f.kind == "bool":
            sql += " DEFAULT " + ("TRUE" if d else "FALSE")
        else:
            sql += " DEFAULT " + _literal(d, dia)
    if not f.null and not f.primary_key:
        sql += " NOT NULL"
    if isinstance(f, ForeignKey) and dia.name != "mysql":  # MySQL ignores REFERENCES on a column: see _fk_clause
        sql += _references(dia, f)
    return sql


def _references(dia, f):
    t = f.target._meta
    return " REFERENCES %s (%s)%s" % (dia.quote(t.table), dia.quote(t.pk.column), _on_delete(dia, f))


def _fk_clause(dia, f):
    """the table-level foreign key: MySQL (before 9.0) parses REFERENCES in a column definition and ignores it"""
    return "FOREIGN KEY (%s)%s" % (dia.quote(f.column), _references(dia, f))


def _on_delete(dia, f):
    """the ON DELETE clause (NO ACTION is the default)"""
    if f.on_delete == "NO ACTION":
        return ""
    return " ON DELETE " + f.on_delete


_FK_NAMES = {  # the foreign key constraints on table :t column :c
    "sqlite": "SELECT \"table\" FROM pragma_foreign_key_list(:t) WHERE \"from\" = :c",
    "postgresql": "SELECT con.conname FROM pg_constraint con JOIN pg_attribute a ON a.attrelid = con.conrelid "
                  "AND a.attnum = ANY(con.conkey) WHERE con.conrelid = to_regclass(:qt) AND con.contype = 'f' "
                  "AND a.attname = :c",
    "mysql": "SELECT constraint_name FROM information_schema.key_column_usage WHERE table_schema = DATABASE() "
             "AND table_name = :t AND column_name = :c AND referenced_table_name IS NOT NULL",
}


def create_table_sql(model, dia, table=None):
    meta = model._meta
    parts = [_column_def(dia, f) for f in meta.fields]
    for group in meta.unique_together:
        parts.append("UNIQUE (%s)" % ", ".join(dia.quote(meta.by_name[n].column) for n in group))
    if dia.name == "mysql":
        parts += [_fk_clause(dia, f) for f in meta.fields if isinstance(f, ForeignKey)]
    stmts = ["CREATE TABLE %s (%s)" % (dia.quote(table or meta.table), ", ".join(parts))]
    if table is None:  # (a table rebuild adds its indexes after the rename)
        for f in meta.fields:
            if (f.index or isinstance(f, ForeignKey)) and not f.unique and not f.primary_key:
                stmts.append(_index_sql(dia, meta, f))
    return stmts


def _ix_name(*parts):
    """an index name of at most 30 characters (kept so names stay what earlier versions made): a longer name keeps
    its start and ends in a hash of the whole, so two long names never cut down to the same one"""
    name = "_".join(parts)
    return name if len(name) <= 30 else name[:21] + "_" + hashlib.sha1(name.encode()).hexdigest()[:8]


def _index_sql(dia, meta, f):
    name = _ix_name("ix", meta.table, f.column)
    return "CREATE INDEX %s ON %s (%s)" % (dia.quote(name), dia.quote(meta.table), dia.quote(f.column))


def _ordered(models):
    """foreign key targets before the tables that reference them"""
    out, seen = [], set()

    def visit(m, stack=()):
        if m in seen:
            return
        if m in stack:
            raise ValueError("foreign key cycle through %s" % m.__name__)
        for f in m._meta.fields:
            if isinstance(f, ForeignKey) and f.target is not m and f.target in models:
                visit(f.target, stack + (m,))
        seen.add(m)
        out.append(m)
    for m in models:
        visit(m)
    return out


def migrate(models, db=None, dry_run=False):
    """create missing tables, add missing columns and their indexes. Never drops or alters existing columns.
    Returns the SQL statements (run unless dry_run)."""
    models = list(models)
    db = _db(db, models[0] if models else None)  # (else the database the models are bound to)
    dia = db.dialect
    if dry_run:
        return _plan(models, db)
    # one run at a time, and the tables are read under the lock: servers that start together take turns, and the
    # later ones find nothing to do. SQLite has no lock of its own: its transaction (BEGIN IMMEDIATE) is one.
    with _migration_lock(db), db.transaction() if dia.name in ("postgresql", "sqlite") else contextlib.nullcontext():
        plan = _plan(models, db)
        for stmt in plan:  # Postgres and SQLite run DDL inside the transaction: all or nothing
            db._execute(stmt)
    return plan


def _plan(models, db):
    """the statements migrate() runs"""
    dia = db.dialect
    plan = []
    for m in _ordered(_with_links(models)):
        meta = m._meta
        existing = {r[0].lower() for r in db._execute(dia.columns_sql(), [meta.table]).rows}
        if not existing:
            plan += create_table_sql(m, dia)
            continue
        for f in meta.fields:
            if f.column.lower() in existing:
                continue
            if not f.null and not (f.has_default() and not callable(f.default) and f.default is not None):
                raise ValueError("%s.%s: a new NOT NULL column on an existing table needs a constant default "
                                 "(or null=True)" % (m.__name__, f.name))
            add = "ADD COLUMN"
            if dia.name == "sqlite" and f.unique:  # SQLite cannot add a UNIQUE column: a unique index does the same
                plain = copy.copy(f)
                plain.unique = False
                plan.append("ALTER TABLE %s %s %s" % (dia.quote(meta.table), add, _column_def(dia, plain, for_add=True)))
                plan.append("CREATE UNIQUE INDEX %s ON %s (%s)" % (dia.quote(_ix_name("ux", meta.table, f.column)),
                                                                  dia.quote(meta.table), dia.quote(f.column)))
                continue
            plan.append("ALTER TABLE %s %s %s" % (dia.quote(meta.table), add, _column_def(dia, f, for_add=True)))
            if dia.name == "mysql" and isinstance(f, ForeignKey):
                plan.append("ALTER TABLE %s ADD %s" % (dia.quote(meta.table), _fk_clause(dia, f)))
            if (f.index or isinstance(f, ForeignKey)) and not f.unique:
                plan.append(_index_sql(dia, meta, f))
    return plan


def drop_tables(models, db=None):
    """DROP the given tables (dependents first). Destroys data: meant for tests."""
    models = list(models)
    db = _db(db, models[0] if models else None)  # (else the database the models are bound to)
    for m in reversed(_ordered(_with_links(models))):
        cols = db._execute(db.dialect.columns_sql(), [m._meta.table]).rows
        if cols:
            db._execute("DROP TABLE %s" % db.dialect.quote(m._meta.table))


# Return (column, declared type, nullable, primary key). Use each server's catalog
# spelling and normalize the aliases produced by our dialects below.
_COLUMNS = {
    "sqlite": 'SELECT name, type, NOT "notnull", pk FROM pragma_table_info(?)',
    "postgresql": """
        SELECT a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
               EXISTS (SELECT FROM pg_constraint c WHERE c.conrelid = a.attrelid
                       AND c.contype = 'p' AND a.attnum = ANY(c.conkey))
        FROM pg_attribute a JOIN pg_class t ON a.attrelid = t.oid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        WHERE n.nspname = current_schema() AND t.relname = $1 AND a.attnum > 0 AND NOT a.attisdropped""",
    "mysql": """
        SELECT column_name, column_type, is_nullable = 'YES', column_key = 'PRI'
        FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = %s""",
}

# One ordered row per index key. Partial indexes do not cover all rows.
_INDEXES = {
    "sqlite": """
        SELECT i.name, i."unique", k.name FROM pragma_index_list(?) i
        JOIN pragma_index_info(i.name) k WHERE NOT i.partial ORDER BY i.name, k.seqno""",
    "postgresql": """
        SELECT i.indexrelid, i.indisunique, a.attname
        FROM pg_index i JOIN pg_class t ON t.oid = i.indrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(num, pos)
        LEFT JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.num
        WHERE n.nspname = current_schema() AND t.relname = $1 AND i.indisvalid AND i.indpred IS NULL
              AND k.pos <= i.indnkeyatts ORDER BY i.indexrelid, k.pos""",
    "mysql": """
        SELECT index_name, non_unique = 0, CASE WHEN sub_part IS NULL THEN column_name END
        FROM information_schema.statistics WHERE table_schema = DATABASE() AND table_name = %s
        ORDER BY index_name, seq_in_index""",
}


def _type_name(dia, typ):
    name = typ.upper().replace(", ", ",")
    if dia.name == "postgresql":
        return (name.replace("CHARACTER VARYING", "VARCHAR").replace("TIMESTAMP WITH TIME ZONE", "TIMESTAMPTZ")
                .replace(" WITHOUT TIME ZONE", ""))
    if dia.name == "mysql":
        return re.sub(r"^(BIGINT|INT)\(\d+\)$", r"\1", name)
    return name


def _check_definitions(db, meta, columns, out):
    dia = db.dialect
    indexed = []
    unique = [tuple(meta.by_name[n].column.lower() for n in group) for group in meta.unique_together]
    for f in meta.fields:
        name = f.column.lower()
        if name not in columns:
            continue
        actual, nullable, pk = columns[name]
        differences = {}
        expected = dia.column_type(f)
        if _type_name(dia, actual) != _type_name(dia, expected):
            differences["type"] = (actual, expected)
        if bool(pk) != bool(f.primary_key):
            differences["primary_key"] = (bool(pk), bool(f.primary_key))
        # SQLite reports even an INTEGER PRIMARY KEY as nullable.
        if not f.primary_key and bool(nullable) != f.null:
            differences["nullable"] = (bool(nullable), f.null)
        if differences:
            out.setdefault("changed_columns", {}).setdefault(meta.table, {})[f.column] = differences
        if not f.primary_key:
            if f.unique:
                unique.append((name,))
            elif f.index or isinstance(f, ForeignKey):
                indexed.append(name)
    if not (indexed or unique):
        return
    indexes = {}
    for key, is_unique, column in db._execute(_INDEXES[dia.name], [meta.table]).rows:
        indexes.setdefault((key, is_unique), []).append(column.lower() if column else None)
    for name in indexed:
        if not any(cols[0] == name for cols in indexes.values()):
            out.setdefault("missing_indexes", {}).setdefault(meta.table, []).append(name)
    for group in unique:
        if not any(u and set(cols) == set(group) for (_, u), cols in indexes.items()):
            out.setdefault("missing_unique", {}).setdefault(meta.table, []).append(group)


def diff(models, db=None):
    """Compare tables, columns, required indexes, uniqueness and foreign key presence.
    changed_columns reports (actual, expected) pairs. Only report drift, never change data."""
    models = list(models)
    db = _db(db, models[0] if models else None)  # (else the database the models are bound to)
    out = {"missing_tables": [], "missing_columns": {}, "extra_columns": {}}
    for m in _ordered(_with_links(models)):
        meta = m._meta
        rows = db._execute(_COLUMNS[db.dialect.name], [meta.table]).rows
        have = {r[0].lower(): r[0] for r in rows}
        if not have:
            out["missing_tables"].append(meta.table)
            continue
        want = {c.lower() for c in meta.columns}
        missing = [c for c in meta.columns if c.lower() not in have]
        extra = sorted(have[c] for c in have if c not in want)
        if missing:
            out["missing_columns"][meta.table] = missing
        if extra:
            out["extra_columns"][meta.table] = extra
        _check_definitions(db, meta, {r[0].lower(): r[1:] for r in rows}, out)
        q = _FK_NAMES.get(db.dialect.name)
        for f in meta.fields:
            if isinstance(f, ForeignKey) and f.column.lower() in have and q:
                args = {k: v for k, v in (("qt", db.dialect.quote(meta.table)), ("t", meta.table), ("c", f.column))
                        if ":" + k in q}
                if not db.sql(q, **args)._execute().rows:
                    out.setdefault("missing_foreign_keys", {}).setdefault(meta.table, []).append(f.column)
    return out


# =====================================================================================================
# explicit migrations: named, applied once, recorded in the orm_migrations table
# =====================================================================================================
def _table(x):
    return x._meta.table if isinstance(x, type) and issubclass(x, Model) else x


class Operation:
    def sql(self, db):
        """-> list of SQL statements for this database"""
        raise NotImplementedError

    def run(self, db):
        for stmt in self.sql(db):
            db._execute(stmt)

    def state(self, state):
        """apply this operation to a schema state {table: {"cols", "unique"}} (see make_migration)"""

    def __repr__(self):
        return "%s(%s)" % (type(self).__name__, ", ".join("%s=%r" % kv for kv in vars(self).items()))


class RenameColumn(Operation):
    def __init__(self, model_or_table, old, new):
        self.table, self.old, self.new = _table(model_or_table), old, new

    def sql(self, db):
        d = db.dialect
        return ["ALTER TABLE %s RENAME COLUMN %s TO %s" % (d.quote(self.table), d.quote(self.old), d.quote(self.new))]

    def state(self, state):
        t = _entry(state, self.table)
        t["cols"] = {self.new if c == self.old else c: f for c, f in t["cols"].items()}
        t["unique"] = tuple(tuple(self.new if c == self.old else c for c in g) for g in t["unique"])


class DropColumn(Operation):
    """destroys the column's data"""

    def __init__(self, model_or_table, column):
        self.table, self.column = _table(model_or_table), column

    def sql(self, db):
        d = db.dialect
        if d.name == "sqlite":
            rebuilt = _sqlite_drop_by_rebuild(db, self.table, self.column)
            if rebuilt:
                return rebuilt
        out = []
        name = _ix_name("ix", self.table, self.column)
        old = ("ix_%s_%s" % (self.table, self.column))[:30]  # what versions before 0.3 named a long one
        for ix in (name,) if old == name else (name, old):
            ix = d.quote(ix)
            if d.name == "sqlite":  # SQLite refuses to drop an indexed column
                out.append("DROP INDEX IF EXISTS %s" % ix)
        out.append("ALTER TABLE %s DROP COLUMN %s" % (d.quote(self.table), d.quote(self.column)))
        return out

    def state(self, state):
        t = _entry(state, self.table)
        t["cols"].pop(self.column, None)
        t["unique"] = tuple(g for g in t["unique"] if self.column not in g)


class AlterColumn(Operation):
    """change a column's type and nullability to match the model's current field definition.
    On SQLite (which cannot alter columns) the table is rebuilt with its data, keeping foreign keys intact."""

    def __init__(self, model, field):
        self.model, self.field = model, field

    def sql(self, db):
        d = db.dialect
        f = self.model._meta.by_name[self.field]
        t, c = d.quote(self.model._meta.table), d.quote(f.column)
        typ = d.column_type(f)
        if d.name == "sqlite":  # the rebuilt table has UNIQUE where the model says; a unique index it had goes
            ux = () if f.unique else (_ix_name("ux", self.model._meta.table, f.column),)
            return RebuildTable(self.model, drop_indexes=ux).sql(db)
        if d.name == "postgresql":
            # text: no USING cast, which would cut longer values short; without it PostgreSQL refuses them
            using = "" if f.kind == "text" else " USING %s::%s" % (c, typ)
            alter = ["ALTER TABLE %s ALTER COLUMN %s TYPE %s%s, ALTER COLUMN %s %s NOT NULL" % (
                t, c, typ, using, c, "DROP" if f.null else "SET")]
        else:  # mysql
            alter = ["ALTER TABLE %s MODIFY COLUMN %s %s %sNULL%s" % (t, c, typ, "" if f.null else "NOT ",
                                                                    " AUTO_INCREMENT" if isinstance(f, AutoField) else "")]
        if not isinstance(f, ForeignKey):
            return alter
        # its ON DELETE lives on the constraint: drop it, change the column, make it again as the model says
        tm = f.target._meta
        q = _FK_NAMES[d.name]
        args = {k: v for k, v in (("qt", t), ("t", self.model._meta.table), ("c", f.column)) if ":" + k in q}
        names = [r[0] for r in db.sql(q, **args)._execute().rows]
        drop = "DROP FOREIGN KEY" if d.name == "mysql" else "DROP CONSTRAINT"
        name = names[0] if names else _ix_name("fk", self.model._meta.table, f.column)
        return (["ALTER TABLE %s %s %s" % (t, drop, d.quote(n)) for n in names] + alter +
                ["ALTER TABLE %s ADD CONSTRAINT %s FOREIGN KEY (%s) REFERENCES %s (%s)%s" % (
                    t, d.quote(name), c, d.quote(tm.table), d.quote(tm.pk.column), _on_delete(d, f))])

    def state(self, state):
        f = self.model._meta.by_name[self.field]
        _entry(state, self.model._meta.table)["cols"][f.column] = f


class RenameTable(Operation):
    def __init__(self, old, new):
        self.old, self.new = _table(old), _table(new)

    def sql(self, db):
        d = db.dialect
        if d.name == "mysql":
            return ["RENAME TABLE %s TO %s" % (d.quote(self.old), d.quote(self.new))]
        sql = ["ALTER TABLE %s RENAME TO %s" % (d.quote(self.old), d.quote(self.new))]
        if d.name == "sqlite":  # _run turns legacy_alter_table on for rebuilds; under it a rename leaves the
            # REFERENCES of other tables pointing at the old name
            sql = ["PRAGMA legacy_alter_table = OFF"] + sql + ["PRAGMA legacy_alter_table = ON"]
        return sql

    def state(self, state):
        state[self.new] = state.pop(self.old, None) or _entry(state, self.new)


class DropTable(Operation):
    """destroys the table and its data"""

    def __init__(self, model_or_table):
        self.table = _table(model_or_table)

    def sql(self, db):
        return ["DROP TABLE %s" % db.dialect.quote(self.table)]

    def state(self, state):
        state.pop(self.table, None)


class AddIndex(Operation):
    def __init__(self, model, *fields, unique=False, name=None):
        self.model, self.fields, self.unique, self.name = model, fields, unique, name

    def sql(self, db):
        d = db.dialect
        meta = self.model._meta
        cols = [meta.by_name[f].column for f in self.fields]
        name = self.name or _ix_name("ux" if self.unique else "ix", meta.table, *cols)
        return ["CREATE %sINDEX %s ON %s (%s)" % ("UNIQUE " if self.unique else "", d.quote(name), d.quote(meta.table),
                                                 ", ".join(d.quote(c) for c in cols))]

    def state(self, state):
        if len(self.fields) == 1 and not self.unique:
            _set_index(state, self.model._meta.table, self.model._meta.by_name[self.fields[0]].column, True)


class DropIndex(Operation):
    """drop an index that AddIndex or index=True made: DropIndex(Book, "title") takes column names"""

    def __init__(self, model_or_table, *columns, unique=False, name=None):
        self.table, self.columns, self.unique, self.name = _table(model_or_table), columns, unique, name

    def sql(self, db):
        d = db.dialect
        name = self.name or _ix_name("ux" if self.unique else "ix", self.table, *self.columns)
        on = " ON %s" % d.quote(self.table) if d.name == "mysql" else ""
        return ["DROP INDEX %s%s" % (d.quote(name), on)]

    def state(self, state):
        if len(self.columns) == 1 and not self.unique:
            _set_index(state, self.table, self.columns[0], False)


class CreateTables(Operation):
    """create missing tables / add missing columns for these models (same as migrate())"""

    def __init__(self, *models):
        self.models = models

    def sql(self, db):
        return migrate(self.models, db, dry_run=True)

    def state(self, state):
        for m in _ordered(_with_links(self.models)):
            new = _snapshot(m)
            for c, f in new["cols"].items():
                state.setdefault(m._meta.table, new)["cols"].setdefault(c, f)


class RunSQL(Operation):
    """RunSQL("UPDATE tickets SET status_id = :new WHERE status_id = :old", new="closed", old="legacy"), run
    as db.sql(...).run(). Pass a dict for SQL that differs per database: RunSQL({"postgresql": "...", "*": "..."})"""

    def __init__(self, sql, **params):
        self.statements, self.params = sql, params

    def run(self, db):
        for stmt in self.sql(db):
            db.sql(stmt, **self.params).run()

    def sql(self, db):
        s = self.statements
        if isinstance(s, dict):
            s = s.get(db.dialect.name, s.get("*"))
            if s is None:
                raise ValueError("RunSQL has no statement for %s" % db.dialect.name)
        return [s] if isinstance(s, str) else list(s)


class RunPython(Operation):
    """RunPython(fn) calls fn(db) inside the migration, for changes to data written with the ORM. Query through
    the database you are given, Status.using(db), and use the models as they are when the migration
    runs: a model that later loses a column the code reads breaks the old migration."""

    def __init__(self, fn):
        self.fn = fn

    def sql(self, db):
        return ["-- python: %s" % getattr(self.fn, "__name__", self.fn)]

    def run(self, db):
        self.fn(db)


class RebuildTable(Operation):
    """recreate a table from the model definition and copy the data across (the SQLite way to alter columns).
    Columns present in both are copied; new columns get their defaults."""

    def __init__(self, model, renames=None, drop_indexes=()):
        self.model, self.renames = model, renames or {}  # {new column: old column}
        self.drop_indexes = drop_indexes  # names of indexes the old table has that the new one must not

    def sql(self, db):
        d = db.dialect
        meta = self.model._meta
        have = {r[0] for r in db._execute(d.columns_sql(), [meta.table]).rows}
        extra = have - {self.renames.get(f.column, f.column) for f in meta.fields}
        if extra:  # the copy takes the model's columns only: these would be deleted with their data
            raise ValueError("rebuilding %s would delete its columns %s, which the model does not have: drop them first "
                             "(DropColumn), or add them to the model" % (meta.table, ", ".join(sorted(extra))))
        kept = []  # indexes made outside the model (AddIndex, RunSQL): made again after the rebuild
        if d.name == "sqlite":
            own = ({_ix_name("ix", meta.table, f.column) for f in meta.fields} |
                   {_ix_name("ux", meta.table, f.column) for f in meta.fields if f.unique})  # UNIQUE in the new table
            kept = [r[1] for r in db._execute("SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? "
                                              "AND sql IS NOT NULL ORDER BY name", [meta.table]).rows
                    if r[0] not in own and r[0] not in self.drop_indexes]
        tmp = "_new_" + meta.table
        cols = []
        srcs = []
        for f in meta.fields:
            src = self.renames.get(f.column, f.column)
            if src in have:
                cols.append(d.quote(f.column))
                srcs.append(d.quote(src))
            elif not f.null and not (f.has_default() and not callable(f.default)):
                raise ValueError("%s.%s is new and NOT NULL without a constant default" % (meta.table, f.name))
        out = create_table_sql(self.model, d, table=tmp)
        for f in meta.fields:  # constant defaults for brand-new columns
            src = self.renames.get(f.column, f.column)
            if src not in have and f.has_default() and not callable(f.default) and f.default is not None:
                cols.append(d.quote(f.column))
                srcs.append(_literal(f.default))
        out.append("INSERT INTO %s (%s) SELECT %s FROM %s" % (d.quote(tmp), ", ".join(cols), ", ".join(srcs),
                                                             d.quote(meta.table)))
        out.append("DROP TABLE %s" % d.quote(meta.table))
        out.append("ALTER TABLE %s RENAME TO %s" % (d.quote(tmp), d.quote(meta.table)))
        for f in meta.fields:
            if (f.index or isinstance(f, ForeignKey)) and not f.unique and not f.primary_key:
                out.append(_index_sql(d, meta, f))
        if d.name == "sqlite":
            out += kept + _sqlite_triggers(db, meta.table) + _sqlite_keep_sequence(db, meta.table)
        return out

    def state(self, state):
        state[self.model._meta.table] = _snapshot(self.model)


def _sqlite_triggers(db, table):
    """the table's triggers: DROP TABLE in a rebuild deletes them, so they are made again after it"""
    return [r[0] for r in db._execute("SELECT sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ? "
                                      "AND sql IS NOT NULL ORDER BY name", [table]).rows]


def _sqlite_keep_sequence(db, table):
    """statements that keep AUTOINCREMENT from handing out the keys of deleted rows again after a rebuild"""
    if not db._execute("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'").rows:
        return []
    rows = db._execute("SELECT seq FROM sqlite_sequence WHERE name = ?", [table]).rows
    if not rows:
        return []
    seq, name = int(rows[0][0]), _literal(table)
    return ["INSERT INTO sqlite_sequence (name, seq) SELECT %s, 0 WHERE NOT EXISTS "
            "(SELECT 1 FROM sqlite_sequence WHERE name = %s)" % (name, name),
            "UPDATE sqlite_sequence SET seq = MAX(seq, %d) WHERE name = %s" % (seq, name)]


def _split_defs(body):
    """the inside of CREATE TABLE (...) -> its column and constraint definitions (commas inside parentheses and
    quotes do not split; -- and /* */ comments are left out)"""
    out, depth, quote, cur, i = [], 0, None, [], 0
    while i < len(body):
        ch = body[i]
        if quote:
            if ch == quote:
                quote = None
        elif body.startswith("--", i) or body.startswith("/*", i):
            end = body.find("\n" if ch == "-" else "*/", i + 2)
            i = len(body) if end < 0 else end + (1 if ch == "-" else 2)
            cur.append(" ")
            continue
        elif ch in "'\"`":
            quote = ch
        elif ch == "[":
            quote = "]"
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur, i = [], i + 1
            continue
        cur.append(ch)
        i += 1
    out.append("".join(cur).strip())
    return out


def _mentions(text, column):
    """True when SQL text names this column (quoted in any style, or bare)"""
    c = re.escape(column)
    return re.search(r'"%s"|`%s`|\[%s\]|(?<![\w"`\[])%s(?![\w"`\]])' % (c, c, c, c), text, re.I) is not None


def _sqlite_drop_by_rebuild(db, table, column):
    """SQLite's DROP COLUMN refuses a UNIQUE, key or foreign key column: then rebuild the table from its stored
    definition without the column. It also refuses an indexed column: then drop those indexes first.
    -> the statements, or None when the table is not there yet (as in a dry run of migrations that create it)"""
    rows = db._execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", [table]).rows
    if not rows:
        return None
    create = rows[0][0]
    body = create[create.index("(") + 1:create.rindex(")")]
    defs = _split_defs(body)
    constraint = re.compile(r"(CONSTRAINT|UNIQUE|PRIMARY|FOREIGN|CHECK)\b", re.I)
    mine = [x for x in defs if not constraint.match(x) and _mentions(x.split(None, 1)[0], column)]
    if not mine:
        return None
    q = db.dialect.quote
    indexes = db._execute("SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? AND sql IS NOT NULL",
                          [table]).rows
    on_column = [(n, sql) for n, sql in indexes if _mentions(sql[sql.index("(", sql.upper().index(" ON ")):], column)]
    own, others = mine[0], [x for x in defs if x is not mine[0]]
    table_level = [x for x in others if constraint.match(x) and _mentions(x, column)]
    if not (re.search(r"\b(UNIQUE|PRIMARY\s+KEY|REFERENCES)\b", own, re.I) or table_level):
        return ["DROP INDEX %s" % q(n) for n, _ in on_column] + \
               ["ALTER TABLE %s DROP COLUMN %s" % (q(table), q(column))]
    if re.search(r"\bPRIMARY\s+KEY\b", own, re.I):
        raise ValueError("%s.%s is the primary key: it cannot be dropped" % (table, column))
    keep = [r[0] for r in db._execute("SELECT name FROM pragma_table_info(?)", [table]).rows if r[0].lower() != column.lower()]
    tmp = "_new_" + table
    cols = ", ".join(q(c) for c in keep)
    out = ["CREATE TABLE %s (%s)" % (q(tmp), ", ".join(x for x in others if x not in table_level)),
           "INSERT INTO %s (%s) SELECT %s FROM %s" % (q(tmp), cols, cols, q(table)),
           "DROP TABLE %s" % q(table),
           "ALTER TABLE %s RENAME TO %s" % (q(tmp), q(table))]
    out += [sql for n, sql in indexes if (n, sql) not in on_column]
    return out + _sqlite_triggers(db, table) + _sqlite_keep_sequence(db, table)


class Precondition:
    """a check a migration runs before its operations: call it with the database -> true or false.
    A plain function fn(db) works as a precondition too."""

    def __call__(self, db):
        raise NotImplementedError

    __repr__ = Operation.__repr__


class TableExists(Precondition):
    def __init__(self, model_or_table):
        self.table = _table(model_or_table)

    def __call__(self, db):
        return bool(db._execute(db.dialect.columns_sql(), [self.table]).rows)


class ColumnExists(Precondition):
    def __init__(self, model_or_table, column):
        self.table, self.column = _table(model_or_table), column

    def __call__(self, db):
        return self.column.lower() in {r[0].lower() for r in db._execute(db.dialect.columns_sql(), [self.table]).rows}


class SQLCheck(Precondition):
    """SQLCheck("SELECT COUNT(*) FROM tickets WHERE status_id = 'legacy'", 0): true when the first value the
    query returns equals expect"""

    def __init__(self, sql, expect):
        self.sql, self.expect = sql, expect

    def __call__(self, db):
        rows = db._execute(self.sql).rows
        return bool(rows) and rows[0][0] == self.expect


class Not(Precondition):
    def __init__(self, pre):
        self.pre = pre

    def __call__(self, db):
        return not self.pre(db)


class Migration:
    """Migration(name, *operations, down=[operations that undo them], pre=[preconditions], on_fail="halt").
    Without down it cannot be reverted. When a precondition is false, on_fail decides: "halt" raises
    PreconditionFailed, "skip" leaves the migration pending (it is checked again next time), "mark_ran"
    records it as applied without running it."""

    def __init__(self, name, *operations, down=None, pre=(), on_fail="halt"):
        if not name or len(name) > 200:
            raise ValueError("migration name must be 1-200 characters")
        if on_fail not in ("halt", "skip", "mark_ran"):
            raise ValueError("on_fail must be 'halt', 'skip' or 'mark_ran'")
        self.name, self.operations, self.down, self.pre, self.on_fail = name, operations, down, pre, on_fail


class _AppliedMigration(Model):
    __table__ = "orm_migrations"
    name = Text(max_length=200, primary_key=True)
    applied = DateTime(auto_now_add=True)
    ran = Bool(default=True)  # false: recorded by on_fail="mark_ran", its operations never ran


def _load(migrations):
    """a list of Migration, or the path of a folder of migration files, which run in order of file name.
    A file sets `up` (a list of operations) and `down` (the operations that undo them, or None)."""
    if not isinstance(migrations, (str, os.PathLike)):
        out = list(migrations)
    else:
        out = []
        for stem in _stems(migrations):
            ns = runpy.run_path(os.path.join(migrations, stem + ".py"))
            out.append(Migration(stem, *ns.get("up", ()), down=ns.get("down"), pre=ns.get("pre", ()),
                                 on_fail=ns.get("on_fail", "halt")))
    if len({m.name for m in out}) != len(out):
        raise ValueError("duplicate migration names")
    return out


def _stems(path):
    return sorted(f[:-3] for f in os.listdir(path) if f.endswith(".py") and f[0] not in "_.") if os.path.isdir(path) else []


def _find(migs, to):
    """the migration with this name, or the only one whose name starts with it ("0003")"""
    hits = [m for m in migs if m.name == to] or [m for m in migs if m.name.startswith(to)]
    if len(hits) != 1:
        raise ValueError("%r matches %s" % (to, "several migrations" if hits else "no migration"))
    return hits[0]


def _applied(db, create=True):
    """-> {name: whether its operations ran}; create=False (dry runs) changes nothing: no table, none applied"""
    plan = migrate([_AppliedMigration], db, dry_run=not create)
    if not create and any(x.startswith("CREATE TABLE") for x in plan):
        return {}
    return {m.name: bool(m.ran) for m in Query(_AppliedMigration, db)}


def _run(db, name, ops, up):
    """run one migration's operations, then record it (up) or forget it (down) -> False when another process
    applied it first (SQLite, which has no migration lock: the transaction is what makes them take turns)"""
    d = db.dialect
    if d.name == "sqlite":  # table rebuilds must not fire ON DELETE CASCADE: FK enforcement off, checked at the end
        if getattr(db._tl, "depth", 0):  # (SQLite ignores the PRAGMA inside a transaction)
            raise ValueError("run migrations outside db.transaction(): on SQLite a table rebuild inside one would "
                             "delete the rows that reference the table")
        db.execute_raw("PRAGMA foreign_keys = OFF")
        db.execute_raw("PRAGMA legacy_alter_table = ON")  # else the rebuild's RENAME fails on views of the table
    try:
        with db.transaction() if d.name in ("postgresql", "sqlite") else contextlib.nullcontext():
            if up and d.name == "sqlite" and Query(_AppliedMigration, db).where(name=name).exists():
                return False
            for op in ops:  # one at a time: later operations see earlier changes
                op.run(db)
            if d.name == "sqlite":
                bad = db._execute("PRAGMA foreign_key_check").rows
                if bad:
                    raise Conflict("migration %s breaks foreign keys: %r" % (name, bad[:5]))
            if up:
                _AppliedMigration(name=name).save(db)
            else:
                Query(_AppliedMigration, db).where(name=name).delete()
    finally:
        if d.name == "sqlite":
            db.execute_raw("PRAGMA foreign_keys = ON")
            db.execute_raw("PRAGMA legacy_alter_table = OFF")
    return True


MIGRATION_LOCK_WAIT = 600.0  # seconds upgrade()/downgrade() wait for another server's migration run to end


@contextlib.contextmanager
def _migration_lock(db):
    """one upgrade()/downgrade() at a time per database, across processes and servers: servers that all
    migrate on start take turns, and the later ones find nothing left to do. PostgreSQL, MySQL and SQL
    Server only; the lock is the session's, so a run that dies releases it."""
    d = db.dialect
    with db._pin(), db._no_query_timeout():  # a migration may run for minutes
        if d.name == "sqlite":  # no lock to take: wait for the other run's transaction as long as a lock would
            old = db._execute("PRAGMA busy_timeout").rows[0][0]
            db.execute_raw("PRAGMA busy_timeout = %d" % (MIGRATION_LOCK_WAIT * 1000))
            try:
                yield
            finally:
                db.execute_raw("PRAGMA busy_timeout = %d" % old)
            return
        if d.try_lock is None:
            yield
            return
        end = time.monotonic() + MIGRATION_LOCK_WAIT
        while not db._execute(d.try_lock).rows[0][0]:  # polled: a blocking wait would hit query_timeout
            if time.monotonic() > end:
                raise DbError("another migration run still holds the lock after %g s" % MIGRATION_LOCK_WAIT)
            time.sleep(0.5)
        try:
            yield
        finally:
            with contextlib.suppress(Exception):  # a lost connection has already released it
                db._execute(d.unlock)


def upgrade(migrations, db, dry_run=False, to=None):
    """apply each migration not yet recorded, in order -> names applied (or, with dry_run, {name: [sql]}).
    migrations is a list of Migration or the path of a folder of migration files; `to` stops after that one.
    Each migration runs in one transaction on PostgreSQL and SQLite (all-or-nothing). MySQL commits DDL
    immediately, so a failure there can leave a migration half-applied.
    Preconditions are checked when a migration is about to run; dry_run does not check them."""
    db = _db(db)
    migs = _load(migrations)
    if to is not None:
        migs = migs[:migs.index(_find(migs, to)) + 1]
    if dry_run:
        done = _applied(db, create=False)
        return {m.name: [s for op in m.operations for s in op.sql(db)] for m in migs if m.name not in done}
    out = []
    with _migration_lock(db):
        done = _applied(db)  # read under the lock: another server may just have applied some
        for m in migs:
            if m.name in done:
                continue
            failed = next((p for p in m.pre if not p(db)), None)
            if failed is None:
                if not _run(db, m.name, m.operations, True):
                    continue
            elif m.on_fail == "halt":
                raise PreconditionFailed("migration %s: precondition %r is false" % (m.name, failed))
            elif m.on_fail == "skip":
                _log.warning("migration %s skipped: precondition %r is false", m.name, failed)
                continue
            else:
                _log.warning("migration %s marked as applied without running: precondition %r is false",
                             m.name, failed)
                _AppliedMigration(name=m.name, ran=False).save(db)
            out.append(m.name)
    return out


apply_migrations = upgrade  # the name it had before downgrade() existed (db is now required)


def downgrade(migrations, db, dry_run=False, to=None):
    """revert applied migrations, newest first, by running their `down` operations -> names reverted (or, with
    dry_run, {name: [sql]}). Without `to` only the last applied one is reverted; to=name goes back to that
    migration, which stays applied; to="base" reverts all. Nothing runs if one of them has no `down`."""
    db = _db(db)
    migs = _load(migrations)
    with contextlib.nullcontext() if dry_run else _migration_lock(db):
        done = _applied(db, create=not dry_run)
        todo = [m for m in (migs if to in (None, "base") else migs[migs.index(_find(migs, to)) + 1:]) if m.name in done]
        todo = todo[::-1][:1] if to is None else todo[::-1]
        for m in todo:
            if m.down is None and done[m.name]:
                raise ValueError("migration %s has no down operations: it cannot be reverted" % m.name)
        if dry_run:  # (a migration marked as applied only loses its record)
            return {m.name: [s for op in m.down for s in op.sql(db)] if done[m.name] else [] for m in todo}
        for m in todo:
            _run(db, m.name, m.down if done[m.name] else (), False)
        return [m.name for m in todo]


# =====================================================================================================
# migration files: written from the difference between the models and the schema the files already build
# =====================================================================================================
def table(name, columns, unique=()):
    """a table as a migration file freezes it: table("books", {"id": AutoField(), "title": Text()}), keyed by
    column. The result stands in for a model in every operation, so the file keeps its meaning after the
    model it was written from changes. unique lists the column groups of __unique_together__."""
    attrs = {"__table__": name, "__unique_together__": unique}
    for col, f in columns.items():
        if isinstance(f, ForeignKey):
            if not col.endswith("_id"):
                raise ValueError("foreign key column %r must end in _id" % col)
            f.related_name, col = "+", col[:-3]  # no reverse accessor on the target
        attrs[col] = f
    return type("table:" + name, (Model,), attrs)  # (":" keeps it apart from real models in the registry)


def _entry(state, table):
    return state.setdefault(table, {"cols": {}, "unique": ()})


def _set_index(state, table, column, on):
    cols = _entry(state, table)["cols"]
    if column in cols:
        cols[column] = copy.copy(cols[column])  # (the field may belong to a model: change a copy)
        cols[column].index = on


def _snapshot(model):
    meta = model._meta
    return {"cols": {f.column: f for f in meta.fields},
            "unique": tuple(tuple(meta.by_name[n].column for n in g) for g in meta.unique_together)}


def _state(models):
    """the schema that models describe, in the form the files are replayed into"""
    state = {}
    CreateTables(*models).state(state)
    return state


def _indexed(f):
    return (f.index or isinstance(f, ForeignKey)) and not f.unique and not f.primary_key


def _field_src(f, full=True):
    """a field as the source text a migration file rebuilds it from. full=False leaves out what AlterColumn
    does not apply (index, default): two fields with the same short text need no AlterColumn."""
    a = []
    if isinstance(f, ForeignKey):
        t = f.target._meta
        a.append("db.table(%r, {%r: %s})" % (t.table, t.pk.column, _field_src(t.pk, False)))
        if f.on_delete != "CASCADE":
            a.append("on_delete=%r" % f.on_delete)
    elif isinstance(f, AutoField):
        a += ["big=True"] * f.big
    elif isinstance(f, Decimal):
        a += [str(f.max_digits), str(f.places)]
    elif isinstance(f, Text) and f.max_length:
        a.append("max_length=%d" % f.max_length)
    elif isinstance(f, DateTime) and not f.tz:
        a.append("tz=False")
    a += [k + "=True" for k in ("null", "unique", "index")[:3 if full else 2] if getattr(f, k)]
    if f.primary_key and not isinstance(f, AutoField):
        a.append("primary_key=True")
    d = f.default
    if full and isinstance(d, (int, float, str, _decimal.Decimal)):  # the constant defaults ADD COLUMN can carry
        a.append("default=%r" % (float(d) if isinstance(d, _decimal.Decimal) else d))
    cls = next(c for c in type(f).__mro__ if c.__module__ == Model.__module__)  # a custom field freezes as its base class here
    return "db.%s(%s)" % (cls.__name__, ", ".join(a))


def _table_src(name, t):
    cols = "".join("    %r: %s,\n" % (c, _field_src(f)) for c, f in t["cols"].items())
    return "db.table(%r, {\n%s}%s)" % (name, cols, ", unique=%r" % (list(t["unique"]),) if t["unique"] else "")


def _ops(a, b, defs, suffix="", strict=True):
    """the operations, as lines of source, that take schema state a to state b. Order: new tables and columns,
    dropped columns, indexes, type changes, dropped tables. The tables they
    use are added to defs as {variable: source}."""
    def var(name):
        v = "t_" + re.sub(r"\W", "_", name) + suffix
        defs[v] = _table_src(name, b[name])
        return v

    schema = []
    for name, t in b.items():  # (b lists foreign key targets first)
        was = a.get(name) or {"cols": {}}
        cols, had = t["cols"], was["cols"] or t["cols"]
        new = [c for c in cols if c not in had]
        for c in new if strict else ():
            if not cols[c].null and "default=" not in _field_src(cols[c]):
                raise ValueError("%s.%s: a new NOT NULL column on an existing table needs a constant default "
                                 "(or null=True)" % (name, c))
        if new or not was["cols"]:
            schema.append("db.CreateTables(%s)," % var(name))
        schema += ["db.DropColumn(%r, %r)," % (name, c) for c in had if c not in cols]
        both = [(c, f, had[c]) for c, f in cols.items() if c in had]
        for c, f, old in both:  # before the type changes: on SQLite those rebuild the table with b's indexes
            if _indexed(f) != _indexed(old):
                schema.append("db.AddIndex(%s, %r)," % (var(name), c) if _indexed(f) else
                              "db.DropIndex(%r, %r)," % (name, c))
        for c, f, old in both:
            if _field_src(f, False) != _field_src(old, False):
                note = "  # unique changed: only SQLite applies that here" if f.unique != old.unique else ""
                schema.append("db.AlterColumn(%s, %r),%s" % (var(name), c, note))
    return schema + ["db.DropTable(%r)," % n for n in reversed(list(a)) if n not in b]


def _write(path, name, defs, up, down, dry_run=False):
    body = "".join("%s = %s\n\n" % kv for kv in defs.items()) + "up = [\n%s]\n\n" % "".join("    %s\n" % x for x in up)
    body += "down = [\n%s]\n" % "".join("    %s\n" % x for x in down)
    text = '"""%s"""\nfrom hayabusa import db\n\n' % name.replace("\\", "/").replace('"', "'") + body  # (a \ could end the docstring)
    if dry_run:
        return text
    os.makedirs(path, exist_ok=True)
    n = max([int(x[:4]) for x in _stems(path) if x[:4].isdigit()], default=0) + 1
    file = os.path.join(path, "%04d_%s.py" % (n, re.sub(r"\W+", "_", name).strip("_").lower() or "auto"))
    with open(file, "x", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return file


def make_migration(models, name=None, path="migrations", dry_run=False, empty=False):
    """compare the models with the schema the migration files in `path` build, and write the next file: `up`
    closes the difference, `down` undoes it. Both are plain lists to edit (a rename shows up as a drop and
    an add: replace the pair with RenameColumn). Returns the new file's path (with dry_run its text, and
    nothing is written), or None when the models and the files agree. No database is needed.
    empty=True writes a file with empty lists, for changes you write yourself (RunSQL, RunPython)."""
    if empty:
        return _write(path, name or "data", {}, [], [], dry_run)
    migs, old, new, defs = _load(path), {}, _state(models), {}
    for m in migs:
        for op in m.operations:
            op.state(old)
    up = _ops(old, new, defs)
    if not up:
        return None
    return _write(path, name or ("auto" if migs else "initial"), defs, up, _ops(new, old, defs, "_old", False), dry_run)
