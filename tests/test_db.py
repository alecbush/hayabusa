"""Database and model tests. Runs the same suite against SQLite, PostgreSQL (local :5433) and, with
HAYABUSA_TEST_MYSQL set, MySQL; checks the SQL generated for MySQL either way.   python3 test_db.py"""
import contextlib
import datetime as dt
import decimal
import os
import tempfile
import time
import unittest
import uuid
from typing import Any

if __package__:
    from ._child import child_process
else:
    from _child import child_process

from hayabusa.db import (
    _applied, _AppliedMigration, _Compiler, AlterColumn, apply_migrations, AutoField, col, ColumnExists, Conflict,
    create_table_sql, CreateTables, Database, DbError, diff, downgrade, drop_tables, DropColumn, DropTable, fn,
    ident, Int, make_migration, many, migrate, Migration, Model, MultipleFound, MySQLDialect, Not,
    NotFound, NotLoaded, PostgresDialect, PreconditionFailed, Query, ref, RenameColumn, RenameTable,
    RunPython, RunSQL, sql, SQLCheck, SQLiteDialect, table, TableExists, Unavailable, upgrade, ValidationError,
)

UTC = dt.timezone.utc


def _pg_up():
    import socket
    try:
        socket.create_connection(("127.0.0.1", 5433), 0.5).close()
        return True
    except OSError:
        return False


PG_UP = _pg_up()  # tests/pg_setup.sh starts the Postgres these cases expect
needs_pg = unittest.skipUnless(PG_UP, "no Postgres on 127.0.0.1:5433 (run tests/pg_setup.sh)")
# MySQL, when its URL is given: HAYABUSA_TEST_MYSQL=mysql://...
OTHER = {k: os.environ.get("HAYABUSA_TEST_" + k.upper()) for k in ("mysql",)}


class Publisher(Model):
    name: str = col(max_length=100, unique=True)


class Author(Model):
    name: str = col(max_length=100)
    email: str = col(max_length=200, unique=True)
    publisher: Publisher | None = ref(backref="authors", on_delete="set null")
    joined: dt.datetime = col(auto_now_add=True)


class Label(Model):
    name: str = col(max_length=50, unique=True)


class Book(Model):
    title: str = col(max_length=200, index=True)
    labels: list[Label] = many(backref="books")
    price: decimal.Decimal = col(digits=10, places=2, default=0)
    author: Author = ref(backref="books", on_delete="cascade")
    published: dt.date | None
    active: bool = True
    tags: Any = col(default=list)
    isbn: uuid.UUID = col(default=uuid.uuid4)
    cover: bytes | None
    rating: float | None
    pages: int | None
    updated: dt.datetime = col(auto_now=True)
    blurb: str | None


class Gadget(Model):
    __table__ = "gadgets_test"
    name: str = col(max_length=50)


MODELS = [Publisher, Author, Label, Book]


# schema versions of one table, for the migration tests
class ParentV1(Model):
    __table__ = "mig_parents"
    title: str = col(max_length=20)
    qty: int | None = col(index=True)


class ChildV1(Model):
    __table__ = "mig_children"
    parent: ParentV1 = ref(backref="+")


class ParentV2(Model):
    __table__ = "mig_parents"
    label: str = col(max_length=20)
    qty: int | None = col(index=True)


class ParentV3(Model):
    __table__ = "mig_parents"
    label: str | None = col(max_length=100)
    qty: int | None = col(index=True)


class ParentV4(Model):
    __table__ = "mig_parents"
    label: str | None = col(max_length=100)


def bind_all(db):
    """bind every model these tests define to db (each suite runs on its own database)"""
    db.bind(*[m for name, m in list(Model._registry.items()) if not name.startswith("table:")])


MIG_TABLES = ["mig_kids", "mig_children", "mig_parents", "orm_migrations"]


# two versions of a lookup table and a table that references it, for the migration file tests
class StatusV1(Model):
    __table__ = "mf_statuses"
    code: str = col(max_length=10, primary_key=True)
    name: str = col(max_length=20)


class TicketV1(Model):
    __table__ = "mf_tickets"
    title: str = col(max_length=20)
    legacy: int | None
    status: StatusV1 = ref(backref="+", on_delete="restrict")


class StatusV2(Model):
    __table__ = "mf_statuses"
    code: str = col(max_length=10, primary_key=True)
    name: str = col(max_length=20)


class TicketV2(Model):
    __table__ = "mf_tickets"
    title: str | None = col(max_length=100)
    note: str | None = col(max_length=50, index=True)
    status: StatusV2 = ref(backref="+", on_delete="restrict")


class TicketV3(Model):
    __table__ = "mf_tickets"
    title: str | None = col(max_length=100)
    note: str | None = col(max_length=50, index=True)
    status: StatusV2 = ref(backref="+", on_delete="restrict")
    rank: int


PRE = table("mf_pre", {"id": AutoField(), "n": Int(null=True)})


class IxV1(Model):
    __table__ = "mf_ix"
    a: int | None
    b: str | None = col(max_length=10, index=True)
    name: str | None = col(max_length=10)


class IxV2(Model):
    __table__ = "mf_ix"
    a: int | None = col(big=True, index=True)        # type changed, index added
    b: str | None = col(max_length=10)               # index removed
    title: str | None = col(max_length=10)           # "name" renamed


# for the hardening tests
class RaceParent(Model):
    __table__ = "race_parents"
    name: str = col(max_length=20, index=True)


class RaceKid(Model):
    __table__ = "race_kids"
    parent: RaceParent = ref(backref="kids")


def _race_migrate(url, q, go):  # one server starting: its own process and connection
    db = Database(url)
    db.bind(RaceParent, RaceKid)
    go.wait()
    try:
        migrate([RaceParent, RaceKid], db)
        q.put("ok")
    except Exception as e:
        q.put("%s: %s" % (type(e).__name__, e))


class OrgMember(Model):
    __table__ = "org_members"
    name: str = col(max_length=20)


class OrganizationMembershipInvitation(Model):
    organization: OrgMember = ref(backref="invitations")
    inviter: OrgMember = ref(backref="sent_invitations")


def titles(rows):
    return sorted(b.title for b in rows)


class Suite:
    url = None

    @classmethod
    def setUpClass(cls):
        cls.db = Database(cls.url)
        bind_all(cls.db)
        drop_tables(MODELS + [Gadget], cls.db)
        migrate(MODELS, cls.db)

    @classmethod
    def tearDownClass(cls):
        drop_tables(MODELS + [Gadget], cls.db)
        cls.db.close()

    def setUp(self):
        bind_all(self.db)
        for m in (Book, Author, Publisher, Label):
            m.where().all_rows().delete()
        self.pub = Publisher.create(name="Acme")
        self.ann = Author.create(name="Ann", email="ann@x.io", publisher=self.pub)
        self.bob = Author.create(name="Bob", email="bob@x.io")
        self.b1 = Book.create(title="Go 100%", price=decimal.Decimal("12.50"), author=self.ann,
                              published=dt.date(2020, 1, 2), tags=["x"], rating=4.5, pages=100)
        self.b2 = Book.create(title="Rust_book", price=30, author=self.ann, active=False, pages=300)
        self.b3 = Book.create(title="Zig", price="7.99", author=self.bob)

    # -- hardening: each of these once did the wrong thing ---------------------------------------------
    def test_to_many_condition_gives_each_row_once(self):
        q = Author.where(Author.books.price > 10)  # Ann has two such books
        self.assertEqual([a.name for a in q], ["Ann"])
        self.assertEqual(q.one().name, "Ann")
        self.assertEqual([a.name for a in q.order("name").limit(1).offset(1)], [])

    def test_save_of_a_row_deleted_meanwhile(self):
        b = Book.get(self.b3.id)
        Book.where(id=b.id).delete()
        b.title = "gone"
        if self.db.dialect.name == "mysql":
            b.save()  # MySQL cannot tell "no such row" from "nothing changed"
        else:
            with self.assertRaises(Book.NotFound):
                b.save()

    def test_primary_key_of_a_saved_row_cannot_change(self):
        b = Book.get(self.b1.id)
        with self.assertRaises(AttributeError):
            b.id = self.b2.id  # save() would then overwrite the other row
        b.id = self.b1.id  # the same value is fine
        self.assertEqual(Book.get(self.b2.id).title, "Rust_book")

    def test_relations_of_an_unsaved_object_refuse(self):
        Book.where().all_rows().delete()
        with self.assertRaises(ValueError):
            Author(name="x", email="x@x.io").books.all()  # would be "author_id IS NULL": every orphan
        with self.assertRaises(ValueError):
            Book(title="nb", author=self.ann).labels.all()

    def test_negative_limit_and_offset_refuse(self):
        with self.assertRaises(ValueError):
            Book.where().limit(-1)
        with self.assertRaises(ValueError):
            Book.where().offset(-1)
        self.assertEqual(Book.where().count(), 3)

    def test_not_in_with_none(self):
        self.assertEqual(titles(Book.where(~Book.id.in_([self.b1.id, None]))), ["Rust_book", "Zig"])
        self.assertEqual(titles(Book.where(Book.pages.in_([100, None]))), ["Go 100%", "Zig"])
        self.assertEqual(titles(Book.where(~Book.pages.in_([None]))), ["Go 100%", "Rust_book"])

    def test_decimal_out_of_range_is_a_validation_error(self):
        for v in ("1e30", decimal.Decimal("1E+999999999"), "123456789.00"):
            with self.assertRaises(ValidationError):
                Book.create(title="x", price=v, author=self.ann)

    def test_cached_sql_still_checks_the_model_of_a_column(self):
        Book.where(Book.title == "a").all()  # puts this shape in the cache
        with self.assertRaises(ValueError):
            Book.where(ParentV1.title == "a").all()  # the same column name, on another model

    def test_failed_insert_leaves_the_objects_unsaved(self):
        Label.create(name="dup")
        a, b = Label(name="new"), Label(name="dup")
        with self.assertRaises(Conflict):
            Label.insert(a, b)  # a is inserted, then b fails: both roll back
        self.assertEqual((a.id, a._saved, b.id), (None, False, None))
        a.save()
        self.assertEqual(Label.get(a.id).name, "new")

    def test_include_over_many_keys(self):
        Author.where().all_rows().delete()
        Author.insert(*[{"name": "a%d" % i, "email": "%d@x.io" % i} for i in range(2500)])
        authors = Author.where().include(Author.books).all()
        self.assertEqual((len(authors), sum(len(a.books.all()) for a in authors)), (2500, 0))

    def test_a_literal_percent_beside_parameters(self):
        q = self.db.dialect.quote
        self.assertEqual(self.db.sql("SELECT %s FROM %s WHERE %s LIKE 'Go 1%%' AND %s > :p" % (
            q("title"), q("books"), q("title"), q("pages")), p=50).scalar(), "Go 100%")  # (MySQL drivers run sql % args)

    def test_text_dates_and_decimal_expressions(self):
        self.assertEqual(titles(Book.where(published="2020-01-02")), ["Go 100%"])
        Book.where(id=self.b1.id).update(price=Book.price * decimal.Decimal("2"))
        self.assertEqual(Book.get(self.b1.id).price, decimal.Decimal("25.00"))
        self.assertEqual(titles(Book.where(Book.price * 2 > decimal.Decimal("50"))), ["Rust_book"])

    # -- schema ---------------------------------------------------------------------
    def test_diff_checks_live_schema(self):
        class Original(Model):
            __table__ = "drift_sample"
            label: str | None = col(max_length=12)
            rank: int

        class Desired(Model):
            __table__ = "drift_sample"
            label: str = col(max_length=30, unique=True)
            rank: int = col(index=True)

        db = self.db
        drop_tables([Original], db)
        try:
            migrate([Original], db)
            self.assertFalse(any(diff([Original], db).values()))
            drift = diff([Desired], db)
            changes = drift["changed_columns"]["drift_sample"]["label"]
            self.assertEqual(changes["nullable"], (True, False))
            self.assertIn("type", changes)
            self.assertEqual(drift["missing_unique"], {"drift_sample": [("label",)]})
            self.assertEqual(drift["missing_indexes"], {"drift_sample": ["rank"]})
            drop_tables([Original], db)
            migrate([Desired], db)
            self.assertFalse(any(diff([Desired], db).values()))
        finally:
            drop_tables([Original], db)

    def test_pool_stats(self):
        with self.db.transaction():
            stats = self.db.pool_stats()
            self.assertGreaterEqual(stats["connections"], 1)
            self.assertGreaterEqual(stats["busy"], 1)
        self.assertEqual(self.db.pool_stats()["busy"], 0)

    def test_migrate_is_idempotent_and_additive(self):
        self.assertEqual(migrate(MODELS, self.db), [])
        migrate([Gadget], self.db)
        Gadget.create(name="g")

        class Gadget2(Model):
            __table__ = "gadgets_test"
            name: str = col(max_length=50)
            color: str = col(max_length=20, default="red")
            weight: float | None = col(index=True)
        self.db.bind(Gadget2)
        plan = migrate([Gadget2])                                    # the database it is bound to
        self.assertEqual(len(plan), 3)  # two ADD COLUMNs and one index
        self.assertEqual(Gadget2.get(name="g").color, "red")
        with self.assertRaises(ValueError):
            class Gadget3(Model):
                __table__ = "gadgets_test"
                name: str = col(max_length=50)
                needed: int  # NOT NULL without a default cannot be added to existing rows
            migrate([Gadget3], self.db)

    def test_model_definition(self):
        kinds = {f.name: (type(f).__name__, f.null) for f in Book._meta.fields}
        self.assertEqual(kinds["price"], ("Decimal", False))
        self.assertEqual(kinds["published"], ("Date", True))               # | None makes it nullable
        self.assertEqual(kinds["active"], ("Bool", False))
        self.assertEqual(Book._meta.by_name["active"].default, True)       # a plain value is the default
        self.assertEqual(kinds["tags"], ("JSON", False))
        self.assertEqual(kinds["author"], ("ForeignKey", False))
        self.assertEqual([f.name for f in Book._meta.fields][:3], ["id", "title", "price"])   # in written order

        class Node(Model):                                                 # names not defined yet: as strings
            parent: "Node | None" = ref(backref="children", on_delete="set null")
            peers: list["Node"] = many(backref="peer_of")
            notes: "str | None"
        self.assertIs(Node._meta.by_name["parent"].target, Node)
        self.assertTrue(Node._meta.by_name["parent"].null and Node._meta.by_name["notes"].null)
        self.assertIs(Node._meta.m2m["peers"].target, Node)
        for bad in ("where: int", "save: str", "desc: str", "x: int = ref()", "x: Author = col(index=True)",
                    "x: list[Author] = ref()", "x: set", "x: int | str", "x = col()", "x: Author = ref(on_delete='set null')",
                    "x: str = col(nope=1)"):
            with self.assertRaises((TypeError, ValueError), msg=bad):
                exec("class Bad(Model):\n    " + bad, {"Model": Model, "col": col, "ref": ref, "Author": Author})
        with self.assertRaises(TypeError):
            class Clash(Model):
                book: Author = ref(backref="name")                         # Author.name is a column already
        with self.assertRaises(AttributeError):
            Book.nope                                                      # a typo fails where it is written
        with self.assertRaises(AttributeError):
            Book.author.nope
        with self.assertRaises(AttributeError):
            Book.title.nope                                                # a column leads nowhere
        self.assertEqual(repr(Book.author.publisher.name), "Book.author.publisher.name")

    def test_query_timeout_ends_a_slow_statement_and_the_next_query_works(self):
        slow = {"postgresql": "SELECT pg_sleep(3)", "mysql": "SELECT SLEEP(3)"}
        name = self.db.dialect.name
        if name not in slow:
            self.skipTest("SQLite has no server to time out")
        db = Database(self.url + ("&" if "?" in self.url else "?") + "query_timeout=1")
        try:
            t0 = time.monotonic()
            with self.assertRaises(DbError):  # (Unavailable is a DbError): MySQL once waited
                db.sql(slow[name])._execute()
            self.assertLess(time.monotonic() - t0, 2.5)
            self.assertEqual(db.sql("SELECT 1").scalar(), 1)
        finally:
            db.close()

    def test_migrations_run_without_query_timeout(self):
        sleep = {"postgresql": "SELECT pg_sleep(2)", "mysql": "SELECT SLEEP(2)"}
        name = self.db.dialect.name
        if name not in sleep:
            self.skipTest("SQLite has no query_timeout")
        db = Database(self.url + ("&" if "?" in self.url else "?") + "query_timeout=1")
        q = db.dialect.quote
        try:
            if db._execute(db.dialect.columns_sql(), ["orm_migrations"]).rows:
                db.sql("DELETE FROM %s WHERE %s = 'qt_slow'" % (q("orm_migrations"), q("name"))).run()
            # an index on a big table takes minutes: on MySQL the client gave up, the server built it, unrecorded
            self.assertEqual(upgrade([Migration("qt_slow", RunSQL(sleep[name]))], db), ["qt_slow"])
            with self.assertRaises(DbError):  # and the limit is back for everything else
                db.sql(sleep[name])._execute()
        finally:
            with contextlib.suppress(Exception):
                db.sql("DELETE FROM %s WHERE %s = 'qt_slow'" % (q("orm_migrations"), q("name"))).run()
            db.close()

    def test_diff_reports_a_foreign_key_without_its_constraint(self):
        from hayabusa.db.migrate import _FK_NAMES

        class FkP(Model):
            __table__ = "fk_parents"
            name: str = col(max_length=20)

        class FkC(Model):
            __table__ = "fk_kids"
            parent: FkP = ref(on_delete="cascade")
        db = self.db
        db.bind(FkP, FkC)
        drop_tables([FkC, FkP], db)
        try:
            migrate([FkP, FkC], db)
            self.assertNotIn("missing_foreign_keys", diff([FkP, FkC], db))  # the query works on this database
            d = db.dialect
            if d.name == "sqlite":
                return  # SQLite cannot drop a constraint
            q = _FK_NAMES[d.name]
            args = {k: v for k, v in (("qt", d.quote("fk_kids")), ("t", "fk_kids"), ("c", "parent_id")) if ":" + k in q}
            for (name,) in db.sql(q, **args)._execute().rows:  # as tables made on MySQL by earlier versions
                db.execute_raw("ALTER TABLE %s DROP %s %s" % (d.quote("fk_kids"),
                               "FOREIGN KEY" if d.name == "mysql" else "CONSTRAINT", d.quote(name)))
            self.assertEqual(diff([FkP, FkC], db)["missing_foreign_keys"], {"fk_kids": ["parent_id"]})
        finally:
            drop_tables([FkC, FkP], db)

    # -- CRUD and types -------------------------------------------------------------------
    def test_aware_datetime_in_another_zone_is_stored_as_the_same_instant(self):
        when = dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=2)))
        Author.where(id=self.ann.id).update(joined=when)  # the zone must survive the round trip
        self.assertEqual(Author.get(self.ann.id).joined, when)
        self.assertEqual(Author.where(joined=when).count(), 1)

    def test_types_round_trip(self):
        when = dt.datetime(2026, 12, 4, 21, 0, 5, 123456, tzinfo=UTC)
        b = Book.create(title="T", price="1234.56", author=self.bob, published=dt.date(1999, 12, 31),
                        tags={"k": [1, "two", None]}, cover=b"\x00\xffbin", rating=0.25, pages=7, active=False)
        g = Book.get(b.id)
        self.assertEqual(g.price, decimal.Decimal("1234.56"))
        self.assertIsInstance(g.price, decimal.Decimal)
        self.assertEqual(g.published, dt.date(1999, 12, 31))
        self.assertEqual(g.tags, {"k": [1, "two", None]})
        self.assertEqual(g.cover, b"\x00\xffbin")
        self.assertIs(g.active, False)
        self.assertEqual((g.rating, g.pages), (0.25, 7))
        self.assertIsInstance(g.isbn, uuid.UUID)
        self.assertEqual(g.isbn, b.isbn)
        self.assertEqual(g.updated.tzinfo, UTC)
        a = Author.get(self.ann.id)
        a.joined = when
        a.save()
        self.assertEqual(Author.get(a.id).joined, when)

    def test_save_update_delete_refresh(self):
        b = self.b1
        b.title = "Go 2"
        b.save()
        self.assertEqual(Book.get(b.id).title, "Go 2")
        Book.where(id=b.id).update(title="Go 3")
        self.assertEqual(b.refresh().title, "Go 3")
        b.delete()
        self.assertFalse(Book.where(id=b.id).exists())
        with self.assertRaises(Book.NotFound):
            Book.get(b.id)

    def test_save_writes_only_what_changed(self):
        mine, theirs = Book.get(self.b1.id), Book.get(self.b1.id)          # two requests load the same row
        mine.title = "Mine"
        theirs.pages = 555
        theirs.tags.append("y")                        # changed in place: a JSON value is always written
        mine.save()
        theirs.save()
        got = Book.get(self.b1.id)
        self.assertEqual((got.title, got.pages, got.tags), ("Mine", 555, ["x", "y"]))   # neither overwrote the other
        self.assertGreater(got.updated, self.b1.updated)                   # auto_now still moves
        sent = []
        run, self.db._execute = self.db._execute, lambda sql, params=(): sent.append(sql) or run(sql, params)
        try:
            got.author = self.bob
            got.save()
            Author.get(self.ann.id).save()             # nothing changed, nothing to keep current: no UPDATE
        finally:
            del self.db._execute
        updates = [x for x in sent if x.startswith("UPDATE")]
        self.assertEqual(len(updates), 1)
        self.assertIn("author_id", updates[0])
        self.assertNotIn("title", updates[0])
        part = self.db.sql("SELECT id, pages FROM books WHERE id = :id", id=self.b1.id).as_(Book).one()
        part.pages = 9
        part.save()                                    # a row loaded in part saves what it changed
        with self.assertRaises(AttributeError):
            part.title
        self.assertEqual((Book.get(self.b1.id).pages, Book.get(self.b1.id).title), (9, "Mine"))
        with self.assertRaises(ValidationError):
            got.pages = "many"
            got.save()

    def test_validation(self):
        with self.assertRaises(ValidationError) as e:
            Book(title="x" * 201, price="abc", author=self.ann).save()
        self.assertEqual(set(e.exception.errors), {"title", "price"})
        with self.assertRaises(ValidationError):
            Book(price=1, author=self.ann).save()  # title required
        with self.assertRaises(ValidationError):
            Author.where(id=self.ann.id).update(joined=dt.datetime(2020, 1, 1))          # naive datetime, tz field
        with self.assertRaises(TypeError):
            Book(nope=1)
        with self.assertRaises(ValidationError):
            Book.where(id=self.b1.id).update(pages="many")
        with self.assertRaises(ValidationError):
            Book(title="big", price=decimal.Decimal("123456789012"), author=self.ann).save()  # > 10 digits

    def test_integrity(self):
        with self.assertRaises(Conflict):
            Author.create(name="Dup", email="ann@x.io")
        self.assertEqual(Author.where().count(), 2)          # nothing half-written

    # -- queries ------------------------------------------------------------------
    def test_conditions(self):
        T, B = titles, Book
        self.assertEqual(T(B.where(B.price > 10)), ["Go 100%", "Rust_book"])
        self.assertEqual(T(B.where(B.price <= "12.50")), ["Go 100%", "Zig"])
        self.assertEqual(T(B.where(10 < B.price)), ["Go 100%", "Rust_book"])          # either side
        self.assertEqual(T(B.where(B.title.contains("100%"))), ["Go 100%"])
        self.assertEqual(T(B.where(B.title.contains("_"))), ["Rust_book"])            # _ is literal, not a wildcard
        self.assertEqual(T(B.where(B.title.icontains("RUST"))), ["Rust_book"])
        if self.db.dialect.name in ("sqlite", "postgresql"):  # MySQL: the collation decides
            self.assertEqual(T(B.where(B.title.contains("rust"))), [])                  # SQLite ignored case
        self.assertEqual(T(B.where(B.title.startswith("Z"))), ["Zig"])
        self.assertEqual(T(B.where(B.title.endswith("book"))), ["Rust_book"])
        self.assertEqual(T(B.where(B.title.iexact("zig"))), ["Zig"])
        self.assertEqual(T(B.where(B.title.in_(["Zig", "nope"]))), ["Zig"])
        self.assertEqual(T(B.where(B.title.in_([]))), [])
        bobs = Author.where(name="Bob").select(Author.id)                            # a subquery; params stay in order
        self.assertEqual(T(B.where(B.price < 100, B.author_id.in_(bobs), B.title != "x")), ["Zig"])
        self.assertEqual(T(B.where(B.published != None)), ["Go 100%"])  # noqa: E711
        self.assertEqual(T(B.where(B.published.is_null(False))), ["Go 100%"])
        self.assertEqual(T(B.where(B.pages.between(50, 150))), ["Go 100%"])
        self.assertEqual(T(B.where(active=False)), ["Rust_book"])                     # name=value: equality
        self.assertEqual(T(B.where(blurb=None)), ["Go 100%", "Rust_book", "Zig"])
        self.assertEqual(T(B.where(B.author != self.ann)), ["Zig"])
        self.assertEqual(T(B.where(~(B.author == self.ann))), ["Zig"])
        self.assertEqual(T(B.where(B.title != "Zig")), ["Go 100%", "Rust_book"])
        self.assertEqual(T(B.where(B.price > 10, active=True)), ["Go 100%"])          # all must hold
        self.assertEqual(T(B.where(B.price > 10).where(B.pages > 200)), ["Rust_book"])
        self.assertEqual(T(B.where(fn.lower(B.title) == "zig")), ["Zig"])
        self.assertEqual(T(B.where(fn.coalesce(B.pages, 0) < 50)), ["Zig"])
        for bad in (lambda: B.where("title = 'x'"), lambda: B.where(B.title.contains(5)), lambda: B.where(nope=1),
                    lambda: B.where(Author.name == "Ann").all(), lambda: B.where(B.pages < None).all()):
            with self.assertRaises((TypeError, ValueError)):
                bad()

    def test_a_query_never_runs_by_accident(self):
        q = Book.where(Book.price > 10)
        for accident in (lambda: bool(q), lambda: len(q), lambda: q[0], lambda: bool(Book.price > 10),
                         lambda: Book.price > 10 and Book.pages > 5, lambda: Book.title in ["Zig", "x"]):
            with self.assertRaises(TypeError):
                accident()
        self.assertNotIn("Go", repr(q))                                    # printing it loads nothing
        self.assertEqual(len(q.all()), 2)
        self.assertEqual(len(list(q)), 2)                                  # a loop is a read
        for write in (lambda q: q.delete(), lambda q: q.update(pages=1)):
            with self.assertRaisesRegex(ValueError, "without a condition"):
                write(Book.where())
            with self.assertRaisesRegex(ValueError, "without a condition"):
                write(self.db.table("books"))
        self.assertEqual(Book.where().count(), 3)
        self.assertEqual(Book.where().all_rows().update(pages=1), 3)
        self.assertEqual(self.db.table("labels").all_rows().delete(), 0)

    def test_same_shape_queries_share_sql_but_not_values(self):
        B = Book
        cached = self.db.dialect._sql
        cached.clear()
        for _ in range(2):  # the second pass runs every query from the cache where there is one
            self.assertEqual(titles(B.where(B.pages > 50)), ["Go 100%", "Rust_book"])
            self.assertEqual(titles(B.where(B.pages > 200)), ["Rust_book"])
            self.assertEqual(titles(B.where(B.pages > 200, active=True)), [])
            self.assertEqual(titles(B.where((B.pages == 100) | (B.title == "Zig"))), ["Go 100%", "Zig"])
            self.assertEqual(titles(B.where((B.pages == 300) | (B.title == "Zig"))), ["Rust_book", "Zig"])
            self.assertEqual(titles(B.where(B.author.name == "Ann")), ["Go 100%", "Rust_book"])
            self.assertEqual(titles(B.where(B.author.name == "Bob")), ["Zig"])
            self.assertEqual(B.where(B.pages > 50).order(B.title).first().title, "Go 100%")
            self.assertEqual(B.where(B.pages > 50).order(-B.title).first().title, "Rust_book")
            self.assertEqual(B.where(B.pages > 50).order(B.title).offset(1).first().title, "Rust_book")
            self.assertEqual(B.get(title="Zig").pk, self.b3.pk)
            self.assertEqual(B.get(title="Rust_book").pk, self.b2.pk)
            self.assertEqual(B.get(self.b3.pk).title, "Zig")
            self.assertEqual(B.get(self.b2.pk).title, "Rust_book")
            # values that shape the SQL are never served from another value's SQL
            self.assertEqual(titles(B.where(B.title.startswith("Go"))), ["Go 100%"])
            self.assertEqual(titles(B.where(B.title.startswith("Z"))), ["Zig"])
            self.assertEqual(titles(B.where(pages=None)), ["Zig"])
            self.assertEqual(titles(B.where(pages=100)), ["Go 100%"])
            self.assertEqual(titles(B.where(B.pages != None)), ["Go 100%", "Rust_book"])  # noqa: E711
            self.assertEqual(titles(B.where(B.pages.in_([100]))), ["Go 100%"])
            self.assertEqual(titles(B.where(B.pages.in_([100, 300]))), ["Go 100%", "Rust_book"])
            self.assertEqual(titles(B.where(author=self.bob)), ["Zig"])
            self.assertEqual(titles(B.where(B.pages < B.price * 20)), ["Go 100%", "Rust_book"])
        n = len(cached)
        self.assertGreater(n, 5)                                    # plain comparisons were cached
        self.assertFalse(any("LIKE" in v[0] or " IN " in v[0] or "NULL" in v[0]
                             for v in cached.values()))
        B.where(B.pages > 77).all()
        self.assertEqual(len(cached), n)                            # one more value, no more SQL
        ids = [b.id for b in B.where().order(B.id).all()]
        n = len(cached)
        for page in range(600):  # every page shares one SQL, its LIMIT and OFFSET added per query
            self.assertEqual([b.id for b in B.where().order(B.id).offset(page % 4).limit(1).all()], ids[page % 4:][:1])
            B.where().order(B.id).offset(page).limit(2).all()
        self.assertEqual(len(cached), n)
        self.assertTrue(all(len(v[2]) <= 64 for v in cached.values()))  # the pages remembered per shape stay bounded

    def test_or_not_and_columns_of_related_rows(self):
        T, B = titles, Book
        self.assertEqual(T(B.where((B.price < 10) | (B.active == False))), ["Rust_book", "Zig"])  # noqa: E712
        self.assertEqual(T(B.where(~(B.author.name == "Ann"))), ["Zig"])
        self.assertEqual(T(B.where((B.price > 10) & ~B.title.startswith("G"))), ["Rust_book"])
        self.assertEqual(T(B.where(B.author.publisher.name == "Acme")), ["Go 100%", "Rust_book"])
        self.assertEqual(T(B.where(B.author.id == self.bob.id)), ["Zig"])
        self.assertNotIn("JOIN", B.where(B.author.id == 1).sql()[0])                    # the local author_id
        self.assertEqual(T(B.where(B.author_id == self.bob.id)), ["Zig"])
        self.assertEqual(T(B.where(B.pages < B.price * 10)), ["Go 100%"])              # 300 < 300 is false
        self.assertEqual(T(B.where(B.pages <= B.price * 10)), ["Go 100%", "Rust_book"])

    def test_order_limit_count_first_one(self):
        B = Book
        self.assertEqual([b.title for b in B.where().order(-B.price)], ["Rust_book", "Go 100%", "Zig"])
        self.assertEqual([b.title for b in B.where().order(B.price.desc())], ["Rust_book", "Go 100%", "Zig"])
        self.assertEqual([b.title for b in B.where().order(B.author.name, B.title)], ["Go 100%", "Rust_book", "Zig"])
        self.assertEqual([b.title for b in B.where().order(B.price).offset(1).limit(2)], ["Go 100%", "Rust_book"])
        self.assertEqual([b.title for b in B.where().order(B.price).offset(1)], ["Go 100%", "Rust_book"])
        self.assertEqual(len(B.all()), 3)
        self.assertEqual(B.where().count(), 3)
        self.assertEqual(B.where(author=self.ann).count(), 2)
        self.assertEqual(B.where().order(B.price).limit(2).count(), 2)
        self.assertEqual(B.where().order(-B.title).first().title, "Zig")
        self.assertEqual(B.where().first().pk, self.b1.pk)                 # by primary key when unordered
        self.assertIsNone(B.where(title="none").first())
        self.assertEqual(B.where(title="Zig").one().pk, self.b3.pk)
        with self.assertRaises(B.MultipleFound):
            B.get(author=self.ann)
        with self.assertRaises(B.NotFound):
            B.where(title="none").one()
        with self.assertRaises(B.NotFound):
            B.get(0)
        self.assertEqual(B.get(B.title == "Zig", active=True).pk, self.b3.pk)
        z = B.where().limit(0)  # no rows, however they are read: first() and exists() once ignored the limit
        self.assertEqual((z.count(), z.exists(), z.first(), z.all()), (0, False, None, []))
        self.assertIsNone(z.select(B.title).scalar())
        with self.assertRaises(B.NotFound):
            z.one()
        self.assertEqual(B.where().order(B.price).limit(5).first().title, "Zig")  # a larger limit changes nothing

    def test_select(self):
        B = Book
        rows = B.where(author=self.bob).select(B.title, B.price, B.author_id, author=B.author.name).all()
        self.assertEqual(rows, [{"title": "Zig", "price": decimal.Decimal("7.99"), "author_id": self.bob.pk,
                                 "author": "Bob"}])
        self.assertEqual(sorted(r["title"] for r in B.where().select("title")), ["Go 100%", "Rust_book", "Zig"])
        self.assertEqual(B.where(title="Zig").select(B.title, B.pages).one(), {"title": "Zig", "pages": None})
        self.assertEqual(B.where(title="Zig").select(B.isbn).scalar(), self.b3.isbn)          # converted like a model's
        self.assertEqual(B.where().select(double=B.pages * 2).order(B.title).first(), {"double": 200})
        self.assertEqual(B.where().select(B.active).distinct().count(), 2)
        with self.assertRaises(ValueError):
            Author.where().select(Author.name, Author.publisher.name).all()   # two columns named "name": name one
        with self.assertRaises(TypeError):
            B.where().select(fn.count())                                   # a function needs a name
        with self.assertRaises(TypeError):
            B.where().scalar()                                             # which column?

    def test_relations(self):
        b = Book.get(self.b1.id)
        self.assertEqual(b.author_id, self.ann.id)
        with self.assertRaisesRegex(NotLoaded, r"add \.include\(Book\.author\)"):
            b.author                                   # no query hides behind an attribute
        self.assertFalse(hasattr(b, "nope"))
        self.assertEqual(Book.where().include(Book.author).get(self.b1.id).author.name, "Ann")
        b = Book.where().lazy().get(self.b1.id)        # asked for: loads on access, and so do the rows it loads
        self.assertEqual((b.author.name, b.author.publisher.name), ("Ann", "Acme"))
        self.assertIsNone(Author.get(self.bob.id).publisher)               # no key: None without a query
        b.author_id = self.bob.id
        self.assertEqual(b.author.name, "Bob")         # the key changed: not the author loaded before
        new = Book(title="n", author=self.ann)
        self.assertIs(new.author, self.ann)            # what was assigned is there
        self.assertEqual(titles(self.ann.books), ["Go 100%", "Rust_book"])
        self.assertEqual(titles(self.ann.books.where(Book.pages > 100)), ["Rust_book"])
        self.ann.books.create(title="New", price=1)
        self.assertEqual(self.ann.books.count(), 3)
        self.assertEqual([a.name for a in self.pub.authors], ["Ann"])

    def test_include(self):
        books = Book.where().include(Book.author.publisher).order(Book.title).all()
        self.assertEqual(books[0].__dict__["_cache"]["author"].name, "Ann")
        self.assertEqual(books[0].author.publisher.name, "Acme")
        self.assertIsNone(books[2].author.publisher)   # Bob has no publisher: LEFT JOIN gives None
        lone = Author.create(name="Cy", email="cy@x.io")
        authors = Author.where().include(Author.books, Author.publisher).order(Author.name).all()
        self.db.close()                                # from here on, nothing may query
        self.assertEqual(titles(authors[0].books), ["Go 100%", "Rust_book"])
        self.assertEqual([b.title for b in authors[1].books.all()], ["Zig"])
        self.assertEqual((authors[2].books.all(), authors[2].books.count(), authors[2].books.first()), ([], 0, None))
        self.assertEqual((authors[0].publisher.name, authors[1].publisher), ("Acme", None))
        self.assertEqual(lone.pk, authors[2].pk)
        with self.assertRaises(TypeError):
            Book.where().include(Book.title)           # not a relation
        with self.assertRaises(TypeError):
            Book.where().include(Author.books)         # not Book's
        with self.assertRaises(ValueError):
            Publisher.where().include(Publisher.authors.books).all()

    def test_aggregates(self):
        B = Book
        r = B.where().select(n=fn.count(B.id), total=fn.sum(B.price), avg=fn.avg(B.pages), lo=fn.min(B.price),
                             hi=fn.max(B.price), authors=fn.count(B.author, distinct=True)).one()
        self.assertEqual(r["n"], 3)
        self.assertEqual(r["total"], decimal.Decimal("50.49"))
        self.assertEqual(r["avg"], 200.0)
        self.assertEqual((r["lo"], r["hi"]), (decimal.Decimal("7.99"), decimal.Decimal("30.00")))
        self.assertEqual(r["authors"], 2)
        self.assertEqual(B.where(B.author.name == "Ann").select(n=fn.count()).scalar(), 2)
        self.assertEqual(B.where(title="none").select(n=fn.count(), top=fn.max(B.price)).one(), {"n": 0, "top": None})
        self.assertEqual(str(B.where(title="Rust_book").select(a=fn.avg(B.price)).one()["a"]), "30")  # was "3E+1"
        if self.db.dialect.name != "postgresql":  # PostgreSQL has no SUM of a boolean
            self.assertEqual(B.where().select(n=fn.sum(B.active)).one()["n"], 2)  # was True

    def test_datetime_column_against_a_date_or_a_naive_datetime(self):
        Author.where(id=self.ann.id).update(joined=dt.datetime(2024, 1, 1, 10, tzinfo=UTC))
        self.assertEqual(Author.where(Author.joined >= dt.date(2000, 1, 1)).count(), 2)  # AttributeError on SQLite
        self.assertEqual(Author.where(Author.joined == dt.datetime(2024, 1, 1, 10)).count(), 1)  # naive = UTC: 0
        self.assertEqual(Author.where(Author.joined <= dt.datetime(2024, 1, 1, 10)).count(), 1)  # on SQLite

    def test_update_delete_many(self):
        n = Book.where(Book.author.name == "Ann").update(price=Book.price * 2, active=True)
        self.assertEqual(n, 2)
        self.assertEqual(Book.get(self.b1.id).price, decimal.Decimal("25.00"))
        self.assertEqual(Book.where().order(Book.price).limit(1).update({"blurb": "cheapest"}), 1)
        self.assertEqual(Book.get(blurb="cheapest").title, "Zig")
        self.assertEqual(Book.where(Book.author.publisher.name == "Acme").delete(), 2)
        self.assertEqual(Book.where().count(), 1)
        with self.assertRaises(ValueError):
            Book.where(id=1).update(id=5)
        with self.assertRaises(ValueError):
            Book.where(id=1).update()

    def test_cascade_and_set_null(self):
        self.pub.delete()
        self.assertIsNone(Author.get(self.ann.id).publisher_id)
        self.ann.delete()
        self.assertEqual([b.title for b in Book.all()], ["Zig"])

    def test_linking_what_another_request_just_linked_is_not_an_error(self):
        go, rust = Label.create(name="go"), Label.create(name="rust")
        self.b1.labels.add(go)
        m = self.b1.labels
        th, near, far, obj, _ = m._ends()
        # as add() does after a concurrent add() linked `go` between its check and its insert (was a Conflict, a 500)
        with self.db.transaction():
            m._insert_links(th, near, far, obj, [go.id, rust.id])
            self.assertEqual(self.b1.labels.count(), 2)  # the transaction is still usable (PostgreSQL)
        with self.assertRaises(Conflict):  # a label that does not exist is still refused
            m._insert_links(th, near, far, obj, [rust.id + 1000])

    def test_many_to_many(self):
        go, rust = Label.create(name="go"), Label.create(name="rust")
        self.b1.labels.add(go, go, rust)                      # duplicates ignored
        self.b2.labels.add(rust)
        self.assertEqual(sorted(l.name for l in self.b1.labels), ["go", "rust"])
        self.assertEqual(titles(rust.books), ["Go 100%", "Rust_book"])   # reverse side
        self.assertEqual(self.b1.labels.count(), 2)
        self.b1.labels.remove(go)
        self.assertEqual([l.name for l in self.b1.labels.all()], ["rust"])
        self.b1.labels.set([go])
        self.assertEqual([l.name for l in self.b1.labels.all()], ["go"])
        new = self.b3.labels.create(name="zig")
        self.assertEqual([b.title for b in new.books], ["Zig"])
        rust.books.add(self.b3)                                # add from the reverse side
        self.assertEqual(sorted(l.name for l in self.b3.labels), ["rust", "zig"])
        # conditions across the relation, both directions
        self.assertEqual(titles(Book.where(Book.labels.name == "rust")), ["Rust_book", "Zig"])
        self.assertEqual(sorted(l.name for l in Label.where(Label.books.author.name == "Bob")), ["rust", "zig"])
        self.assertEqual(Book.where(Book.labels.name.in_(["rust", "zig"])).count(), 2)          # Zig counted once
        self.assertEqual(len(Book.where(Book.labels.name.in_(["rust", "zig"])).distinct().all()), 2)
        self.assertEqual(titles(Book.where(labels=rust)), ["Rust_book", "Zig"])
        # include both ways: no query per object
        books = {b.title: b for b in Book.where().include(Book.labels)}
        labels = {l.name: l for l in Label.where().include(Label.books)}
        self.db.close()
        self.assertEqual(sorted(l.name for l in books["Zig"].labels), ["rust", "zig"])
        self.assertEqual(titles(labels["rust"].books), ["Rust_book", "Zig"])
        self.b3.labels.clear()
        self.assertEqual(self.b3.labels.count(), 0)
        rust.delete()                                          # link rows go with it (ON DELETE CASCADE)
        self.assertEqual(Book.where(Book.labels.name == "rust").count(), 0)

    def test_conditions_on_to_many_relations(self):
        A = Author
        self.assertEqual([a.name for a in A.where(A.books.title == "Zig")], ["Bob"])
        self.assertEqual([a.name for a in A.where(A.books.price > 10).distinct()], ["Ann"])
        self.assertEqual(A.where(A.books.price > 10).count(), 1)          # Ann has two such books
        self.assertEqual([p.name for p in Publisher.where(Publisher.authors.books.title == "Rust_book")], ["Acme"])
        self.assertEqual(A.where(A.books == None).all(), [])  # noqa: E711
        self.assertEqual([a.name for a in A.where(books=self.b3)], ["Bob"])

    def test_group_by(self):
        A, B = Author, Book
        rows = A.where().select(A.name, n=fn.count(A.books), spent=fn.sum(A.books.price)).order("-n", A.name).all()
        self.assertEqual(rows, [{"name": "Ann", "n": 2, "spent": decimal.Decimal("42.50")},
                                {"name": "Bob", "n": 1, "spent": decimal.Decimal("7.99")}])
        busy = A.where().select(A.name, n=fn.count(A.books)).having(fn.count(A.books) > 1)
        self.assertEqual(busy.all(), [{"name": "Ann", "n": 2}])
        self.assertEqual(busy.count(), 1)
        self.assertTrue(busy.exists())
        self.assertEqual(A.where().select(A.name, n=fn.count(A.books)).having(fn.count(A.books) >= 1).count(), 2)
        totals = B.where().select(author=B.author.name, total=fn.sum(B.price), n=fn.count()).order(B.author.name)
        self.assertEqual(totals.all(), [{"author": "Ann", "total": decimal.Decimal("42.50"), "n": 2},
                                        {"author": "Bob", "total": decimal.Decimal("7.99"), "n": 1}])
        self.assertEqual(totals.order("-total").first()["author"], "Ann")
        self.assertEqual(totals.order(fn.sum(B.price)).first()["author"], "Bob")
        Publisher.create(name="Empty")
        P = Publisher
        self.assertEqual({r["name"]: r["n"] for r in P.where().select(P.name, n=fn.count(P.authors))},
                         {"Acme": 1, "Empty": 0})
        by_active = B.where().select(n=fn.count()).group(B.active).order(B.active).all()   # grouped by a column not shown
        self.assertEqual(by_active, [{"n": 1}, {"n": 2}])
        with self.assertRaises(TypeError):
            B.where().group(B.active).all()                                # groups of what?

    def test_migrations(self):
        db = self.db
        for tname in MIG_TABLES:
            if db._execute(db.dialect.columns_sql(), [tname]).rows:
                db.sql("DROP TABLE %s" % db.dialect.quote(tname)).run()
        steps = [Migration("0001_create", CreateTables(ParentV1, ChildV1))]
        self.assertEqual(apply_migrations(steps, db), ["0001_create"])
        p = ParentV1.create(title="first", qty=3)
        ChildV1.create(parent=p)
        steps += [
            Migration("0002_rename", RenameColumn(ParentV1, "title", "label")),
            Migration("0003_widen", AlterColumn(ParentV3, "label")),   # SQLite: table rebuild
            Migration("0004_drop_qty", DropColumn(ParentV3, "qty")),   # indexed column
            Migration("0005_rename_table", RenameTable("mig_children", "mig_kids")),
        ]
        self.assertEqual(apply_migrations(steps, db), ["0002_rename", "0003_widen", "0004_drop_qty",
                                                             "0005_rename_table"])
        self.assertEqual(apply_migrations(steps, db), [])            # each runs once
        self.assertEqual(apply_migrations(steps, db, dry_run=True), {})
        got = ParentV4.get(p.id)
        self.assertEqual(got.label, "first")                              # data survived rename + rebuild
        ParentV4.create(label="x" * 100)                                  # widened column
        ParentV4.create(label=None)                                       # now nullable
        q = db.dialect.quote
        self.assertEqual(db.sql("SELECT COUNT(*) FROM %s" % q("mig_kids")).scalar(), 1)  # no cascade fired
        self.assertEqual(diff([ParentV4], db), {"missing_tables": [], "missing_columns": {}, "extra_columns": {}})
        self.assertEqual(diff([ParentV1], db)["missing_columns"], {"mig_parents": ["title", "qty"]})
        self.assertEqual(diff([ParentV1], db)["extra_columns"], {"mig_parents": ["label"]})
        # a failing migration leaves nothing behind (MySQL commits each DDL statement: no undo there)
        bad = steps + [Migration("0006_bad", RenameColumn(ParentV4, "label", "name"), RunSQL("SELECT nope"))]
        with self.assertRaises(DbError):
            apply_migrations(bad, db)
        if db.dialect.name in ("postgresql", "sqlite"):
            self.assertEqual(ParentV4.get(p.id).label, "first")       # rename rolled back
        self.assertNotIn("0006_bad", [m.name for m in Query(_AppliedMigration, db)])
        for tname in MIG_TABLES:
            if db._execute(db.dialect.columns_sql(), [tname]).rows:
                db.sql("DROP TABLE %s" % q(tname)).run()

    def test_migration_files(self):
        db, q = self.db, self.db.dialect.quote
        tables = ["mf_tickets", "mf_statuses", "orm_migrations"]

        def clear():
            for tname in tables:
                if db._execute(db.dialect.columns_sql(), [tname]).rows:
                    db.sql("DROP TABLE %s" % q(tname)).run()

        def names():
            return {s.code: s.name for s in StatusV1.all()}
        clear()
        d = os.path.join(tempfile.mkdtemp(), "migrations")
        v1, v2 = [StatusV1, TicketV1], [StatusV2, TicketV2]
        same = {"missing_tables": [], "missing_columns": {}, "extra_columns": {}}

        def write(name, up):  # a data migration: an empty file, filled in by hand
            path = make_migration(v1, name, d, empty=True)
            with open(path) as f:
                text = f.read()
            with open(path, "w") as f:
                f.write(text.replace("up = [\n]", "up = [\n%s]" % "".join("    db.RunSQL(%r),\n" % x for x in up)))
            return os.path.basename(path)

        self.assertEqual(os.path.basename(make_migration(v1, path=d)), "0001_initial.py")
        self.assertIsNone(make_migration(v1, path=d))                 # the models and the files agree
        self.assertEqual(write("statuses", ["INSERT INTO mf_statuses (code, name) VALUES ('open', 'Open'), ('old', 'Old')"]),
                         "0002_statuses.py")
        self.assertIsNone(make_migration(v1, path=d))                 # data files leave the schema alone
        self.assertEqual(upgrade(d, db, to="0001"), ["0001_initial"])
        self.assertEqual(upgrade(d, db), ["0002_statuses"])
        self.assertEqual(names(), {"old": "Old", "open": "Open"})
        t = TicketV1.create(title="t1", legacy=7, status_id="old")
        # retire "old": without moving the tickets first, the foreign key refuses the delete and nothing changes
        write("retire_old", ["DELETE FROM mf_statuses WHERE code = 'old'"])
        with self.assertRaises(Conflict):
            upgrade(d, db)
        self.assertEqual(names(), {"old": "Old", "open": "Open"})
        os.remove(os.path.join(d, "0003_retire_old.py"))
        path = make_migration(v1, "retire_old", d, empty=True)
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:  # named parameters, as in db.sql()
            f.write(text.replace("up = [\n]", "up = [\n"
                    "    db.RunSQL('UPDATE mf_tickets SET status_id = :new WHERE status_id = :old', new='open', old='old'),\n"
                    "    db.RunSQL('DELETE FROM mf_statuses WHERE code = :old', old='old'),\n]"))
        self.assertEqual(upgrade(d, db), ["0003_retire_old"])
        self.assertEqual(TicketV1.get(t.id).status_id, "open")
        self.assertEqual(names(), {"open": "Open"})
        # a schema change, up and down
        self.assertEqual(os.path.basename(make_migration(v2, "Add note", d)), "0004_add_note.py")
        self.assertIsNone(make_migration(v2, path=d))
        self.assertEqual(upgrade(d, db), ["0004_add_note"])
        self.assertEqual(diff(v2, db), same)
        TicketV2.where(id=t.id).update(note="n" * 50, title="x" * 100)           # new column, widened column
        TicketV2.create(title=None, status_id="open").delete()                     # now nullable
        TicketV2.where(id=t.id).update(title="t1")
        self.assertEqual(downgrade(d, db), ["0004_add_note"])
        self.assertEqual(diff(v1, db), same)
        self.assertEqual(TicketV1.get(t.id).title, "t1")
        with self.assertRaises(ValidationError):
            TicketV1.create(title=None, status_id="open")
        self.assertEqual(downgrade(d, db, to="base"), ["0003_retire_old", "0002_statuses", "0001_initial"])
        self.assertEqual(upgrade(d, db), ["0001_initial", "0002_statuses", "0003_retire_old", "0004_add_note"])
        self.assertEqual(names(), {"open": "Open"})
        with self.assertRaises(ValueError):                               # NOT NULL without a default
            make_migration([StatusV2, TicketV3], path=d)
        # a list of Migration objects takes down= too
        steps = [Migration("9001_py", RunPython(lambda db: StatusV2.using(db).create(code="x", name="X")),
                               down=[RunSQL("DELETE FROM mf_statuses WHERE code = 'x'")])]
        self.assertEqual(upgrade(steps, db), ["9001_py"])
        self.assertEqual(names()["x"], "X")
        self.assertEqual(downgrade(steps, db), ["9001_py"])
        self.assertNotIn("x", names())
        clear()

    def test_migration_file_edited_into_a_rename(self):
        db = self.db
        for tname in ("mf_ix", "orm_migrations"):
            if db._execute(db.dialect.columns_sql(), [tname]).rows:
                db.sql("DROP TABLE %s" % db.dialect.quote(tname)).run()
        d = os.path.join(tempfile.mkdtemp(), "migrations")
        make_migration([IxV1], path=d)
        upgrade(d, db)
        IxV1.create(a=1, b="x", name="keep")
        path = make_migration([IxV2], "two", d)
        with open(path) as f:
            up, down = f.read().split("down = [")
        for want in ("db.AddIndex(t_mf_ix, 'a'),", "db.DropIndex('mf_ix', 'b'),", "db.AlterColumn(t_mf_ix, 'a'),"):
            self.assertIn(want, up)
        # as generated, name -> title is a drop and an add: make it a rename in both directions
        up = up.replace("    db.CreateTables(t_mf_ix),\n", "").replace(
            "db.DropColumn('mf_ix', 'name')", "db.RenameColumn('mf_ix', 'name', 'title')")
        down = down.replace("    db.CreateTables(t_mf_ix_old),\n", "").replace(
            "db.DropColumn('mf_ix', 'title')", "db.RenameColumn('mf_ix', 'title', 'name')")
        self.assertIn("RenameColumn", up)
        self.assertIn("RenameColumn", down)
        with open(path, "w") as f:
            f.write(up + "down = [" + down)
        self.assertIsNone(make_migration([IxV2], path=d))            # the edited file still adds up to the models
        self.assertEqual(upgrade(d, db), ["0002_two"])
        self.assertEqual(IxV2.where().one().title, "keep")
        IxV2.create(a=2 ** 40).delete()                                   # the column is a BIGINT now
        self.assertEqual(downgrade(d, db), ["0002_two"])
        self.assertEqual(IxV1.where().one().name, "keep")
        self.assertEqual(downgrade(d, db, to="base"), ["0001_initial"])
        self.assertEqual(db._execute(db.dialect.columns_sql(), ["mf_ix"]).rows, [])
        self.assertEqual(upgrade(d, db), ["0001_initial", "0002_two"])
        for tname in ("mf_ix", "orm_migrations"):
            db.sql("DROP TABLE %s" % db.dialect.quote(tname)).run()

    def test_query_named_params(self):
        q = self.db.dialect.quote
        books = q("books")
        sql = "SELECT %s FROM %s WHERE author_id = :a AND title IN (:titles) AND title <> ':a' ORDER BY %s" % (
            q("title"), books, q("title"))
        self.assertEqual(self.db.sql(sql, a=self.ann, titles=["Go 100%", "Rust_book", "Zig"]).all(),
                         [{"title": "Go 100%"}, {"title": "Rust_book"}])   # instance -> its pk; list -> IN
        self.assertEqual(self.db.sql("SELECT COUNT(*) FROM %s WHERE title = :t" % books, t="x' OR '1'='1").scalar(),
                         0)                                                # values are bound, never pasted
        with self.assertRaises(ValueError):
            self.db.sql(sql, a=1).all()                                            # :titles missing
        with self.assertRaises(ValueError):
            self.db.sql(sql, a=1, titles=["x"], typo=2).all()                      # :typo not in the SQL
        with self.assertRaises(ValueError):
            self.db.sql(sql, a=1, titles=[]).all()
        one = "SELECT %s AS t, %s AS p FROM %s WHERE %s = :t" % (q("title"), q("pages"), books, q("title"))
        self.assertEqual(self.db.sql(one, t="Zig").first(), {"t": "Zig", "p": None})
        self.assertIsNone(self.db.sql(one, t="nope").first())
        self.assertIsNone(self.db.sql("SELECT %s FROM %s WHERE %s = :t" % (q("pages"), books, q("title")), t="nope").scalar())
        with self.assertRaises(MultipleFound):
            self.db.sql("SELECT %s FROM %s" % (q("title"), books)).one()
        with self.assertRaises(NotFound):
            self.db.sql(one, t="nope").one()
        self.assertEqual(self.db.sql(one, t="Zig").one()["t"], "Zig")
        with self.assertRaises(ValueError):
            self.db.sql(one, t="Zig").scalar()                                  # two columns
        with self.assertRaises(ValueError):                                # two columns both named "id"
            self.db.sql("SELECT b.%s, a.%s FROM %s b JOIN %s a ON a.%s = b.%s" % (
                q("id"), q("id"), books, q("authors"), q("id"), q("author_id"))).all()
        self.assertEqual(self.db.sql("UPDATE %s SET %s = :p WHERE %s = :a" % (books, q("pages"), q("author_id")),
                                         p=5, a=self.ann).run(), 2)            # writes return the rows changed

    def test_native_sql(self):
        db, q = self.db, self.db.dialect.quote
        stmt = db.sql("SELECT * FROM :t WHERE :c = :title", t=ident("books"), c=ident("books.title"), title="Zig")
        zig = stmt.as_(Book).one()                                         # rows as models, values converted
        self.assertEqual((type(zig), zig.title, zig.active, zig.author_id), (Book, "Zig", True, self.bob.pk))
        self.assertEqual(stmt.first()["title"], "Zig")                     # the statement can run again
        zig.pages = 7
        zig.save()                                                         # and the instance is a saved one
        self.assertEqual(Book.get(title="Zig").pages, 7)
        with self.assertRaises(ValueError):
            db.sql("SELECT 1 AS nope FROM :t", t=ident("books")).as_(Book).all()   # not a column of Book
        for bad in ("books; DROP TABLE books", 'a"b', "", 5):
            with self.assertRaises(ValueError):
                ident(bad)
        with self.assertRaises(TypeError):
            sql("SELECT 1").all()                                          # a fragment has no database
        # fragments: inside another statement, a model query and the builder
        lower = sql("lower(:c) = :v", c=ident("title"), v="zig")
        self.assertEqual(db.sql("SELECT COUNT(*) FROM :t WHERE :w AND :c IS NULL", t=ident("books"), w=lower,
                                c=ident("blurb")).scalar(), 1)
        self.assertEqual([b.title for b in Book.where(lower, active=True)], ["Zig"])
        self.assertEqual([b.title for b in Book.where(lower | (Book.title == "Go 100%")).order(sql("lower(title) DESC"))],
                         ["Zig", "Go 100%"])
        by_column = sql("lower(:c) = :v", c=Book.author.name, v="bob")     # a model's column inside a fragment
        length = "length"
        self.assertEqual(Book.where(by_column).select(Book.title, n=sql(length + "(:c)", c=Book.title)).all(),
                         [{"title": "Zig", "n": 3}])
        rows = db.table("books").select("title", sql(length + "(title) AS n")).where(lower).all()
        self.assertEqual(rows, [{"title": "Zig", "n": 3}])
        self.assertEqual(db.table("books").where(sql(length + "(title)") == 3).count(), 1)
        self.assertEqual(db.sql({"nope": "SELECT 2", "*": "SELECT COUNT(*) FROM :t"}, t=ident("authors")).scalar(), 2)
        with self.assertRaises(ValueError):
            db.sql({"nope": "SELECT 2"}).scalar()                          # nothing for this database
        with db.connection() as raw:                                       # the driver's own connection
            cur = raw.cursor()
            cur.execute("SELECT COUNT(*) FROM %s" % q("authors"))
            self.assertEqual(cur.fetchone()[0], 2)
            cur.close()

    def test_bind(self):
        class Loose(Model):
            __table__ = "loose_test"
            name: str
        with self.assertRaisesRegex(RuntimeError, r"Loose is not bound to a database: call db.bind\(Loose\)"):
            Loose.all()
        with self.assertRaises(RuntimeError):
            Loose(name="x").save()
        with self.assertRaises(RuntimeError):
            upgrade([], None)                                          # the runner needs the database
        other = Database(self.url)
        other.bind(Loose)
        self.assertIs(Loose._meta.db, other)
        self.assertEqual(other.models, [Loose])
        other.bind(Loose)
        with self.assertRaises(TypeError):
            other.bind([Loose])                                            # models, not a list of them
        self.assertEqual(other.models, [Loose])                            # binding twice adds it once
        self.assertIs(Book._meta.m2m["labels"].through._meta.db, self.db)  # link tables are bound with their model
        self.assertEqual(Loose.using(self.db).where().sql()[0], 'SELECT t0.%s, t0.%s FROM %s t0' % (
            self.db.dialect.quote("id"), self.db.dialect.quote("name"), self.db.dialect.quote("loose_test")))
        other.close()

    def test_preconditions(self):
        db, q = self.db, self.db.dialect.quote
        for tname in ("mf_pre", "orm_migrations"):
            if db._execute(db.dialect.columns_sql(), [tname]).rows:
                db.sql("DROP TABLE %s" % q(tname)).run()
        migrate([PRE], db)  # the database already has the table that 0001 creates
        count = "SELECT COUNT(*) FROM %s" % q("mf_pre")
        steps = [
            Migration("0001_create", CreateTables(PRE), down=[DropTable("mf_pre")],
                          pre=[Not(TableExists("mf_pre"))], on_fail="mark_ran"),
            Migration("0002_later", RunSQL("SELECT nope"), pre=[lambda db: False], on_fail="skip"),
            Migration("0003_fill", RunSQL("INSERT INTO %s (%s) VALUES (1)" % (q("mf_pre"), q("n"))),
                          down=[RunSQL("DELETE FROM %s" % q("mf_pre"))],
                          pre=[ColumnExists(PRE, "n"), SQLCheck(count, 0)]),
            Migration("0004_halt", RunSQL("SELECT nope"), pre=[SQLCheck(count, 0)]),
        ]
        self.assertEqual(upgrade(steps[:3], db), ["0001_create", "0003_fill"])
        self.assertEqual(upgrade(steps[:3], db), [])                      # 0002 stays pending
        self.assertEqual(list(upgrade(steps[:3], db, dry_run=True)), ["0002_later"])
        self.assertEqual(db.sql(count).scalar(), 1)
        with self.assertRaises(PreconditionFailed):
            upgrade(steps, db)
        self.assertNotIn("0004_halt", _applied(db))
        self.assertEqual(downgrade(steps, db, dry_run=True, to="base"),
                         {"0003_fill": ["DELETE FROM %s" % q("mf_pre")], "0001_create": []})
        self.assertEqual(downgrade(steps, db, to="base"), ["0003_fill", "0001_create"])
        self.assertEqual(db.sql(count).scalar(), 0)                     # the table 0001 never made is kept
        self.assertEqual(_applied(db), {})
        with self.assertRaises(ValueError):
            Migration("x", on_fail="warn")
        for tname in ("mf_pre", "orm_migrations"):
            db.sql("DROP TABLE %s" % q(tname)).run()

    def test_errors_are_one_tree(self):
        for e in (NotFound, MultipleFound, Conflict, Unavailable, NotLoaded, PreconditionFailed, ValidationError,
                  Book.NotFound, Book.MultipleFound):
            self.assertTrue(issubclass(e, DbError), e)
        self.assertTrue(issubclass(Book.NotFound, NotFound) and not issubclass(Book.NotFound, Author.NotFound))
        self.assertEqual(Book.NotFound.__qualname__, "Book.NotFound")
        with self.assertRaises(NotFound):
            self.db.table("books").where(id=0).one()
        with self.assertRaises(MultipleFound):
            self.db.table("books").one()
        with self.assertRaises(ValueError):
            Book(author=self.ann).save()                                   # still a ValueError to old handlers
        gone = Database("sqlite:///" + os.path.join(tempfile.mkdtemp(), "no", "such", "dir", "x.db"))
        with self.assertRaisesRegex(Unavailable, "cannot connect"):       # the driver's own error does not leak
            gone.sql("SELECT 1").scalar()
        with self.assertRaisesRegex(Unavailable, "recent connect failure"):
            gone.sql("SELECT 1").scalar()
        with self.assertRaises(ValueError):
            Database("nosuchdb://h/d")

    def test_transactions(self):
        with self.assertRaises(RuntimeError):
            with self.db.transaction():
                Publisher.create(name="Gone")
                raise RuntimeError
        self.assertFalse(Publisher.where(name="Gone").exists())
        with self.db.transaction():
            Publisher.create(name="Kept")
            try:
                with self.db.transaction():
                    Publisher.create(name="Inner")
                    raise ValueError
            except ValueError:
                pass
        self.assertTrue(Publisher.where(name="Kept").exists())
        self.assertFalse(Publisher.where(name="Inner").exists())

    def test_insert_many(self):
        objs = Publisher.insert(*(Publisher(name="P%d" % i) for i in range(50)))
        self.assertTrue(all(o.pk for o in objs))
        self.assertEqual(Publisher.where(Publisher.name.startswith("P")).count(), 50)
        books = Book.insert(Book(title="one", author=self.bob), {"title": "two", "author": self.bob})   # auto_now fields
        self.assertTrue(all(b.updated and b.pk for b in books))
        self.assertEqual(Book.get(title="two").author_id, self.bob.pk)
        with self.assertRaises(ValidationError):
            Book.insert(Book(title="ok", author=self.bob), Book(author=self.bob))
        self.assertFalse(Book.where(title="ok").exists())                  # all or none
        with self.assertRaises(TypeError):
            Book.insert(self.ann)

    def test_injection_attempts(self):
        evil = "x'; DROP TABLE books; --"
        self.assertEqual(Book.where(title=evil).all(), [])
        Book.create(title=evil, author=self.bob)
        self.assertEqual(Book.get(title=evil).title, evil)
        for bad in ({"title; DROP TABLE books": 1}, {"title) OR (1=1": 1}):
            with self.assertRaises(ValueError):
                Book.where(**bad).all()
            with self.assertRaises(ValueError):
                self.db.table("books").where(**bad).all()
        with self.assertRaises(ValueError):
            Book.where().order("title; DROP TABLE books").all()
        with self.assertRaises(AttributeError):
            fn.__getattr__("lower(x); DROP TABLE books; --")
        self.assertEqual(Book.where().count(), 4)

    # -- model class methods, upsert ------------------------------------------------------
    def test_query_methods_live_on_the_class(self):
        with self.assertRaises(AttributeError):
            self.ann.where(name="Bob")   # would read as a query about this row
        with self.assertRaises(AttributeError):
            self.ann.create(name="x")
        self.assertEqual(len(Book.all()), 3)
        self.assertEqual(Book.using(self.db).where(title="Zig").count(), 1)

    def test_upsert(self):
        A = Author
        joined = self.ann.joined
        a = A.upsert({"email": "ann@x.io", "name": "Ann B."}, conflict=[A.email])         # match: updates name only
        self.assertEqual((a.pk, a.name, a.joined, a.publisher_id), (self.ann.pk, "Ann B.", joined, self.pub.pk))
        c = A.upsert({"email": "cy@x.io", "name": "Cy"}, conflict=[A.email])              # no match: inserts
        self.assertEqual((A.where().count(), A.get(email="cy@x.io").pk), (3, c.pk))
        same = A.upsert({"email": "cy@x.io", "name": "ignored"}, conflict=["email"], update=())
        self.assertEqual((same.pk, same.name), (c.pk, "Cy"))
        a = A.upsert({"email": "ann@x.io", "name": "not set", "publisher": None}, conflict=[A.email],
                     update=[A.publisher])
        self.assertEqual((a.name, a.publisher_id), ("Ann B.", None))
        with self.assertRaises(ValidationError):
            A.upsert({"email": "d@x.io"}, conflict=[A.email])                            # name is required
        with self.assertRaises(ValueError):
            A.upsert({"email": "d@x.io", "name": "D"}, conflict=["nope"])
        with self.assertRaises(ValueError):
            A.upsert({"email": "d@x.io", "name": "D"}, conflict=[Book.title])
        with self.assertRaisesRegex(ValueError, "no unique key"):
            A.upsert({"email": "d@x.io", "name": "D"}, conflict=[A.name])               # name is not unique
        self.assertEqual(A.upsert({"id": c.pk, "email": "cy@x.io", "name": "Cy 2"}, conflict=[A.id]).name, "Cy 2")
        lab = Label.upsert({"name": "py"}, conflict=[Label.name])
        self.assertEqual(Label.upsert({"name": "py"}, conflict=[Label.name]).pk, lab.pk)   # nothing to update

    # -- query builder ----------------------------------------------------------------------
    def test_table_queries(self):
        db = self.db
        books = db.table("books b")
        q = (books.join("authors a", on="a.id = b.author_id").select("a.name", n=fn.count(), top=fn.max(ident("b.pages")))
             .having(fn.count() >= 1).order("-n"))
        self.assertEqual([(r["name"], r["n"], r["top"]) for r in q.all()], [("Ann", 2, 300), ("Bob", 1, None)])
        self.assertEqual(q.count(), 2)
        self.assertEqual(q.first()["name"], "Ann")
        self.assertEqual(q.having(fn.count() > 1).scalar(), "Ann")
        authors = db.table("authors a")
        rows = (books.join(authors, on=authors["id"] == books["author_id"])
                .left_join("publishers p", on="p.id = a.publisher_id").where(authors["name"] == "Bob")
                .select("b.title", "p.name AS publisher").all())
        self.assertEqual(rows, [{"title": "Zig", "publisher": None}])
        base = db.table("books").select("title")
        self.assertEqual([r["title"] for r in base.where((ident("pages") >= 200) | ident("title").startswith("Z"))
                          .order("title")], ["Rust_book", "Zig"])
        self.assertEqual(base.where(ident("title").icontains("go"), author_id=self.ann).scalar(), "Go 100%")
        self.assertEqual(base.order("title").limit(1).offset(1).scalar(), "Rust_book")
        self.assertEqual(base.order("-title").first(), {"title": "Zig"})
        self.assertEqual(base.count(), 3)                                    # earlier chains did not change base
        self.assertEqual(db.table("labels").first(), None)
        self.assertFalse(db.table("labels").exists())
        zig = db.table("books").where(id=self.b3.pk).one()                   # typed by the model on that table
        self.assertEqual((zig["title"], zig["price"], zig["isbn"], zig["active"]),
                         ("Zig", decimal.Decimal("7.99"), self.b3.isbn, True))
        self.assertEqual(db.table("books").distinct().where(id=self.b3.pk).all()[0]["title"], "Zig")
        typed = db.table("books b")                                          # and values go in as the model's would
        self.assertEqual(typed.where(typed["price"] == decimal.Decimal("7.99"), isbn=self.b3.isbn).count(), 1)
        self.assertEqual(typed.where(typed["price"].in_([decimal.Decimal("7.99")])).select("b.price").scalar(),
                         decimal.Decimal("7.99"))
        for bad in ("title; DROP TABLE books", "a.b.c", "(SELECT 1)", "* x"):
            with self.assertRaises(ValueError):
                db.table("books").select(bad).all()
        with self.assertRaises(ValueError):
            db.table("books; DROP TABLE books")
        with self.assertRaises(ValueError):
            books.join("authors a", on="a.id = b.author_id OR 1=1").all()
        with self.assertRaises(TypeError):
            Book.where().join("authors a", on="a.id = b.author_id")          # a model follows its relations
        with self.assertRaises(ValueError):
            db.table("books").where(Book.title == "x").all()                 # a model's column in a table query
        self.assertEqual(Book.where().count(), 3)

    def test_table_writes(self):
        db = self.db
        labels = db.table("labels")
        self.assertEqual(labels.insert({"name": "a"}, {"name": "b"}), 2)
        self.assertEqual(labels.insert(name="c"), 1)
        self.assertEqual([l.name for l in Label.where().order(Label.name)], ["a", "b", "c"])
        labels.upsert({"name": "a"}, conflict=["name"], update=())             # already there: kept
        self.assertEqual(Label.where().count(), 3)
        with self.assertRaises(Conflict):
            labels.insert(name="a")
        db.table("publishers").upsert({"name": "Acme", "id": self.pub.pk}, conflict=["name"])   # sets id, same
        db.table("publishers").upsert({"name": "New"}, conflict=["name"])
        self.assertEqual(Publisher.where().count(), 2)
        books = db.table("books")
        n = books.where(author_id=self.ann.pk).update(pages=ident("pages") * 2, active=False)
        self.assertEqual(n, 2)
        self.assertEqual(Book.get(self.b1.pk).pages, 200)
        self.assertEqual(books.where(ident("title").in_(["Zig", "nope"])).update({"blurb": "x"}), 1)
        self.assertEqual(books.where(title="Go 100%").update(price=decimal.Decimal("1.25"), tags=["a", "b"]), 1)
        self.assertEqual(books.insert(title="raw", price=decimal.Decimal("2.5"), author_id=self.bob, active=True,
                                      tags={"k": 1}, isbn=uuid.uuid4(), updated=dt.datetime.now(UTC)), 1)
        got = Book.get(title="raw")                                            # a model reads what the table wrote
        self.assertEqual((got.price, got.tags, Book.get(self.b1.pk).tags), (decimal.Decimal("2.50"), {"k": 1}, ["a", "b"]))
        self.assertEqual(books.where(title="raw").delete(), 1)
        self.assertEqual(books.where(blurb="x").delete(), 1)
        self.assertEqual(Book.where().count(), 2)
        with self.assertRaises(ValueError):
            books.where(id=1).update()                                         # nothing to set
        with self.assertRaises(ValueError):
            labels.insert()                                                    # no rows
        with self.assertRaises(TypeError):
            books.where(id=1).limit(1).delete()

@needs_pg
class Integration(unittest.TestCase):
    def test_threads_and_server_json(self):
        import threading
        from hayabusa import Hayabusa
        db = Database("postgresql://postgres@127.0.0.1:5433/postgres")
        bind_all(db)
        drop_tables(MODELS, db)
        migrate(MODELS, db)
        a = Author.create(name="T", email="t@x")
        errors = []

        def work(i):
            try:
                for j in range(20):
                    Book.create(title="b%d-%d" % (i, j), price="1.10", author=a)
                    Book.where(Book.title.startswith("b%d-" % i)).count()
            except Exception as e:  # each thread must get its own connection
                errors.append(e)
            finally:
                db.close()
        ts = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errors, [])
        self.assertEqual(Book.where().count(), 160)
        app = Hayabusa()
        app.get("/b", lambda c: c.json(Book.where().order(Book.id).select(
            Book.title, Book.price, Book.isbn, Book.updated, author__name=Book.author.name).first()))
        app.get("/obj", lambda c: c.json(Book.where().first()))
        st, _, body = app.request("/b")
        import json
        d = json.loads(body)
        self.assertEqual((st, d["price"], d["author__name"]), (200, "1.10", "T"))
        uuid.UUID(d["isbn"])
        dt.datetime.fromisoformat(d["updated"])
        self.assertEqual(app.request("/obj")[0], 200)
        drop_tables(MODELS, db)
        db.close()


class ConnectionLimitTests(unittest.TestCase):
    """?max_connections=N: a process opens at most N connections, whatever its thread count"""

    def run_threads(self, db, n, fn):
        import threading
        errors = []

        def work(i):
            try:
                fn(i)
            except Exception as e:
                errors.append(e)
        ts = [threading.Thread(target=work, args=(i,)) for i in range(n)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        return errors

    def check_limit(self, url, sep):
        db = Database(url + sep + "max_connections=3&pool_timeout=60")  # a slow disk (Windows CI) must not turn waiting into failure
        self.addCleanup(db.close_idle)
        db.sql("DROP TABLE IF EXISTS lim_t").run()
        db.sql("CREATE TABLE lim_t (n integer)").run()
        seen, most = set(), [0]

        def fn(i):
            for j in range(15):
                with db.transaction():  # the connection must stay this thread's for the whole block
                    c = db._tl.h.c
                    seen.add(id(c))
                    most[0] = max(most[0], len(db._held))
                    db.sql("INSERT INTO lim_t (n) VALUES (:n)", n=i).run()
                    self.assertIs(db._tl.h.c, c)
                db.sql("SELECT COUNT(*) FROM lim_t").scalar()
        self.assertEqual(self.run_threads(db, 12, fn), [])
        self.assertEqual(db.sql("SELECT COUNT(*) FROM lim_t").scalar(), 180)
        self.assertLessEqual(most[0], 3)
        self.assertLessEqual(len(seen), 3)  # connections are reused, not reopened
        self.assertFalse([h for h in db._held if h.busy])
        db.sql("DROP TABLE lim_t").run()
        return db

    def test_sqlite(self):
        import tempfile
        self.check_limit("sqlite:///" + os.path.join(tempfile.mkdtemp(), "lim.db").replace(os.sep, "/"), "?").close()

    @needs_pg
    def test_postgres(self):
        db = self.check_limit("postgresql://postgres@127.0.0.1:5433/postgres", "?")
        pids = set()
        self.assertEqual(self.run_threads(db, 12, lambda i: pids.add(db.sql("SELECT pg_backend_pid()").scalar())), [])
        self.assertLessEqual(len(pids), 3)  # counted by the server

    def test_close_idle_preserves_active_connections_and_allows_reuse(self):
        import sqlite3
        db = Database("sqlite:///:memory:?max_connections=2")
        self.addCleanup(db.close_idle)
        idle = []

        def other(i):
            with db.connection() as c:
                idle.append(c)

        with db.transaction():
            self.assertEqual(self.run_threads(db, 1, other), [])
            self.assertEqual(db.pool_stats()["connections"], 2)
            db.close_idle()
            db.close_idle()
            self.assertEqual(db.pool_stats()["connections"], 1)
            with self.assertRaises(sqlite3.ProgrammingError):
                idle[0].execute("SELECT 1")
            self.assertEqual(db.sql("SELECT 1").scalar(), 1)
        db.close_idle()
        self.assertEqual(db.pool_stats()["connections"], 0)
        self.assertEqual(db.sql("SELECT 2").scalar(), 2)

    @needs_pg
    def test_retired_pool_closes_postgres_connections(self):
        import gc
        db = Database("postgresql://postgres@127.0.0.1:5433/postgres?max_connections=2")
        connections = []

        def capture(i):
            with db.connection() as c:
                connections.append(c)
        self.assertEqual(self.run_threads(db, 2, capture), [])
        self.assertEqual(len(connections), 2)
        self.assertTrue(all(not c.closed for c in connections))
        del db
        gc.collect()
        self.assertTrue(all(c.closed for c in connections))

    def test_no_connection_is_used_by_two_threads_at_once(self):
        # many more threads than connections, taking each other's over without a lock on the owner's side
        path = os.path.join(tempfile.mkdtemp(), "race.db").replace(os.sep, "/")
        db = Database("sqlite:///%s?max_connections=3&pool_timeout=30" % path)
        in_use, clash = set(), []

        def fn(i):
            for j in range(300):
                with db._pin():
                    c = id(db._tl.h.c)
                    if c in in_use:
                        clash.append(c)
                    in_use.add(c)
                    time.sleep(0)  # let another thread run while this one holds it
                    in_use.discard(c)
        self.assertEqual(self.run_threads(db, 24, fn), [])
        self.assertEqual(clash, [])
        self.assertLessEqual(len(db._held), 3)
        self.assertEqual(db.sql("SELECT 1").scalar(), 1)
        db.close()

    def test_server_databases_are_capped_by_default(self):
        from hayabusa.db.pool import MAX_CONNECTIONS
        self.assertEqual(Database("postgresql://h/d")._max, MAX_CONNECTIONS)
        self.assertEqual(Database("postgresql://h/d?max_connections=0")._max, 0)  # one per thread, as before
        self.assertEqual(Database("sqlite://")._max, 0)

    def test_default_cap_is_split_across_workers(self):
        from hayabusa.db.pool import MAX_CONNECTIONS
        old = os.environ.pop("HAYABUSA_WORKERS", None)
        try:
            db = Database("postgresql://h/d")  # made at import, before serve() sets the worker count
            os.environ["HAYABUSA_WORKERS"] = "4"
            db._forget()  # as in each forked worker
            self.assertEqual(db._max, MAX_CONNECTIONS // 4)
            self.assertEqual(Database("postgresql://h/d")._max, MAX_CONNECTIONS // 4)  # made in a worker
            os.environ["HAYABUSA_WORKERS"] = "1000"
            self.assertEqual(Database("postgresql://h/d")._max, 1)
            pinned = Database("postgresql://h/d?max_connections=7")
            pinned._forget()
            self.assertEqual(pinned._max, 7)  # an explicit value is kept
        finally:
            os.environ.pop("HAYABUSA_WORKERS", None)
            if old is not None:
                os.environ["HAYABUSA_WORKERS"] = old

    def test_waits_then_fails_when_every_connection_is_in_use(self):
        import tempfile
        import threading
        path = os.path.join(tempfile.mkdtemp(), "lim.db").replace(os.sep, "/")
        db = Database("sqlite:///%s?max_connections=1&pool_timeout=0.3" % path)
        inside, leave = threading.Event(), threading.Event()

        def hold():
            with db.transaction():
                inside.set()
                leave.wait(5)
        t = threading.Thread(target=hold)
        t.start()
        inside.wait(5)
        with self.assertRaises(DbError):
            db.sql("SELECT 1").scalar()
        threading.Timer(0.1, leave.set).start()  # freed while we wait: the query goes through
        self.assertEqual(db.sql("SELECT 1").scalar(), 1)
        t.join()
        self.assertEqual(db.sql("SELECT 1").scalar(), 1)  # and a connection whose thread has ended is taken over


    def test_a_dropped_connection_reconnects_in_its_own_place(self):
        path = os.path.join(tempfile.mkdtemp(), "own.db").replace(os.sep, "/")
        db = Database("sqlite:///%s?max_connections=1&pool_timeout=3" % path)
        with db._pin():  # the place stays reserved while in use
            db.close()
            t = time.monotonic()
            self.assertEqual(db.sql("SELECT 1").scalar(), 1)
            self.assertLess(time.monotonic() - t, 1)

    def check_left_open(self, url):
        # a BEGIN by hand, never committed: rolled back as the connection goes back, so the next user (another
        # thread on the shared connection, or this thread's next request) sees no uncommitted row and no lock
        db = Database(url)
        db.sql("DROP TABLE IF EXISTS open_t").run()
        db.sql("CREATE TABLE open_t (n integer)").run()

        def leave_open(i):
            with self.assertRaises(DbError):
                db.execute_raw("BEGIN")
            db.sql("INSERT INTO open_t (n) VALUES (1)").run()  # autocommits: the BEGIN is gone
            with self.assertRaises(DbError), db.connection() as raw:
                cur = raw.cursor()
                cur.execute("BEGIN")
                cur.execute("INSERT INTO open_t (n) VALUES (2)")
        self.assertEqual(self.run_threads(db, 1, leave_open), [])
        self.assertEqual(self.run_threads(db, 1, lambda i: self.assertEqual(
            db.sql("SELECT n FROM open_t").all(), [{"n": 1}])), [])
        with db.transaction():  # the right way still works, nested too
            db.sql("INSERT INTO open_t (n) VALUES (3)").run()
            with db.transaction():
                db.sql("INSERT INTO open_t (n) VALUES (4)").run()
        self.assertEqual(db.sql("SELECT COUNT(*) FROM open_t").scalar(), 3)
        db.sql("DROP TABLE open_t").run()
        db.close()

    def test_a_transaction_left_open_is_rolled_back_sqlite(self):
        path = os.path.join(tempfile.mkdtemp(), "open.db").replace(os.sep, "/")
        self.check_left_open("sqlite:///" + path)  # one connection per thread
        self.check_left_open("sqlite:///%s?max_connections=1" % path)  # shared

    @needs_pg
    def test_a_transaction_left_open_is_rolled_back_postgres(self):
        self.check_left_open("postgresql://postgres@127.0.0.1:5433/postgres?max_connections=1")

    @unittest.skipUnless(OTHER["mysql"], "set HAYABUSA_TEST_MYSQL")
    def test_a_transaction_left_open_is_rolled_back_mysql(self):
        self.check_left_open(OTHER["mysql"] + ("&" if "?" in OTHER["mysql"] else "?") + "max_connections=1")

    @needs_pg
    def test_set_local_stays_with_its_transaction(self):
        # per-request settings for row-level security: set_config(..., true) lasts until the transaction ends, and the
        # transaction keeps its connection, so 40 threads on 2 connections never see each other's value
        db = Database("postgresql://postgres@127.0.0.1:5433/postgres?max_connections=2&pool_timeout=60")
        self.addCleanup(db.close_idle)
        wrong = []

        def fn(i):
            for j in range(10):
                with db.transaction():
                    db.sql("SELECT set_config('app.uid', :u, true)", u=str(i)).scalar()
                    time.sleep(0)
                    if db.sql("SELECT current_setting('app.uid')").scalar() != str(i):
                        wrong.append(i)
                if db.sql("SELECT current_setting('app.uid', true)").scalar() not in (None, ""):
                    wrong.append(i)  # outside a transaction no value is left behind
        self.assertEqual(self.run_threads(db, 40, fn), [])
        self.assertEqual(wrong, [])
        db.close()

@needs_pg
class MigrationLockTests(unittest.TestCase):
    def test_servers_that_migrate_at_once_take_turns(self):
        import threading
        url = "postgresql://postgres@127.0.0.1:5433/postgres"
        setup = Database(url)
        for tname in ("lock_t", "orm_migrations"):
            setup.sql("DROP TABLE IF EXISTS %s" % tname).run()
        running, overlap = [0], [0]

        def slow(db):
            running[0] += 1
            overlap[0] = max(overlap[0], running[0])
            time.sleep(0.4)
            db.sql("CREATE TABLE lock_t (n integer)").run()  # a second run would fail here
            running[0] -= 1
        steps = [Migration("0001_slow", RunPython(slow))]
        applied, errors = [], []

        def server():  # its own Database: separate connections, like separate servers
            db = Database(url)
            try:
                applied.extend(upgrade(steps, db))
            except Exception as e:
                errors.append(e)
            finally:
                db.close()
        ts = [threading.Thread(target=server) for _ in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual((errors, applied, overlap[0]), ([], ["0001_slow"], 1))
        self.assertTrue(setup.sql("SELECT pg_try_advisory_lock(4841424142555341)").scalar())  # released at the end
        setup.sql("SELECT pg_advisory_unlock(4841424142555341)").run()
        for tname in ("lock_t", "orm_migrations"):
            setup.sql("DROP TABLE IF EXISTS %s" % tname).run()
        setup.close()


class SQLiteHardeningTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.url = "sqlite:///" + os.path.join(self.dir, "h.db")

    def test_renaming_a_referenced_table_keeps_its_foreign_keys(self):
        db = Database(self.url)
        db.sql("CREATE TABLE rn_a (id INTEGER PRIMARY KEY)").run()
        db.sql("CREATE TABLE rn_b (id INTEGER PRIMARY KEY, a_id INTEGER REFERENCES rn_a (id))").run()
        db.sql("INSERT INTO rn_a VALUES (1)").run()
        db.sql("INSERT INTO rn_b VALUES (1, 1)").run()
        upgrade([Migration("0001_rename", RenameTable("rn_a", "rn_w"))], db)
        db.sql("INSERT INTO rn_b VALUES (2, 1)").run()  # was: no such table: main.rn_a
        self.assertEqual(db.sql("SELECT count(*) FROM rn_b").scalar(), 2)
        db.close()

    def test_idle_connection_that_died_is_replaced(self):
        from hayabusa.db import pool
        for opts in ("", "?max_connections=2"):
            db = Database(self.url + opts)
            self.assertEqual(db.sql("SELECT 1").scalar(), 1)
            h = db._tl.h
            h.c.close()  # stands for a database restart while the connection sat idle
            h.used -= pool.IDLE_PING + 1
            self.assertEqual(db.sql("SELECT 2").scalar(), 2)
            db.close()

    def test_close_inside_a_pooled_transaction_does_not_go_on_in_autocommit(self):
        db = Database(self.url + "?max_connections=2")
        db.sql("CREATE TABLE cl (n INTEGER)").run()
        with self.assertRaises(Unavailable):
            with db.transaction():
                db.sql("INSERT INTO cl VALUES (1)").run()
                db.close()
                db.sql("INSERT INTO cl VALUES (2)").run()  # was committed by itself
        self.assertEqual(db.sql("SELECT count(*) FROM cl").scalar(), 0)
        db.close()

    def test_mysql_error_text_is_not_taken_for_a_lost_connection(self):
        from hayabusa.db.pool import _is_disconnect
        OperationalError = type("OperationalError", (Exception,), {})
        self.assertFalse(_is_disconnect(OperationalError(1292, "Truncated incorrect DOUBLE value: 'closed'")))
        self.assertTrue(_is_disconnect(OperationalError(1053, "Server shutdown in progress")))
        self.assertTrue(_is_disconnect(OperationalError(2006, "MySQL server has gone away")))
        self.assertTrue(_is_disconnect(type("InterfaceError", (Exception,), {})(0, "")))
        self.assertTrue(_is_disconnect(OperationalError("server closed the connection unexpectedly")))

    def test_mysql_shutdown_discards_connection_without_replaying_write(self):
        from unittest.mock import Mock
        OperationalError = type("OperationalError", (Exception,), {})
        db = Database("mysql://localhost/test?max_connections=1")
        broken = Mock(broken=False, closed=False, server_status=0)
        execute = broken.cursor.return_value.execute
        execute.side_effect = OperationalError(1053, "Server shutdown in progress")
        db._open = Mock(return_value=broken)
        with self.assertRaises(Unavailable):
            db.sql("INSERT INTO orders VALUES (1)").run()
        execute.assert_called_once()
        broken.close.assert_called_once()
        self.assertEqual(db.pool_stats()["connections"], 0)

    def test_read_then_write_transactions_wait_for_each_other(self):
        import threading
        db = Database(self.url + "?timeout=10")
        db.sql("CREATE TABLE acct (id INTEGER PRIMARY KEY, bal INTEGER)").run()
        db.sql("INSERT INTO acct VALUES (1, 0)").run()
        errors = []

        def add_one():
            try:
                for _ in range(20):
                    with db.transaction():
                        bal = db.sql("SELECT bal FROM acct WHERE id = 1").scalar()
                        time.sleep(0.001)
                        db.sql("UPDATE acct SET bal = :b WHERE id = 1", b=bal + 1).run()
            except Exception as e:
                errors.append(e)
        ts = [threading.Thread(target=add_one) for _ in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual((errors, db.sql("SELECT bal FROM acct").scalar()), ([], 80))

    def test_error_text_mentioning_closed_does_not_end_the_transaction(self):
        db = Database(self.url)
        db.sql("CREATE TABLE logs (msg TEXT)").run()
        with self.assertRaises(RuntimeError):
            with db.transaction():
                db.sql("INSERT INTO logs VALUES ('A')").run()
                with self.assertRaises(DbError):
                    db.sql("SELECT closed FROM logs").all()  # "no such column: closed"
                db.sql("INSERT INTO logs VALUES ('B')").run()
                raise RuntimeError
        self.assertEqual(db.sql("SELECT COUNT(*) FROM logs").scalar(), 0)

    def test_failed_commit_rolls_back_and_frees_the_connection(self):
        import sqlite3
        db = Database(self.url + "?journal_mode=delete&timeout=0.2")
        db.sql("CREATE TABLE t (x INTEGER)").run()
        reader = sqlite3.connect(os.path.join(self.dir, "h.db"), isolation_level=None)
        with self.assertRaises(DbError):
            with db.transaction():
                db.sql("INSERT INTO t VALUES (1)").run()
                reader.execute("BEGIN")
                reader.execute("SELECT * FROM t").fetchall()  # a shared lock: COMMIT cannot write
        reader.execute("COMMIT")
        with db.transaction():  # not stuck inside the failed one
            db.sql("INSERT INTO t VALUES (2)").run()
        self.assertEqual(reader.execute("SELECT x FROM t").fetchall(), [(2,)])
        reader.close()

    def test_rebuild_keeps_extra_columns_and_indexes_or_refuses(self):
        from hayabusa.db import AddIndex

        class B1(Model):
            __table__ = "rb_books"
            title: str = col(max_length=50)
            isbn: str | None
            legacy: str | None

        class B2(Model):
            __table__ = "rb_books"
            title: str = col(max_length=200)
            isbn: str | None
        db = Database(self.url)
        db.bind(B1)
        migrate([B1], db)
        B1.create(title="Go", isbn="1", legacy="keep me")
        db.bind(B2)
        upgrade([Migration("0001_ux", AddIndex(B2, "isbn", unique=True))], db)
        with self.assertRaises(ValueError):  # "legacy" would be deleted
            upgrade([Migration("0002_alter", AlterColumn(B2, "title"))], db)
        self.assertEqual(db.sql("SELECT legacy FROM rb_books").scalar(), "keep me")
        upgrade([Migration("0002_drop", DropColumn("rb_books", "legacy")),
                 Migration("0003_alter", AlterColumn(B2, "title"))], db)
        with self.assertRaises(Conflict):  # the unique index made by AddIndex survived the rebuild
            B2.create(title="dup", isbn="1")

    def test_rebuild_keeps_triggers_and_works_with_views(self):
        class V1(Model):
            __table__ = "rv_items"
            name: str = col(max_length=50)
            gone: str | None = col(unique=True)

        class V2(Model):
            __table__ = "rv_items"
            name: str = col(max_length=200)
        db = Database(self.url)
        db.bind(V1)
        migrate([V1], db)
        db.execute_raw("CREATE TABLE rv_log (name TEXT)")
        db.execute_raw("CREATE VIEW rv_names AS SELECT name FROM rv_items")
        db.execute_raw("CREATE TRIGGER rv_ins AFTER INSERT ON rv_items BEGIN INSERT INTO rv_log VALUES (new.name); END")
        db.bind(V2)  # a unique column: dropped by a rebuild, then a rebuild by AlterColumn
        upgrade([Migration("0001_drop", DropColumn("rv_items", "gone")),
                 Migration("0002_alter", AlterColumn(V2, "name"))], db)  # the rename once failed on the view
        V2.create(name="a")
        self.assertEqual(db.sql("SELECT name FROM rv_log").scalar(), "a")  # the trigger once vanished
        self.assertEqual(db.sql("SELECT name FROM rv_names").scalar(), "a")

    def test_unique_and_foreign_key_columns_can_be_added_and_dropped(self):
        class Shelf(Model):
            __table__ = "ud_shelves"
            name: str

        class Book1(Model):
            __table__ = "ud_books"
            title: str

        class Book2(Model):
            __table__ = "ud_books"
            title: str
            isbn: str | None = col(unique=True)
            shelf: Shelf | None = ref(on_delete="SET NULL")
        db = Database(self.url)
        db.bind(Shelf, Book1)
        migrate([Shelf, Book1], db)
        Book1.create(title="a")
        last = Book1.create(title="b")
        Book1.get(last.id).delete()
        db.bind(Book2)
        migrate([Shelf, Book2], db)  # ADD COLUMN ... UNIQUE is refused by SQLite
        s = Shelf.create(name="top")
        Book2.create(title="c", isbn="1", shelf=s)
        with self.assertRaises(Conflict):
            Book2.create(title="d", isbn="1")
        upgrade([Migration("0001", DropColumn("ud_books", "isbn"), DropColumn("ud_books", "shelf_id")),
                 Migration("0002", DropColumn("ud_books", "title"))], db)
        cols = [r["name"] for r in db.sql("PRAGMA table_info(ud_books)").all()]
        self.assertEqual(cols, ["id"])
        self.assertEqual(db.sql("SELECT count(*) FROM ud_books").scalar(), 2)
        db.sql("INSERT INTO ud_books DEFAULT VALUES").run()  # AUTOINCREMENT does not hand out a deleted key again
        self.assertEqual(db.sql("SELECT max(id) FROM ud_books").scalar(), last.id + 2)

    def test_dry_runs_change_nothing(self):
        db = Database(self.url)
        plan = upgrade([Migration("0001", RunSQL("CREATE TABLE x (a INTEGER)"))], db, dry_run=True)
        self.assertEqual(list(plan), ["0001"])
        self.assertEqual(downgrade([], db, dry_run=True), {})
        self.assertEqual(db.sql("SELECT count(*) FROM sqlite_master").scalar(), 0)

    def test_upgrade_inside_a_transaction_refuses(self):
        db = Database(self.url)
        with self.assertRaises(ValueError):
            with db.transaction():
                upgrade([Migration("0001", RunSQL("CREATE TABLE x (a INTEGER)"))], db)

    def test_long_table_names_get_distinct_index_names(self):
        db = Database(self.url)
        db.bind(OrgMember, OrganizationMembershipInvitation)
        stmts = migrate([OrgMember, OrganizationMembershipInvitation], db)
        names = [x.split('"')[1] for x in stmts if x.startswith("CREATE INDEX")]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(all(len(n) <= 30 for n in names))

    @unittest.skipUnless(hasattr(os, "fork"), "starts servers with fork")
    def test_servers_that_start_together_all_migrate(self):
        import multiprocessing
        ctx = multiprocessing.get_context("fork")
        for _ in range(3):
            url = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "race.db")
            q, go = ctx.Queue(), ctx.Event()
            ps = [ctx.Process(target=_race_migrate, args=(url, q, go)) for _ in range(4)]
            [p.start() for p in ps]
            go.set()
            [p.join() for p in ps]
            self.assertEqual([q.get() for _ in ps], ["ok"] * 4)

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_fork_frees_no_connection_the_parent_still_uses(self):
        import gc, threading, warnings

        class Conn:  # a driver connection whose freeing talks on the socket (psycopg's PQfinish)
            def __init__(self, real):
                self.real = real

            def __getattr__(self, name):
                return getattr(self.real, name)

            def close(self):
                freed.append(os.getpid())
                self.real.close()

            def __del__(self):
                freed.append(os.getpid())
        for mx in (0, 2):
            freed = []
            db = Database(self.url, max_connections=mx)
            opener = db._open
            db._open = lambda: Conn(opener())
            db.sql("SELECT 1").scalar()                   # this thread's connection
            held, done = threading.Event(), threading.Event()

            def other():
                db.sql("SELECT 1").scalar()               # another thread's, alive at the fork
                held.set()
                done.wait()
            t = threading.Thread(target=other)
            t.start()
            held.wait()
            r, w = os.pipe()
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)  # forking with threads: this test's point
                pid = os.fork()
            if pid == 0:
                with child_process():
                    gc.collect()
                    os.write(w, b"freed" if os.getpid() in freed else b"kept")
            os.close(w)
            os.waitpid(pid, 0)
            answer = os.read(r, 16)
            os.close(r)
            done.set()
            t.join()
            self.assertEqual(answer, b"kept", "max_connections=%d" % mx)

    def test_alter_column_drops_unique(self):
        db = Database(self.url)

        class V1(Model):
            __table__ = "ux_drop"
            title: str

        class V2(Model):  # migrate() adds a unique column to the existing table as a unique index
            __table__ = "ux_drop"
            title: str
            isbn: str | None = col(unique=True)

        class V3(Model):
            __table__ = "ux_drop"
            title: str
            isbn: str | None
        for m in (V1, V2):
            db.bind(m)
            migrate([m], db)
        db.bind(V3)
        upgrade([Migration("0001", AlterColumn(V3, "isbn"))], db)
        V3.create(title="a", isbn="x")
        V3.create(title="b", isbn="x")  # the rebuild made the unique index again: Conflict

    def test_a_database_can_be_freed(self):
        import gc, weakref
        db = Database(self.url)
        db.sql("SELECT 1").scalar()
        ref = weakref.ref(db)
        del db
        gc.collect()
        self.assertIsNone(ref())                         # the fork hook kept every Database alive

    def test_join_kind_is_checked(self):
        db = Database(self.url)
        with self.assertRaises(ValueError):
            db.table("a").join("b", on="b.id = a.b_id", how="JOIN b ON 1=1; DROP TABLE a; --")
        self.assertIn("LEFT JOIN", db.table("a").join("b", on="b.id = a.b_id", how="left join").sql()[0])


@needs_pg
class PostgresHardeningTests(unittest.TestCase):
    url = "postgresql://postgres@127.0.0.1:5433/postgres"

    def setUp(self):
        self.db = Database(self.url)
        for t in ("h_orders", "h_coupons", "h_kids", "h_parents"):
            self.db.sql("DROP TABLE IF EXISTS %s CASCADE" % t).run()

    def tearDown(self):
        for t in ("h_orders", "h_coupons", "h_kids", "h_parents", "orm_migrations"):
            self.db.sql("DROP TABLE IF EXISTS %s CASCADE" % t).run()
        self.db.close()

    def test_an_update_checks_its_conditions_again_after_waiting(self):
        import threading
        db = self.db
        db.sql("CREATE TABLE h_parents (id serial PRIMARY KEY, stock integer NOT NULL)").run()

        class Item(Model):
            __table__ = "h_parents"
            stock: int = 0
        for change in (lambda q: q.update(stock=Item.stock - 1), lambda q: q.distinct().update(stock=Item.stock - 1),
                       lambda q: q.distinct().limit(1).update(stock=Item.stock - 1),
                       lambda q: q.group(Item.id).having(fn.count() == 1).update(stock=Item.stock - 1),
                       lambda q: q.delete(), lambda q: q.distinct().limit(1).delete()):
            row = Item.using(db).create(stock=1)
            sold = []

            def buy():
                other = Database(self.url)
                sold.append(change(Item.using(other).where(Item.stock >= 1, id=row.id)))
                other.close()
            t = threading.Thread(target=buy)
            with db.transaction():  # the other sale waits for this one, then must see that nothing is left
                Item.using(db).where(id=row.id).update(stock=0)
                t.start()
                end = time.monotonic() + 10
                while not db.sql("SELECT COUNT(*) FROM pg_locks WHERE NOT granted").scalar():
                    self.assertLess(time.monotonic(), end)
                    time.sleep(0.01)
            t.join()
            self.assertEqual((sold, Item.using(db).get(row.id).stock), ([0], 0))

    def test_an_error_caught_inside_a_transaction_is_not_a_silent_rollback(self):
        db = self.db
        db.sql("CREATE TABLE h_coupons (code TEXT UNIQUE)").run()
        db.sql("CREATE TABLE h_orders (note TEXT)").run()
        db.sql("INSERT INTO h_coupons VALUES ('X')").run()
        with self.assertRaises(DbError):
            with db.transaction():
                db.sql("INSERT INTO h_orders VALUES ('paid')").run()
                with self.assertRaises(Conflict):
                    db.sql("INSERT INTO h_coupons VALUES ('X')").run()
        self.assertEqual(db.sql("SELECT COUNT(*) FROM h_orders").scalar(), 0)

    def test_a_lost_connection_fails_the_rest_of_the_transaction(self):
        db = self.db
        db.sql("CREATE TABLE h_orders (note TEXT)").run()
        killer = Database(self.url)
        with self.assertRaises(Unavailable):
            with db.transaction():
                db.sql("INSERT INTO h_orders VALUES ('A')").run()
                pid = db.sql("SELECT pg_backend_pid()").scalar()
                killer.sql("SELECT pg_terminate_backend(:p)", p=pid).run()
                time.sleep(0.2)
                with self.assertRaises(Unavailable):
                    db.sql("INSERT INTO h_orders VALUES ('B')").run()
                with self.assertRaises(Unavailable):  # not run in autocommit on a new connection
                    db.sql("INSERT INTO h_orders VALUES ('C')").run()
        killer.close()
        self.assertEqual(db.sql("SELECT COUNT(*) FROM h_orders").scalar(), 0)  # works again afterwards

    def test_alter_column_neither_truncates_text_nor_ignores_on_delete(self):
        class P(Model):
            __table__ = "h_parents"
            name: str = col(max_length=200)

        class K1(Model):
            __table__ = "h_kids"
            parent: P = ref(backref="kids1", on_delete="cascade")

        class K2(Model):
            __table__ = "h_kids"
            parent: P = ref(backref="kids2", on_delete="restrict")

        class P2(Model):
            __table__ = "h_parents"
            name: str = col(max_length=5)
        db = self.db
        db.bind(P, K1)
        migrate([P, K1], db)
        p = P.create(name="a name longer than five")
        K1.create(parent=p)
        db.bind(K2)
        upgrade([Migration("0001_fk", AlterColumn(K2, "parent"))], db)
        with self.assertRaises(Conflict):  # RESTRICT now, no longer CASCADE
            db.sql("DELETE FROM h_parents").run()
        db.bind(P2)
        with self.assertRaises(DbError):  # refused, not cut to "a nam"
            upgrade([Migration("0002_shrink", AlterColumn(P2, "name"))], db)
        self.assertEqual(db.sql("SELECT name FROM h_parents").scalar(), "a name longer than five")


@unittest.skipUnless(OTHER["mysql"], "set HAYABUSA_TEST_MYSQL")
class MySQLUpdateTests(unittest.TestCase):
    def test_updates_of_one_row_at_once_do_not_deadlock(self):
        import threading
        db = Database(OTHER["mysql"])
        db.sql("DROP TABLE IF EXISTS h_items").run()
        db.sql("CREATE TABLE h_items (id integer AUTO_INCREMENT PRIMARY KEY, stock integer NOT NULL)").run()

        class Item(Model):
            __table__ = "h_items"
            stock: int = 0
        try:
            for _ in range(10):  # nearly every round deadlocked: each update held a shared lock on the row
                row, start, sold, errors = Item.using(db).create(stock=5), threading.Barrier(8), [], []

                def buy():
                    try:
                        db.sql("SELECT 1").scalar()  # connected before the race starts
                        start.wait()
                        sold.append(Item.using(db).where(Item.stock >= 1, id=row.id).update(stock=Item.stock - 1))
                    except Exception as e:
                        errors.append(e)
                    finally:
                        db.close()
                ts = [threading.Thread(target=buy) for _ in range(8)]
                [t.start() for t in ts]
                [t.join() for t in ts]
                self.assertEqual((errors, sum(sold), Item.using(db).get(row.id).stock), ([], 5, 0))
        finally:
            db.sql("DROP TABLE h_items").run()
            db.close()


class AlterOnDelete:
    """AlterColumn of a foreign key makes its ON DELETE what the model says, on each server"""
    url = None

    def test_alter_column_changes_on_delete(self):
        class P(Model):
            __table__ = "od_parents"
            name: str = col(max_length=20)

        class K1(Model):
            __table__ = "od_kids"
            parent: P = ref(backref="kids1", on_delete="cascade")

        class K2(Model):
            __table__ = "od_kids"
            parent: P = ref(backref="kids2", on_delete="restrict")
        db = Database(self.url)
        db.bind(P, K1, _AppliedMigration)
        drop_tables([K1, P, _AppliedMigration], db)
        try:
            migrate([P, K1], db)
            p = P.create(name="p")
            K1.create(parent=p)
            db.bind(K2)
            upgrade([Migration("0001_restrict", AlterColumn(K2, "parent"))], db)
            with self.assertRaises(Conflict):  # RESTRICT now, no longer CASCADE
                p.delete()
            db.bind(K1)
            upgrade([Migration("0002_cascade", AlterColumn(K1, "parent"))], db)
            p.delete()
            self.assertEqual(K1.where().count(), 0)
        finally:
            drop_tables([K1, P, _AppliedMigration], db)
            db.close()


class SQLiteAlterOnDelete(AlterOnDelete, unittest.TestCase):
    url = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "od.db")


@needs_pg
class PostgresAlterOnDelete(AlterOnDelete, unittest.TestCase):
    url = "postgresql://postgres@127.0.0.1:5433/postgres"


@unittest.skipUnless(OTHER["mysql"], "set HAYABUSA_TEST_MYSQL")
class MySQLAlterOnDelete(AlterOnDelete, unittest.TestCase):
    url = OTHER["mysql"]



class SQLiteTests(Suite, unittest.TestCase):
    url = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "orm_test.db")


@needs_pg
class PostgresTests(Suite, unittest.TestCase):
    url = "postgresql://postgres@127.0.0.1:5433/postgres"



@unittest.skipUnless(OTHER["mysql"], "set HAYABUSA_TEST_MYSQL")
class MySQLTests(Suite, unittest.TestCase):
    url = OTHER["mysql"]




class GeneratedSQL(unittest.TestCase):
    """SQL for databases not available here: checked as text, not executed"""

    def sql(self, url, qs):
        return qs.using(Database(url)).sql()

    def test_migration_name_with_a_backslash_writes_valid_python(self):
        path = make_migration([], "fix\\", tempfile.mkdtemp(), empty=True)
        with open(path) as fh:
            compile(fh.read(), path, "exec")  # a trailing \ ended the docstring

    def test_sqlite_table_definitions_split_without_comments(self):
        from hayabusa.db.migrate import _split_defs
        self.assertEqual(_split_defs('a INT, -- x, y\n b TEXT /* c, d */ NOT NULL, "q,--" TEXT, CHECK (a IN (1,2))'),
                         ["a INT", "b TEXT   NOT NULL", '"q,--" TEXT', "CHECK (a IN (1,2))"])

    def test_mysql(self):
        sql, params = self.sql("mysql://u:p@h/db", Book.where(Book.author.name.icontains("a"), Book.price > 5)
                               .order(-Book.price).offset(10).limit(10))
        self.assertIn("FROM `books` t0 LEFT JOIN `authors` t1 ON t0.`author_id` = t1.`id`", sql)
        self.assertIn("LOWER(t1.`name`) LIKE LOWER(%s) ESCAPE '!'", sql)
        self.assertTrue(sql.endswith("ORDER BY t0.`price` DESC LIMIT 10 OFFSET 10"))
        self.assertEqual(params, ["%a%", 5])
        ddl = create_table_sql(Book, MySQLDialect())
        self.assertIn("`id` INT AUTO_INCREMENT PRIMARY KEY", ddl[0])
        self.assertIn("`tags` JSON NOT NULL", ddl[0])
        self.assertIn("`blurb` LONGTEXT", ddl[0])
        self.assertIn("REFERENCES `authors` (`id`) ON DELETE CASCADE", ddl[0])

    def test_upsert_sql(self):
        args = ('"t"', ['"k"', '"v"'], ["$1", "$2"], ['"k"'])
        self.assertEqual(PostgresDialect().upsert(*args, ['"v"']),
                         'INSERT INTO "t" ("k", "v") VALUES ($1, $2) ON CONFLICT ("k") DO UPDATE SET "v" = excluded."v"')
        self.assertTrue(SQLiteDialect().upsert(*args, []).endswith('ON CONFLICT ("k") DO NOTHING'))
        my = MySQLDialect()
        self.assertEqual(my.upsert("`t`", ["`k`", "`v`"], ["%s", "%s"], ["`k`"], ["`v`"]),
                         "INSERT INTO `t` (`k`, `v`) VALUES (%s, %s) ON DUPLICATE KEY UPDATE `v` = VALUES(`v`)")
        self.assertTrue(my.upsert("`t`", ["`k`"], ["%s"], ["`k`"], []).endswith("UPDATE `k` = `k`"))

    def test_table_query_sql(self):
        my = Database("mysql://u:p@h/d")
        sql, params = (my.table("books b").join("authors a", on="a.id = b.author_id").where(ident("price") > 5)
                       .select("a.name", n=fn.count()).having(fn.count() > 1).order("-n").limit(10).sql())
        self.assertEqual(sql, "SELECT `a`.`name`, COUNT(*) `n` FROM `books` `b` JOIN `authors` `a` ON `a`.`id` = "
                              "`b`.`author_id` WHERE `price` > %s GROUP BY `a`.`name` HAVING COUNT(*) > %s "
                              "ORDER BY `n` DESC LIMIT 10 OFFSET 0")
        self.assertEqual(params, [5, 1])
        # parameters stand in the order of the SQL text, whatever order the query was built in
        sql, params = (Book.using(Database("sqlite:///:memory:")).where(Book.title == "t").having(fn.count() > 9)
                       .order(fn.coalesce(fn.max(Book.pages), 7)).select(n=fn.coalesce(fn.count(), 3)).sql())
        self.assertEqual(params, [3, "t", 9, 7])
        self.assertLess(sql.index("COALESCE(COUNT(*), ?)"), sql.index("WHERE"))

    def test_migration_sql(self):
        my = Database("mysql://u:p@h/d")
        self.assertEqual(RenameColumn(ParentV1, "title", "label").sql(my),
                         ["ALTER TABLE `mig_parents` RENAME COLUMN `title` TO `label`"])
        self.assertEqual(AlterColumn(ParentV3, "label").sql(my),
                         ["ALTER TABLE `mig_parents` MODIFY COLUMN `label` VARCHAR(100) NULL"])
        things = table("things", {"id": AutoField(big=True)})
        self.assertEqual(AlterColumn(things, "id").sql(my),  # was INT without AUTO_INCREMENT: inserts then failed
                         ["ALTER TABLE `things` MODIFY COLUMN `id` BIGINT NOT NULL AUTO_INCREMENT"])
        self.assertIn('TYPE BIGINT', AlterColumn(things, "id").sql(Database("postgresql://u:p@h/d"))[0])
        from hayabusa.db.migrate import _literal
        self.assertEqual(_literal("C:\\new\\", my.dialect), "'C:\\\\new\\\\'")  # MySQL reads \ as an escape
        self.assertEqual(_literal("C:\\new", Database("sqlite:///:memory:").dialect), "'C:\\new'")
        self.assertEqual(RenameTable("a", "b").sql(my), ["RENAME TABLE `a` TO `b`"])
        self.assertEqual(DropColumn("t", "c").sql(my), ["ALTER TABLE `t` DROP COLUMN `c`"])
        sql, _ = Author.using(my).select(Author.id, Author.name, n=fn.count(Author.books)).order("-n").limit(5).sql()
        self.assertIn("GROUP BY t0.`id`, t0.`name`", sql)
        self.assertIn("ORDER BY `n` DESC LIMIT 5 OFFSET 0", sql)
        sql, _ = Book.using(my).where(Book.labels.name == "go").sql()
        self.assertIn("LEFT JOIN `books_labels` t1 ON t1.`book_id` = t0.`id` LEFT JOIN `labels` t2 ON t2.`id` = t1.`label_id`", sql)

    def test_update_subquery_shape(self):
        db = Database("mysql://u:p@h/db")
        qs = Book.using(db).where(Book.author.name == "Ann")
        comp = _Compiler(Book, db)
        sub = qs._pk_subquery(comp)
        self.assertTrue(sub.startswith("SELECT `id` FROM (SELECT t0.`id` FROM `books` t0 LEFT JOIN"))
        self.assertTrue(sub.endswith(") sub"))  # double wrap: MySQL forbids selecting the updated table directly


if __name__ == "__main__":
    unittest.main(verbosity=1)
