"""schema: DDL from models, and the comparison of models with a database"""
import contextlib
import decimal as _decimal

from .columns import AutoField, ForeignKey
from .model import _db, _with_links


# one row per column name of table :t in the current schema, by db.dialect.name
_COLUMNS = {
    "postgresql": "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() "
                  "AND table_name = :t",
    "sqlite": "SELECT name FROM pragma_table_info(:t)",
    "mysql": "SELECT column_name FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = :t",
    "mssql": "SELECT column_name FROM information_schema.columns WHERE table_schema = SCHEMA_NAME() AND table_name = :t",
    "oracle": "SELECT column_name FROM user_tab_columns WHERE table_name = :t",
}


def table_columns(db, table):
    """-> the column names of table, [] when it does not exist"""
    return [r[0] for r in db._named(_COLUMNS[db.dialect.name], {"t": table}).rows]


# =====================================================================================================
# schema
# =====================================================================================================
def _literal(v):
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float, _decimal.Decimal)):
        return str(v)
    if isinstance(v, str):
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
            sql += " DEFAULT " + _literal(d)
    if not f.null and not f.primary_key:
        sql += " NOT NULL"
    if isinstance(f, ForeignKey):
        t = f.target._meta
        sql += " REFERENCES %s (%s)" % (dia.quote(t.table), dia.quote(t.pk.column))
        if f.on_delete != "NO ACTION" and not (dia.name == "oracle" and f.on_delete == "RESTRICT"):
            sql += " ON DELETE " + f.on_delete
    return sql


def create_table_sql(model, dia, table=None):
    meta = model._meta
    parts = [_column_def(dia, f) for f in meta.fields]
    for group in meta.unique_together:
        parts.append("UNIQUE (%s)" % ", ".join(dia.quote(meta.by_name[n].column) for n in group))
    stmts = ["CREATE TABLE %s (%s)" % (dia.quote(table or meta.table), ", ".join(parts))]
    if table is None:  # (a table rebuild adds its indexes after the rename)
        for f in meta.fields:
            if (f.index or isinstance(f, ForeignKey)) and not f.unique and not f.primary_key:
                stmts.append(_index_sql(dia, meta, f))
    return stmts


def _index_sql(dia, meta, f):
    name = ("ix_%s_%s" % (meta.table, f.column))[:30]  # Oracle < 12.2 limits identifiers to 30 chars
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
    plan = []
    for m in _ordered(_with_links(models)):
        meta = m._meta
        existing = {c.lower() for c in table_columns(db, meta.table)}
        if not existing:
            plan += create_table_sql(m, dia)
            continue
        for f in meta.fields:
            if f.column.lower() in existing:
                continue
            if not f.null and not (f.has_default() and not callable(f.default) and f.default is not None):
                raise ValueError("%s.%s: a new NOT NULL column on an existing table needs a constant default "
                                 "(or null=True)" % (m.__name__, f.name))
            add = "ADD" if dia.name in ("mssql", "oracle") else "ADD COLUMN"
            plan.append("ALTER TABLE %s %s %s" % (dia.quote(meta.table), add, _column_def(dia, f, for_add=True)))
            if (f.index or isinstance(f, ForeignKey)) and not f.unique:
                plan.append(_index_sql(dia, meta, f))
    if not dry_run:
        with db.transaction() if dia.name in ("postgresql", "sqlite", "mssql") else contextlib.nullcontext():
            for stmt in plan:  # Postgres, SQLite and SQL Server run DDL inside the transaction: all or nothing
                db._execute(stmt)
    return plan


def drop_tables(models, db=None):
    """DROP the given tables (dependents first). Destroys data: meant for tests."""
    models = list(models)
    db = _db(db, models[0] if models else None)  # (else the database the models are bound to)
    for m in reversed(_ordered(_with_links(models))):
        cols = table_columns(db, m._meta.table)
        if cols:
            db._execute("DROP TABLE %s" % db.dialect.quote(m._meta.table))


def diff(models, db=None):
    """compare models with the database -> {"missing_tables": [...], "missing_columns": {table: [...]},
    "extra_columns": {table: [...]}}. Extra columns are only reported: nothing is dropped automatically."""
    models = list(models)
    db = _db(db, models[0] if models else None)  # (else the database the models are bound to)
    out = {"missing_tables": [], "missing_columns": {}, "extra_columns": {}}
    for m in _ordered(_with_links(models)):
        meta = m._meta
        have = {c.lower(): c for c in table_columns(db, meta.table)}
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
    return out


# =====================================================================================================
# migration files, written from the difference between the models and the database
# =====================================================================================================
def _drop_column_sql(dia, table, column):
    out = []
    ix = dia.quote(("ix_%s_%s" % (table, column))[:30])
    if dia.name == "sqlite":  # SQLite refuses to drop an indexed column
        out.append("DROP INDEX IF EXISTS %s" % ix)
    elif dia.name == "mssql":
        out.append("DROP INDEX IF EXISTS %s ON %s" % (ix, dia.quote(table)))
    return out + ["ALTER TABLE %s DROP COLUMN %s" % (dia.quote(table), dia.quote(column))]


def _fn(name, lines):
    return "def %s(db):\n%s" % (name, "".join("    %s\n" % x for x in lines))


def make_migration(models, name=None, db=None, dry_run=False):
    """compare the models with the database (by default the one they are bound to) and write the next file
    in its migrations folder: up(db) closes the difference, down(db) undoes it. Both are plain SQL for that
    database's engine, to read and edit. Returns the new file's path (with dry_run its text, and nothing is
    written), or None when the models and the database agree.
    The database must have every migration file applied. Found: new tables, new columns and their indexes,
    columns the models no longer have. Not found, write these by hand (migrations.new): a rename (it shows
    up as a drop and an add), a change of type, nullability or index, a table whose model is gone."""
    models = list(models)
    db = _db(db, models[0] if models else None)
    dia = db.dialect
    from ..migrations import _write, status
    st = status(db)
    if st["pending"]:
        raise ValueError("apply the pending migrations first (%s): the models are compared with the database"
                         % ", ".join(st["pending"]))
    d = diff(models, db)
    up = migrate(models, db, dry_run=True)
    down = []
    for t, cols in d["extra_columns"].items():
        for c in cols:
            up += _drop_column_sql(dia, t, c)
            down.insert(0, 'raise NotImplementedError("add %s.%s back by hand: its definition is not known")' % (t, c))
    todo = len(down)
    for t, cols in d["missing_columns"].items():
        for c in cols:
            down += _drop_column_sql(dia, t, c)
    down += ["DROP TABLE %s" % dia.quote(t) for t in reversed(d["missing_tables"])]
    if not up:
        return None
    name = name or ("auto" if st["applied"] else "initial")
    text = '"""%s"""\n\n\n%s\n\n%s' % (
        name.replace('"', "'"), _fn("up", ["db.execute(%r)" % x for x in up]),
        _fn("down", down[:todo] + ["db.execute(%r)" % x for x in down[todo:]]))
    return _write(db.migrations, name, text, dry_run)
