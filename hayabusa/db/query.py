"""Query: the rows of a model or of a table, under construction, and the calls that read or write them"""
from __future__ import annotations

import datetime as _dt
import re
import typing
from typing import Any, Iterator

from .dialects import _UTC
from .errors import Conflict, MultipleFound, NotFound, ValidationError
from .expr import _ON, _REF, Bin, Cmp, Col, Func, Ident, Node, Order, _agg_conv, _Compiler, _count, _is_agg, _name, _reach, _ref
from .expr import _col
from .model import AutoField, DateTime, ForeignKey, Model, _converters, _hydrate, _insert
from .pool import _db, _dicts

_JOINED = re.compile(r"\bt[1-9][0-9]*\.").search  # a column of a joined table in compiled SQL (aliases t1, t2, ...)


def _order_key(order):
    """a hashable key for an ordering, or None when it is not plain columns"""
    out = []
    for k in order:
        desc = isinstance(k, Order)
        col = k.item if desc else k
        if type(col) is not Col:
            return None
        out.append((col._parts, desc and k.descending))
    return tuple(out)


T = typing.TypeVar("T")   # what a row is: an instance of the model, or a dict


_JOINS = frozenset({"JOIN", "INNER JOIN", "LEFT JOIN", "LEFT OUTER JOIN"})

class Query(typing.Generic[T]):
    """the rows of a model (Book.where(...)) or of a table (db.table("books")), under construction. where(),
    order(), limit() and the like each return a new Query, so a half-built one can be reused. Nothing reaches
    the database until a call that asks for rows (all, first, one, scalar, count, exists, or a for loop) or a
    write (update, delete, insert, upsert). A model query gives model instances, and dicts after select();
    a table query gives dicts."""
    _where = _having = _order = _joins = _group = _include = ()
    _select = None      # (columns, named columns) once select() was called
    _limit = None
    _offset = 0
    _distinct = _every = _lazy = False
    _cache = None       # rows loaded ahead by include(), for author.books
    _related = None     # (foreign key, parent) of author.books: create() fills the key in

    def __init__(self, model=None, db=None, table=None):
        self.model, self._dbobj, self._table = model, db, table

    @property
    def db(self):
        return _db(self._dbobj, self.model)

    def _clone(self, **kw):
        q = type(self).__new__(type(self))
        q.__dict__.update(self.__dict__)
        q._cache = None
        q.__dict__.update(kw)
        return q

    def __bool__(self):
        raise TypeError("a query has no truth value: ask .exists(), or load the rows with .all()")

    def __getitem__(self, name):
        """books["price"]: a column of a table query, for conditions: books.where(books["price"] < 20)"""
        if self.model is not None:
            raise TypeError("a model's columns are on the model: %s.%s" % (self.model.__name__, name))
        m = _REF.fullmatch(self._table)
        return Ident("%s.%s" % (m.group(2) or m.group(1), name))

    def _c(self, name):
        return Ident(name) if self.model is None else _col(self.model, name)

    # -- building -------------------------------------------------------------------
    def using(self, db: Database) -> Query[T]:
        """run on this database instead of the one the model is bound to"""
        return self._clone(_dbobj=db)

    def where(self, *conds: Any, **equal: Any) -> Query[T]:
        """where(Book.price < 20, Book.author.name.contains("ann")): every condition must hold. name=value is
        short for an equality: where(author=ann, active=True). Conditions combine with | & ~."""
        for x in conds:
            if not isinstance(x, Node):
                raise TypeError("where() takes conditions such as Book.price < 20, and name=value pairs: got %r" % (x,))
        if equal:
            conds += tuple(Cmp("=", self._c(k), v) for k, v in equal.items())
        return self._clone(_where=self._where + conds) if conds else self

    def all_rows(self) -> Query[T]:
        """say that the next update() or delete() means every row: Book.where().all_rows().delete()"""
        return self._clone(_every=True)

    def order(self, *keys: Any) -> Query[T]:
        """order(Book.title, -Book.price); a name of select() also works: order("-n")"""
        return self._clone(_order=keys)

    def limit(self, n: int) -> Query[T]:
        if int(n) < 0:  # SQLite reads LIMIT -1 as no limit: a delete() guarded by limit() would hit every row
            raise ValueError("limit must be 0 or more, not %r" % n)
        return self._clone(_limit=int(n))

    def _upto(self, n):
        """limit(n), but never above a limit already set: first() after limit(0) is None"""
        return self._clone(_limit=n if self._limit is None else min(self._limit, n))

    def offset(self, n: int) -> Query[T]:
        if int(n) < 0:
            raise ValueError("offset must be 0 or more, not %r" % n)
        return self._clone(_offset=int(n))

    def distinct(self) -> Query[T]:
        return self._clone(_distinct=True)

    def select(self, *columns: Any, **named: Any) -> Query[dict[str, Any]]:
        """choose the columns: rows then come back as dicts. select(Book.title, author=Book.author.name).
        With an aggregate the rest groups the rows: select(Book.author.name, n=fn.count(), top=fn.max(Book.price))."""
        for x in columns:
            if isinstance(x, (Func, Bin)):
                raise TypeError("give the %s a name: select(name=...)" % ("function" if isinstance(x, Func) else "expression"))
        if self.model is not None and not columns and not named:  # select(): every column of the model
            columns = tuple(f.col for f in self.model._meta.fields)
        return self._clone(_select=(columns, named))

    def group(self, *columns: Any) -> Query[T]:
        """GROUP BY these, when it is not simply the columns of select() that are not aggregates"""
        return self._clone(_group=self._group + columns)

    def having(self, *conds: Any) -> Query[T]:
        """conditions on the groups: having(fn.count() > 1)"""
        return self._clone(_having=self._having + conds)

    def join(self, table: str | Query[Any], on: Any, how: str = "JOIN") -> Query[T]:
        """a table query joins by name: db.table("books b").join("authors a", on="a.id = b.author_id").
        on is "left = right" between two columns, or any condition."""
        if self.model is not None:
            raise TypeError("a model query joins along its relations by itself: %s.<relation>.<column>" % self.model.__name__)
        if isinstance(table, Query):
            table = table._table
        if how.upper() not in _JOINS:  # put into the SQL as it is
            raise ValueError("how must be one of %s" % ", ".join(sorted(_JOINS)))
        return self._clone(_joins=self._joins + ((how.upper(), table, on),))

    def left_join(self, table: str | Query[Any], on: Any) -> Query[T]:
        return self.join(table, on, "LEFT JOIN")

    def lazy(self) -> Query[T]:
        """let the rows of this query load a related row when it is first read (book.author): one query each,
        which is fine for one row and slow in a loop over many"""
        return self._clone(_lazy=True)

    def include(self, *relations: Any) -> Query[T]:
        """load related rows with the query: include(Book.author) joins the author in; include(Author.books)
        and include(Book.tags) load them with one more query. book.author and author.books then cost nothing."""
        out = []
        for r in relations:
            if type(r) is not Col or r._model is not self.model or _reach(r._model, r._parts) is None:
                raise TypeError("include() takes relations of %s, not %r" % (
                    self.model.__name__ if self.model else "a model", r))
            out.append(r._parts)
        return self._clone(_include=self._include + tuple(out))

    # -- SQL ----------------------------------------------------------------------------
    def _included(self):
        """-> (foreign-key paths to join in, to-many relations to load after)"""
        joined, after = [], []
        for parts in self._include:
            model = self.model
            for name in parts:
                f = model._meta.by_name.get(name)
                if not isinstance(f, ForeignKey):
                    break
                model = f.target
            else:
                joined.append(parts)
                continue
            if len(parts) != 1:
                raise ValueError("include(%s): a to-many relation is loaded one step from the model" % ".".join(parts))
            after.append(parts[0])
        return joined, after

    def _model_columns(self, comp):
        meta = self.model._meta
        key = (self.model, comp.base)  # by model, not table: a table frozen in a migration has other columns
        cols = comp.dia._qc.get(key)
        if cols is None:
            cols = comp.dia._qc[key] = [comp.col(comp.base, f) for f in meta.fields]
        cols = list(cols)
        for parts in self._included()[0]:
            for i in range(len(parts)):
                alias, m = comp.join(parts[:i + 1])
                cols += [comp.col(alias, tf) for tf in m._meta.fields]
        return cols

    def _item(self, comp, x):
        """a select/group/order entry that is a name -> its node, or None for a table's "b.title AS t" """
        if not isinstance(x, str):
            return x
        return _col(self.model, x) if self.model is not None else None

    def _selected(self, comp):
        """-> (column SQL, a converter or None per column, the entries to group by when there is an aggregate)"""
        dia = comp.dia
        columns, named = self._select
        cols, convs, plain, agg = [], [], [], False
        for x in columns:
            node = self._item(comp, x)
            if node is None:
                cols.append(_ref(dia, x, True))
                name = _REF.fullmatch(x).group(1)
                f = comp.names.get(name.rpartition(".")[2])
                convs.append(f and f.to_python)
                plain.append(name)
            elif type(node) is Col:
                sql, f = comp.resolve(node)
                cols.append(sql if f.attr == f.column else "%s %s" % (sql, dia.quote(f.attr)))
                convs.append(f.to_python)
                plain.append(node)
            else:
                cols.append(comp.sql(node))
                convs.append(None)
                plain.append(node)
        for name, x in named.items():
            if not isinstance(x, Node):
                raise TypeError("select(%s=...) takes a column, a function or sql(...), not %r" % (name, x))
            cols.append("%s %s" % (comp.sql(x), _name(dia, name)))
            if _is_agg(x):
                agg = True
                convs.append(_agg_conv(x, comp))
            else:
                convs.append(comp.resolve(x)[1].to_python if type(x) is Col else None)
                plain.append(x)
        return cols or ["*"], convs, plain if agg else ()

    def _expr(self, comp, x):
        """the SQL of a group or order entry"""
        if isinstance(x, str):
            desc = x.startswith("-")
            name = x[1:] if desc else x
            if self._select is not None and name in self._select[1]:
                out = _name(comp.dia, name)
            elif self.model is not None:
                out = comp.resolve(_col(self.model, name))[0]
            else:
                out = _ref(comp.dia, name)
            return out + (" DESC" if desc else "")
        return comp.sql(x)

    def _from(self, comp):
        dia = comp.dia
        if self.model is not None:
            return "%s %s" % (dia.quote(self.model._meta.table), comp.base)
        out = _ref(dia, self._table, True)
        for how, table, on in self._joins:
            if isinstance(on, str):
                m = _ON.fullmatch(on)
                if m is None:
                    raise ValueError('join on=%r: write "left = right" with two column names, or pass a condition' % on)
                cond = "%s = %s" % (_ref(dia, m.group(1)), _ref(dia, m.group(2)))
            else:
                cond = comp.cond(on)
            out += " %s %s ON %s" % (how, _ref(dia, table, True), cond)
        return out

    def _compile(self, comp, what=None, limit=True):
        """-> (the SELECT, a converter per column or None). what replaces the columns (count, keys).
        limit=False leaves out LIMIT and OFFSET (Query._fetch adds them, so its cached SQL fits every page)."""
        dia = comp.dia
        convs, plain = None, ()
        if what is not None:
            cols = what
        elif self._select is not None:
            cols, convs, plain = self._selected(comp)
        else:
            cols = self._model_columns(comp) if self.model is not None else ["*"]
        frm = self._from(comp)  # everything below is compiled in the order it stands in the SQL: so do the parameters
        where = comp.where(self._where)
        group = [self._expr(comp, g) for g in (self._group or plain)]
        having = comp.where(self._having)
        order = [self._expr(comp, k) for k in self._order]
        # a condition through a to-many relation joins one row per match: a model query still gives each row once.
        # Not when it is ordered by a joined table's column (alias t1, t2, ...): PostgreSQL refuses that with DISTINCT
        distinct = self._distinct or (comp.multi and what is None and self._select is None and self.model is not None
                                      and not any(_JOINED(o) for o in order))
        sql = "SELECT %s%s FROM %s" % ("DISTINCT " if distinct else "", ", ".join(cols), frm)
        if comp.join_sql:
            sql += " " + " ".join(comp.join_sql)
        if where:
            sql += " WHERE " + where
        if group:
            sql += " GROUP BY " + ", ".join(group)
        if having:
            sql += " HAVING " + having
        if order:
            sql += " ORDER BY " + ", ".join(order)
        return (dia.limit(sql, self._limit, self._offset, bool(order)) if limit else sql), convs

    def _comp(self):
        """the compiler for this query. A table query learns its column types from the models bound on its tables,
        so values go in and come back as those models' would."""
        if self.model is not None:
            return _Compiler(self.model, self.db)
        comp = _Compiler(None, self.db, None)
        by_table = {m._meta.table: m for m in comp.db.models}
        seen = set()
        for t in [self._table] + [t for _, t, _ in self._joins]:
            m = by_table.get(_REF.fullmatch(t).group(1)) if isinstance(t, str) and _REF.fullmatch(t) else None
            for f in m._meta.fields if m is not None else ():
                if f.column in seen:  # two tables of the join have it: no telling which one a bare name means
                    comp.names.pop(f.column, None)
                else:
                    seen.add(f.column)
                    comp.names[f.column] = f
        return comp

    def sql(self) -> tuple[str, list[Any]]:
        """-> (SQL, params) this query would run, for debugging and tests"""
        comp = self._comp()
        return self._compile(comp)[0], comp.params

    def _plain(self):
        """a query without select(), group() or joins by name: one whose rows are the table's own"""
        return self._select is None and not self._group and not self._having and not self._joins

    # -- reading ------------------------------------------------------------------------
    def _rows(self):
        """run a query whose rows are dicts -> (column names, rows as lists, converted)"""
        db = self.db
        comp = self._comp()
        sql, convs = self._compile(comp)
        res = db._execute(sql, comp.params)
        if convs is None:  # a table query without select(): the types of a model on that table, where there is one
            convs = [f and f.to_python for f in map(comp.names.get, res.columns)]
        if any(convs):
            for r in res.rows:
                for i, c in enumerate(convs):
                    if c is not None and (r[i] is not None or c is _count):
                        r[i] = c(r[i])
        return res

    def all(self) -> list[T]:
        """-> every row, as a list"""
        if self._cache is not None:
            return list(self._cache)
        if self.model is None or self._select is not None:
            return _dicts(self._rows())
        if not self._plain():
            raise TypeError("group() and having() need select(): say which columns the groups give")
        return self._fetch()

    def __iter__(self) -> Iterator[T]:
        return iter(self.all())

    def _fetch(self):
        db = self.db
        dia = db.dialect
        model = self.model
        joined, after = self._included()
        # Queries of one shape (same conditions and order; only the compared values and the page differ) share
        # their SQL. LIMIT and OFFSET are added per query: in the key, every page was a shape of its own.
        leaves = []
        key = tuple(x._key(leaves) for x in self._where)
        okey = _order_key(self._order)
        hit = None
        if None not in key and okey is not None:
            key = (model, key, okey, self._distinct, tuple(joined))
            hit = dia._sql.get(key)
        else:
            key = None
        page = (self._limit, self._offset)
        if hit:
            sql, fields, pages = hit
            full = pages.get(page)
            if full is None:  # the same string each time a page repeats: the driver's statement cache finds it faster
                if len(pages) >= 64:  # shortcut: forget the pages rather than track recency
                    pages.clear()
                full = pages[page] = dia.limit(sql, self._limit, self._offset, bool(self._order))
            res = db._execute(full, [dia.to_db(f, x.rhs) for f, x in zip(fields, leaves)])
        else:
            comp = _Compiler(model, db)
            sql, _ = self._compile(comp, limit=False)
            full = dia.limit(sql, self._limit, self._offset, bool(self._order))
            if key is not None:
                if len(dia._sql) >= 512:  # shortcut: forget every shape rather than track recency
                    dia._sql.clear()
                dia._sql[key] = (sql, [comp.resolve(x.lhs)[1] for x in leaves], {page: full})
            res = db._execute(full, comp.params)
        meta = model._meta
        attrs = meta.attrs
        convs = _converters(meta, dia)
        if not joined:  # the common case: nothing per row but the object itself
            out = [_hydrate(model, db, attrs, r, convs) for r in res.rows]
        else:
            out = []
            n = len(attrs)
            for r in res.rows:
                obj = _hydrate(model, db, attrs, r, convs)
                off = n
                for parts in joined:  # nested objects from the joined columns
                    parent, m = obj, model
                    for name in parts:
                        f = m._meta.by_name[name]
                        m = f.target
                        tm = m._meta
                        k = len(tm.fields)
                        chunk = r[off:off + k]
                        off += k
                        if parent is not None:
                            child = None if chunk[0] is None else _hydrate(m, db, tm.attrs, chunk, _converters(tm, dia))
                            parent.__dict__.setdefault("_cache", {})[f.name] = child
                            parent = child
                out.append(obj)
        if after and out:
            self._load_many(out, after)
        if self._lazy:
            for o in out:
                o.__dict__["_lazy"] = True
        return out

    def _load_many(self, objs, names):
        meta = self.model._meta
        for name in names:
            groups = {o.pk: [] for o in objs}
            keys = list(groups)
            for i in range(0, len(keys), 1000):  # (bounded parameter lists: SQLite takes 32766)
                part = keys[i:i + 1000]
                if name in meta.reverse:  # one query for all children
                    rf = meta.reverse[name]
                    for child in Query(rf.model, self._dbobj).where(rf.col.in_(part)).order(rf.model._meta.pk.col):
                        groups[child.__dict__[rf.attr]].append(child)
                else:  # many-to-many: one query through the link table
                    m = meta.m2m.get(name) or meta.m2m_reverse[name]
                    th = m.through
                    near, far = (m.src, m.dst) if name in meta.m2m else (m.dst, m.src)
                    for link in Query(th, self._dbobj).where(near.col.in_(part)).include(far.col).order(th._meta.pk.col):
                        groups[link.__dict__[near.attr]].append(link.__dict__["_cache"][far.name])
            for o in objs:
                o.__dict__.setdefault("_prefetch", {})[name] = groups[o.pk]

    def first(self) -> T | None:
        """-> the first row, or None when there is none. A model query without order() goes by primary key."""
        if self._cache is not None:
            return self._cache[0] if self._cache else None
        q = self
        if self.model is not None and not self._order and self._plain():
            q = self.order(self.model._meta.pk.col)
        rows = q._upto(1).all()
        return rows[0] if rows else None

    def one(self) -> T:
        """-> the only row. No row raises NotFound, more than one MultipleFound."""
        rows = self._upto(2).all()
        if len(rows) == 1:
            return rows[0]
        what = self.model.__name__ if self.model is not None else "row"
        if rows:
            raise getattr(self.model, "MultipleFound", MultipleFound)("more than one %s matches" % what)
        raise getattr(self.model, "NotFound", NotFound)("no %s matches" % what)

    def get(self, *conds: Any, **equal: Any) -> T:
        """Book.get(7): the row with this primary key. Book.get(email=e) or Book.get(Book.email == e): the only
        row that matches. No row raises NotFound, more than one MultipleFound."""
        if len(conds) == 1 and not isinstance(conds[0], Node):
            if self.model is None:
                raise TypeError("a table query does not know its key: get(id=...)")
            conds = (Cmp("=", self.model._meta.pk.col, conds[0]),)
        return self.where(*conds, **equal).one()

    def scalar(self) -> Any:
        """-> the first column of the first row, or None when there is no row: select(n=fn.count()).scalar()"""
        if self.model is not None and self._select is None:
            raise TypeError("scalar() needs select(): say which column")
        rows = self._upto(1)._rows().rows
        return rows[0][0] if rows else None

    def count(self) -> int:
        """-> how many rows the query gives"""
        if self._cache is not None:
            return len(self._cache)
        db = self.db
        comp = self._comp()
        if not self._plain() or self._limit is not None or self._offset or self._distinct:
            q = self._clone(_include=())
            if self._limit is None and not self._offset:
                q._order = ()
            inner = q._compile(comp, ["1 AS one"] if self._select is None and not self._distinct else None)[0]
            return int(db._execute("SELECT COUNT(*) FROM (%s) sub" % inner, comp.params).rows[0][0])
        where = comp.where(self._where)
        what = "COUNT(*)"
        if comp.multi:  # joined to a "many" side: count each row of this model once
            what = "COUNT(DISTINCT %s)" % comp.col(comp.base, self.model._meta.pk)
        sql = "SELECT %s FROM %s" % (what, self._from(comp))
        if comp.join_sql:
            sql += " " + " ".join(comp.join_sql)
        if where:
            sql += " WHERE " + where
        return int(db._execute(sql, comp.params).rows[0][0])

    def exists(self) -> bool:
        """-> whether the query gives at least one row"""
        if self._cache is not None:
            return bool(self._cache)
        if not self._plain():
            return bool(self._upto(1)._rows().rows)
        comp = self._comp()
        sql, _ = self._upto(1)._clone(_order=(), _include=())._compile(comp, ["1"])
        return bool(self.db._execute(sql, comp.params).rows)

    # -- writing ------------------------------------------------------------------------
    def create(self, **values: Any) -> T:
        """insert one row -> the saved instance: Book.create(title="Go", author=ann)"""
        self._needs_model("create")
        if self._related:
            f, parent = self._related
            values.setdefault(f.name, parent)
        return self.model(**values).save(self._dbobj)

    def insert(self, *rows: Any, **row: Any) -> Any:
        """insert rows, in one transaction. A model takes instances or dicts and returns the saved instances,
        their keys filled in: Book.insert(Book(title="a"), {"title": "b"}). A table takes dicts or name=value
        and returns the number of rows written: db.table("tags").insert({"name": "a"}, {"name": "b"})."""
        rows += (row,) if row else ()
        if not rows:
            raise ValueError("insert: no rows")
        db = self.db
        if self.model is not None:
            objs = [self.model(**r) if isinstance(r, dict) else r for r in rows]
            for o in objs:
                if type(o) is not self.model:
                    raise TypeError("insert() takes %s instances or dicts, not %r" % (self.model.__name__, o))
                o._fill_auto()
                o.full_clean()
            before = [dict(o.__dict__) for o in objs]
            try:
                with db.transaction():
                    _insert(db, self.model._meta, objs)
            except BaseException:  # rolled back: the objects must not keep keys of rows that do not exist
                for o, d in zip(objs, before):
                    o.__dict__.clear()
                    o.__dict__.update(d)
                raise
            return objs
        dia = db.dialect
        table = _ref(dia, self._table)
        stmts = []
        for r in rows:
            if not r:
                raise ValueError("insert: an empty row")
            cols = [_name(dia, c) for c in r]
            ph = [dia.param(i + 1) for i in range(len(cols))]
            stmts.append(("INSERT INTO %s (%s) VALUES (%s)" % (table, ", ".join(cols), ", ".join(ph)), self._stored(r)))
        if len(stmts) == 1:
            return db._execute(*stmts[0]).rowcount
        with db.transaction():
            return sum(db._execute(*s).rowcount for s in stmts)

    def upsert(self, values: dict[str, Any], /, *, conflict: typing.Sequence[Any], update: typing.Sequence[Any] | None = None) -> Any:
        """one statement: insert the row, or update the row that is already there. conflict names the columns
        of a unique key that decide "already there"; update names the columns a match changes (default: those
        given, except the conflict columns; () changes none). A model checks that the conflict columns are a
        unique key of it: the primary key, a unique column, or a __unique_together__ group.
        Author.upsert({"email": e, "name": n}, conflict=[Author.email]) -> the row as it is now.
        db.table("tags").upsert({"name": "a"}, conflict=["name"]) -> the number of rows written."""
        db = self.db
        dia = db.dialect
        q = dia.quote
        if not conflict:
            raise ValueError("upsert: conflict= names at least one column")
        if self.model is None:
            upd = [c for c in values if c not in conflict] if update is None else update
            cols = [_name(dia, c) for c in values]
            return db._execute(dia.upsert(_ref(dia, self._table), cols, [dia.param(i + 1) for i in range(len(cols))],
                                          [_name(dia, c) for c in conflict], [_name(dia, c) for c in upd]),
                               self._stored(values)).rowcount
        model = self.model
        meta = model._meta
        on = [self._field(c) for c in conflict]
        key = {f.attr for f in on}
        if not (key == {meta.pk.attr} or len(on) == 1 and on[0].unique
                or any(key == {meta.by_name[n].attr for n in g} for g in meta.unique_together)):
            raise ValueError("upsert: %s has no unique key on (%s): the database could not tell which row is "
                             "already there" % (model.__name__, ", ".join(f.name for f in on)))
        obj = model(**values)
        obj._fill_auto()
        obj.full_clean()
        if update is None:
            given = {meta.by_name[k].attr for k in values}
            upd = [f for f in meta.fields if not f.primary_key and not any(f is o for o in on)
                   and (f.attr in given or (isinstance(f, DateTime) and f.auto_now))]
        else:
            upd = [self._field(c) for c in update]
        d = obj.__dict__
        fields = [f for f in meta.fields if not (isinstance(f, AutoField) and d.get(f.attr) is None)]
        sql = dia.upsert(q(meta.table), [q(f.column) for f in fields], [dia.param(i + 1) for i in range(len(fields))],
                         [q(f.column) for f in on], [q(f.column) for f in upd])
        db._execute(sql, [dia.to_db(f, d.get(f.attr)) for f in fields])
        # read it back: only this is the same on every database (RETURNING and lastrowid differ)
        return Query(model, self._dbobj).where(*(Cmp("=", f.col, d[f.attr]) for f in on)).one()

    def _stored(self, row):
        """a table row's values, each as its column stores it"""
        names, dia = self._comp().names, self.db.dialect
        return [dia.to_db(names[k], v) if k in names and not isinstance(v, Model) else v.pk if isinstance(v, Model) else v
                for k, v in row.items()]

    def _needs_model(self, what):
        if self.model is None:
            raise TypeError("%s() is for model queries" % what)

    def _field(self, c):
        """a column of this model, given as Book.title or "title" -> its field"""
        meta = self.model._meta
        if type(c) is Col and c._model is self.model and len(c._parts) == 1:
            c = c._parts[0]
        f = meta.by_name.get(c) if isinstance(c, str) else None
        if f is None:
            raise ValueError("%r is not a column of %s" % (c, self.model.__name__))
        return f

    def _guard(self, what):
        if not self._where and self._limit is None and not self._every:
            raise ValueError("%s() without a condition would change every row: add where(...), or say so with "
                             ".all_rows().%s()" % (what, what))
        if self.model is None and not (self._plain() and self._limit is None and not self._offset):
            raise TypeError("%s() on a table query takes where() only" % what)

    def _pk_subquery(self, comp):
        """SELECT pk FROM (SELECT t0.pk ... WHERE ...) sub -- the double wrap keeps MySQL happy"""
        meta = self.model._meta
        paged = self._limit is not None or self._offset
        q = self._clone(_include=(), _order=self._order if paged else (), _distinct=self._distinct and paged)
        if (q._distinct or q._group or q._having) and not comp.dia.locks_groups:
            # one level deeper: the rows it picks are locked, and their where() conditions checked, around it
            q = Query(self.model, self._dbobj).where(*self._where, meta.pk.col.in_(q.select(meta.pk.col)))
        inner = q._compile(comp, [comp.col(comp.base, meta.pk)])[0] + comp.dia.lock_rows
        return "SELECT %s FROM (%s) sub" % (comp.dia.quote(meta.pk.column), inner)

    def _update_values(self, values):
        db = self.db
        dia = db.dialect
        meta = self.model._meta
        sets_comp = _Compiler(self.model, db, alias=None)
        sets = ["%s = %s" % (dia.quote(f.column), sets_comp.value(v, f)) for f, v in values.items()]
        if not sets:
            return 0
        comp = _Compiler(self.model, db)
        comp.params = sets_comp.params  # placeholders continue numbering after the SET values
        sql = "UPDATE %s SET %s WHERE %s IN (%s)" % (dia.quote(meta.table), ", ".join(sets),
                                                     dia.quote(meta.pk.column), self._pk_subquery(comp))
        return db._execute(sql, comp.params).rowcount

    def update(self, values: dict[str, Any] | None = None, /, **more: Any) -> int:
        """change the rows the query matches -> how many. Values may compute from columns:
        Book.where(author=ann).update(price=Book.price * 2). The query needs a condition, or all_rows()."""
        self._guard("update")
        values = dict(values or {}, **more)
        if not values:
            raise ValueError("update: nothing to set")
        if self.model is None:
            comp = self._comp()
            dia = comp.dia
            sets = ", ".join("%s = %s" % (_name(dia, k), comp.value(v, comp.names.get(k))) for k, v in values.items())
            sql = "UPDATE %s SET %s" % (_ref(dia, self._table), sets)
            where = comp.where(self._where)
            return self.db._execute(sql + (" WHERE " + where if where else ""), comp.params).rowcount
        meta = self.model._meta
        out = {}
        for k, v in values.items():
            f = meta.by_name.get(k)
            if f is None or f.primary_key:
                raise ValueError("cannot update %r on %s" % (k, self.model.__name__))
            if not isinstance(v, Node):
                if isinstance(v, Model) and isinstance(f, ForeignKey):
                    v = v.pk
                if v is None:
                    if not f.null:
                        raise ValidationError({f.name: "is required"})
                else:
                    try:
                        v = f.clean(v)
                    except ValueError as e:
                        raise ValidationError({f.name: str(e)}) from None
            out[f] = v
        for f in meta.fields:
            if isinstance(f, DateTime) and f.auto_now and f not in out:
                now = _dt.datetime.now(_UTC)
                out[f] = now if f.tz else now.replace(tzinfo=None)
        return self._update_values(out)

    def delete(self) -> int:
        """delete the rows the query matches -> how many (the database's foreign keys handle cascades).
        The query needs a condition, or all_rows()."""
        self._guard("delete")
        db = self.db
        dia = db.dialect
        if self.model is None:
            comp = self._comp()
            where = comp.where(self._where)
            return db._execute("DELETE FROM %s%s" % (_ref(dia, self._table), " WHERE " + where if where else ""),
                               comp.params).rowcount
        meta = self.model._meta
        comp = _Compiler(self.model, db)
        sql = "DELETE FROM %s WHERE %s IN (%s)" % (dia.quote(meta.table), dia.quote(meta.pk.column),
                                                   self._pk_subquery(comp))
        return db._execute(sql, comp.params).rowcount


class M2MQuery(Query[T]):
    """book.tags / tag.books: a Query plus the links themselves: add, remove, set, clear"""
    _link = None

    def _ids(self, objs):
        out = []
        for o in objs:
            if isinstance(o, Model):
                if o.pk is None:
                    raise ValueError("save %r before linking it" % o)
                out.append(o.pk)
            else:
                out.append(o)
        return out

    def _ends(self):
        m, forward, obj = self._link
        th = m.through
        near, far = (m.src, m.dst) if forward else (m.dst, m.src)
        return th, near, far, obj, Query(th, self._dbobj).where(near.col == obj.pk)

    def add(self, *objs: Any) -> None:
        th, near, far, obj, links = self._ends()
        ids = list(dict.fromkeys(self._ids(objs)))
        if not ids:
            return
        with self.db.transaction():
            have = {l.__dict__[far.attr] for l in links.where(far.col.in_(ids))}
            self._insert_links(th, near, far, obj, [i for i in ids if i not in have])
        obj.__dict__.get("_prefetch", {}).clear()

    def _insert_links(self, th, near, far, obj, ids):
        if not ids:
            return
        try:
            with self.db.transaction():  # a savepoint: on PostgreSQL a failed INSERT would end the whole block
                _insert(self.db, th._meta, [th(**{near.attr: obj.pk, far.attr: i}) for i in ids])
        except Conflict:  # another request linked some of them since we looked: insert only what is missing
            for i in ids:  # (a target that does not exist still raises Conflict here)
                Query(th, self._dbobj).upsert({near.attr: obj.pk, far.attr: i}, conflict=[near.attr, far.attr],
                                              update=())

    def remove(self, *objs: Any) -> None:
        th, near, far, obj, links = self._ends()
        ids = self._ids(objs)
        if ids:
            links.where(far.col.in_(ids)).delete()
        obj.__dict__.get("_prefetch", {}).clear()

    def clear(self) -> None:
        self._ends()[4].delete()
        self._link[2].__dict__.get("_prefetch", {}).clear()

    def set(self, objs: typing.Iterable[Any]) -> None:
        th, near, far, obj, links = self._ends()
        want = list(dict.fromkeys(self._ids(objs)))
        with self.db.transaction():
            have = {l.__dict__[far.attr] for l in links}
            gone = [i for i in have if i not in set(want)]
            if gone:
                links.where(far.col.in_(gone)).delete()
            self._insert_links(th, near, far, obj, [i for i in want if i not in have])
        obj.__dict__.get("_prefetch", {}).clear()

    def create(self, **values: Any) -> T:
        with self.db.transaction():
            o = self.model(**values).save(self._dbobj)
            self.add(o)
        return o


if typing.TYPE_CHECKING:
    from .pool import Database
