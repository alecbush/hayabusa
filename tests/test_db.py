"""ORM tests. Runs the same suite against SQLite and PostgreSQL (local :5433), and checks the SQL generated for
MySQL, SQL Server and Oracle.   python3 test_db.py"""
import datetime as dt
import decimal
import os
import tempfile
import time
import unittest
import uuid

from hayabusa.db import (
    _applied, _AppliedMigration, _Compiler, AlterColumn, apply_migrations, AutoField, Avg, BigInt, Bool, Bytes,
    ColumnExists, Count, create_table_sql, CreateTables, Database, DatabaseError, Date, DateTime, Decimal, diff,
    DoesNotExist, ident, sql,
    downgrade, drop_tables, DropColumn, DropTable, F, Float, ForeignKey, Int, IntegrityError, JSON, make_migration,
    ManyToMany, Max, migrate, Migration, Min, Model, MSSQLDialect, MultipleObjectsReturned, MySQLDialect, Not,
    OracleDialect, PostgresDialect, PreconditionFailed, Q, QuerySet, RenameColumn, RenameTable, RunPython, RunSQL,
    SQLCheck, SQLiteDialect, Sum, table, TableExists, Text, upgrade, UUID, ValidationError,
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


class Publisher(Model):
    name = Text(max_length=100, unique=True)


class Author(Model):
    name = Text(max_length=100)
    email = Text(max_length=200, unique=True)
    publisher = ForeignKey(Publisher, related_name="authors", on_delete="SET NULL", null=True)
    joined = DateTime(auto_now_add=True)


class Label(Model):
    name = Text(max_length=50, unique=True)


class Book(Model):
    title = Text(max_length=200, index=True)
    labels = ManyToMany(Label, related_name="books")
    price = Decimal(10, 2, default=0)
    author = ForeignKey(Author, related_name="books", on_delete="CASCADE")
    published = Date(null=True)
    active = Bool(default=True)
    tags = JSON(default=list)
    isbn = UUID(default=uuid.uuid4)
    cover = Bytes(null=True)
    rating = Float(null=True)
    pages = Int(null=True)
    updated = DateTime(auto_now=True)
    blurb = Text(null=True)


class Gadget(Model):
    __table__ = "gadgets_test"
    name = Text(max_length=50)


MODELS = [Publisher, Author, Label, Book]


# schema versions of one table, for the migration tests
class ParentV1(Model):
    __table__ = "mig_parents"
    title = Text(max_length=20)
    qty = Int(null=True, index=True)


class ChildV1(Model):
    __table__ = "mig_children"
    parent = ForeignKey(ParentV1, related_name="+", on_delete="CASCADE")


class ParentV2(Model):
    __table__ = "mig_parents"
    label = Text(max_length=20)
    qty = Int(null=True, index=True)


class ParentV3(Model):
    __table__ = "mig_parents"
    label = Text(max_length=100, null=True)
    qty = Int(null=True, index=True)


class ParentV4(Model):
    __table__ = "mig_parents"
    label = Text(max_length=100, null=True)


def bind_all(db):
    """bind every model these tests define to db (each suite runs on its own database)"""
    db.bind([m for name, m in list(Model._registry.items()) if not name.startswith("table:")])


MIG_TABLES = ["mig_kids", "mig_children", "mig_parents", "orm_migrations"]


# two versions of a lookup table and a table that references it, for the migration file tests
class StatusV1(Model):
    __table__ = "mf_statuses"
    code = Text(max_length=10, primary_key=True)
    name = Text(max_length=20)


class TicketV1(Model):
    __table__ = "mf_tickets"
    title = Text(max_length=20)
    legacy = Int(null=True)
    status = ForeignKey(StatusV1, related_name="+", on_delete="RESTRICT")


class StatusV2(Model):
    __table__ = "mf_statuses"
    code = Text(max_length=10, primary_key=True)
    name = Text(max_length=20)


class TicketV2(Model):
    __table__ = "mf_tickets"
    title = Text(max_length=100, null=True)
    note = Text(max_length=50, null=True, index=True)
    status = ForeignKey(StatusV2, related_name="+", on_delete="RESTRICT")


class TicketV3(Model):
    __table__ = "mf_tickets"
    title = Text(max_length=100, null=True)
    note = Text(max_length=50, null=True, index=True)
    status = ForeignKey(StatusV2, related_name="+", on_delete="RESTRICT")
    rank = Int()


PRE = table("mf_pre", {"id": AutoField(), "n": Int(null=True)})


class IxV1(Model):
    __table__ = "mf_ix"
    a = Int(null=True)
    b = Text(max_length=10, null=True, index=True)
    name = Text(max_length=10, null=True)


class IxV2(Model):
    __table__ = "mf_ix"
    a = BigInt(null=True, index=True)        # type changed, index added
    b = Text(max_length=10, null=True)       # index removed
    title = Text(max_length=10, null=True)   # "name" renamed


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
        Book.all().delete()
        Author.all().delete()
        Publisher.all().delete()
        Label.all().delete()
        self.pub = Publisher.create(name="Acme")
        self.ann = Author.create(name="Ann", email="ann@x.io", publisher=self.pub)
        self.bob = Author.create(name="Bob", email="bob@x.io")
        self.b1 = Book.create(title="Go 100%", price=decimal.Decimal("12.50"), author=self.ann,
                              published=dt.date(2020, 1, 2), tags=["x"], rating=4.5, pages=100)
        self.b2 = Book.create(title="Rust_book", price=30, author=self.ann, active=False, pages=300)
        self.b3 = Book.create(title="Zig", price="7.99", author=self.bob)

    # -- schema ---------------------------------------------------------------------
    def test_migrate_is_idempotent_and_additive(self):
        self.assertEqual(migrate(MODELS, self.db), [])
        migrate([Gadget], self.db)
        Gadget.create(name="g")

        class Gadget2(Model):
            __table__ = "gadgets_test"
            name = Text(max_length=50)
            color = Text(max_length=20, default="red")
            weight = Float(null=True, index=True)
        self.db.bind([Gadget2])
        plan = migrate([Gadget2])                                    # the database it is bound to
        self.assertEqual(len(plan), 3)  # two ADD COLUMNs and one index
        self.assertEqual(Gadget2.get(name="g").color, "red")
        with self.assertRaises(ValueError):
            class Gadget3(Model):
                __table__ = "gadgets_test"
                name = Text(max_length=50)
                needed = Int()  # NOT NULL without a default cannot be added to existing rows
            migrate([Gadget3], self.db)

    # -- CRUD and types -------------------------------------------------------------------
    def test_types_round_trip(self):
        when = dt.datetime(2026, 12, 4, 21, 0, 5, 123456, tzinfo=UTC)
        b = Book.create(title="T", price="1234.56", author=self.bob, published=dt.date(1999, 12, 31),
                        tags={"k": [1, "two", None]}, cover=b"\x00\xffbin", rating=0.25, pages=7, active=False)
        g = Book.get(id=b.id)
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
        a = Author.get(id=self.ann.id)
        a.joined = when
        a.save()
        self.assertEqual(Author.get(id=a.id).joined, when)

    def test_save_update_delete_refresh(self):
        b = self.b1
        b.title = "Go 2"
        b.save()
        self.assertEqual(Book.get(id=b.id).title, "Go 2")
        Book.filter(id=b.id).update(title="Go 3")
        self.assertEqual(b.refresh().title, "Go 3")
        b.delete()
        self.assertFalse(Book.filter(id=b.id).exists())
        with self.assertRaises(Book.DoesNotExist):
            Book.get(id=b.id)

    def test_validation(self):
        with self.assertRaises(ValidationError) as e:
            Book(title="x" * 201, price="abc", author=self.ann).save()
        self.assertEqual(set(e.exception.errors), {"title", "price"})
        with self.assertRaises(ValidationError):
            Book(price=1, author=self.ann).save()  # title required
        with self.assertRaises(ValidationError):
            Author.filter(id=self.ann.id).update(joined=dt.datetime(2020, 1, 1))          # naive datetime, tz field
        with self.assertRaises(TypeError):
            Book(nope=1)
        with self.assertRaises(ValidationError):
            Book.filter(id=self.b1.id).update(pages="many")
        with self.assertRaises(ValidationError):
            Book(title="big", price=decimal.Decimal("123456789012"), author=self.ann).save()  # > 10 digits

    def test_integrity(self):
        with self.assertRaises(IntegrityError):
            Author.create(name="Dup", email="ann@x.io")
        self.assertEqual(Author.count(), 2)          # nothing half-written
        obj, created = Publisher.get_or_create(name="Acme")
        self.assertFalse(created)
        obj, created = Publisher.get_or_create(name="New")
        self.assertTrue(created and obj.pk)

    # -- queries ------------------------------------------------------------------
    def test_lookups(self):
        T = lambda qs: sorted(b.title for b in qs)
        self.assertEqual(T(Book.filter(price__gt=10)), ["Go 100%", "Rust_book"])
        self.assertEqual(T(Book.filter(price__lte="12.50")), ["Go 100%", "Zig"])
        self.assertEqual(T(Book.filter(title__contains="100%")), ["Go 100%"])
        self.assertEqual(T(Book.filter(title__contains="_")), ["Rust_book"])          # _ is literal, not a wildcard
        self.assertEqual(T(Book.filter(title__icontains="RUST")), ["Rust_book"])
        self.assertEqual(T(Book.filter(title__startswith="Z")), ["Zig"])
        self.assertEqual(T(Book.filter(title__iexact="zig")), ["Zig"])
        self.assertEqual(T(Book.filter(title__in=["Zig", "nope"])), ["Zig"])
        self.assertEqual(T(Book.filter(title__in=[])), [])
        self.assertEqual(T(Book.filter(published__isnull=False)), ["Go 100%"])
        self.assertEqual(T(Book.filter(pages__range=(50, 150))), ["Go 100%"])
        self.assertEqual(T(Book.filter(active=False)), ["Rust_book"])
        self.assertEqual(T(Book.filter(blurb=None)), ["Go 100%", "Rust_book", "Zig"])
        self.assertEqual(T(Book.exclude(author=self.ann)), ["Zig"])
        self.assertEqual(T(Book.filter(title__ne="Zig")), ["Go 100%", "Rust_book"])

    def test_same_shape_queries_share_sql_but_not_values(self):
        def titles(qs):
            return sorted(b.title for b in qs)
        B = Book.all()
        cached = self.db.dialect._sql
        for _ in range(2):  # the second pass runs every query from the cache where there is one
            self.assertEqual(titles(B.filter(pages__gt=50)), ["Go 100%", "Rust_book"])
            self.assertEqual(titles(B.filter(pages__gt=200)), ["Rust_book"])
            self.assertEqual(titles(B.filter(pages__gt=200, active=True)), [])
            self.assertEqual(titles(B.filter(Q(pages=100) | Q(title="Zig"))), ["Go 100%", "Zig"])
            self.assertEqual(titles(B.filter(Q(pages=300) | Q(title="Zig"))), ["Rust_book", "Zig"])
            self.assertEqual(titles(B.filter(author__name="Ann")), ["Go 100%", "Rust_book"])
            self.assertEqual(titles(B.filter(author__name="Bob")), ["Zig"])
            self.assertEqual(B.filter(pages__gt=50).order_by("title")[:1][0].title, "Go 100%")
            self.assertEqual(B.filter(pages__gt=50).order_by("-title")[:1][0].title, "Rust_book")
            self.assertEqual(B.filter(pages__gt=50).order_by("title")[1:2][0].title, "Rust_book")
            self.assertEqual(B.filter(pages__gt=50).values_list("title", flat=True).order_by("title")[:1][0], "Go 100%")
            self.assertEqual(B.get(title="Zig").pk, self.b3.pk)
            self.assertEqual(B.get(title="Rust_book").pk, self.b2.pk)
            # values that shape the SQL are never served from another value's SQL
            self.assertEqual(titles(B.filter(title__startswith="Go")), ["Go 100%"])
            self.assertEqual(titles(B.filter(title__startswith="Z")), ["Zig"])
            self.assertEqual(titles(B.filter(pages=None)), ["Zig"])
            self.assertEqual(titles(B.filter(pages=100)), ["Go 100%"])
            self.assertEqual(titles(B.filter(pages__isnull=True)), ["Zig"])
            self.assertEqual(titles(B.filter(pages__isnull=False)), ["Go 100%", "Rust_book"])
            self.assertEqual(titles(B.filter(pages__in=[100])), ["Go 100%"])
            self.assertEqual(titles(B.filter(pages__in=[100, 300])), ["Go 100%", "Rust_book"])
            self.assertEqual(titles(B.filter(author=self.bob)), ["Zig"])
        self.assertTrue(any(cached.values()))                       # plain comparisons were cached
        self.assertTrue(any(v is False for v in cached.values()))   # the LIKE and IS NULL shapes were refused
        for page in range(600):  # every OFFSET is a shape of its own: the cache must stay bounded
            list(B.order_by("id")[page:page + 1])
        self.assertLessEqual(len(cached), 512)

    def test_q_f_and_joins(self):
        T = lambda qs: sorted(b.title for b in qs)
        self.assertEqual(T(Book.filter(Q(price__lt=10) | Q(active=False))), ["Rust_book", "Zig"])
        self.assertEqual(T(Book.filter(~Q(author__name="Ann"))), ["Zig"])
        self.assertEqual(T(Book.filter(author__publisher__name="Acme")), ["Go 100%", "Rust_book"])
        self.assertEqual(T(Book.filter(author__id=self.bob.id)), ["Zig"])
        self.assertEqual(T(Book.filter(pages__lt=F("price") * 10)), ["Go 100%"])          # 300 < 300 is false
        self.assertEqual(T(Book.filter(pages__lte=F("price") * 10)), ["Go 100%", "Rust_book"])

    def test_order_slice_count_first(self):
        self.assertEqual([b.title for b in Book.order_by("-price")], ["Rust_book", "Go 100%", "Zig"])
        self.assertEqual([b.title for b in Book.order_by("author__name", "title")],
                         ["Go 100%", "Rust_book", "Zig"])
        self.assertEqual([b.title for b in Book.order_by("price")[1:3]], ["Go 100%", "Rust_book"])
        self.assertEqual([b.title for b in Book.order_by("price")[1:]], ["Go 100%", "Rust_book"])
        self.assertEqual(Book.order_by("price")[2].title, "Rust_book")
        self.assertEqual(Book.count(), 3)
        self.assertEqual(Book.filter(author=self.ann).count(), 2)
        self.assertEqual(Book.order_by("-title").first().title, "Zig")
        self.assertIsNone(Book.filter(title="none").first())
        with self.assertRaises(Book.MultipleObjectsReturned):
            Book.get(author=self.ann)

    def test_values(self):
        rows = Book.filter(author=self.bob).values("title", "author__name", "price")
        self.assertEqual(list(rows), [{"title": "Zig", "author__name": "Bob", "price": decimal.Decimal("7.99")}])
        self.assertEqual(sorted(Book.values_list("title", flat=True)), ["Go 100%", "Rust_book", "Zig"])
        self.assertEqual(Book.filter(title="Zig").values_list("title", "pages")[0], ("Zig", None))

    def test_relations(self):
        b = Book.get(id=self.b1.id)
        self.assertEqual(b.author.name, "Ann")         # lazy load
        self.assertEqual(b.author_id, self.ann.id)
        self.assertEqual(sorted(x.title for x in self.ann.books), ["Go 100%", "Rust_book"])
        self.ann.books.create(title="New", price=1)
        self.assertEqual(self.ann.books.count(), 3)
        self.assertEqual([a.name for a in self.pub.authors], ["Ann"])

    def test_select_related_and_prefetch(self):
        qs = Book.select_related("author__publisher").order_by("title")
        books = list(qs)
        self.assertEqual(books[0].__dict__["_cache"]["author"].name, "Ann")
        self.assertEqual(books[0].author.publisher.name, "Acme")
        self.assertIsNone(books[2].author.publisher)   # Bob has no publisher: LEFT JOIN gives None
        authors = list(Author.prefetch_related("books").order_by("name"))
        self.assertEqual(sorted(b.title for b in authors[0].books), ["Go 100%", "Rust_book"])
        self.assertEqual([b.title for b in authors[1].books], ["Zig"])
        books = list(Book.prefetch_related("author"))
        self.assertTrue(all(b.__dict__["_cache"]["author"].pk == b.author_id for b in books))

    def test_aggregates(self):
        r = Book.aggregate(n=Count("id"), total=Sum("price"), avg=Avg("pages"), lo=Min("price"),
                           hi=Max("price"), authors=Count("author", distinct=True))
        self.assertEqual(r["n"], 3)
        self.assertEqual(r["total"], decimal.Decimal("50.49"))
        self.assertEqual(r["avg"], 200.0)
        self.assertEqual((r["lo"], r["hi"]), (decimal.Decimal("7.99"), decimal.Decimal("30.00")))
        self.assertEqual(r["authors"], 2)
        self.assertEqual(Book.filter(author__name="Ann").aggregate(n=Count("*"))["n"], 2)

    def test_bulk_update_delete(self):
        n = Book.filter(author__name="Ann").update(price=F("price") * 2, active=True)
        self.assertEqual(n, 2)
        self.assertEqual(Book.get(id=self.b1.id).price, decimal.Decimal("25.00"))
        self.assertEqual(Book.filter(author__publisher__name="Acme").delete(), 2)
        self.assertEqual(Book.count(), 1)

    def test_cascade_and_set_null(self):
        self.pub.delete()
        self.assertIsNone(Author.get(id=self.ann.id).publisher_id)
        self.ann.delete()
        self.assertEqual([b.title for b in Book.all()], ["Zig"])

    def test_many_to_many(self):
        go, rust = Label.create(name="go"), Label.create(name="rust")
        self.b1.labels.add(go, go, rust)                      # duplicates ignored
        self.b2.labels.add(rust)
        self.assertEqual(sorted(l.name for l in self.b1.labels), ["go", "rust"])
        self.assertEqual(sorted(b.title for b in rust.books), ["Go 100%", "Rust_book"])   # reverse side
        self.assertEqual(self.b1.labels.count(), 2)
        self.b1.labels.remove(go)
        self.assertEqual([l.name for l in self.b1.labels.all()], ["rust"])
        self.b1.labels.set([go])
        self.assertEqual([l.name for l in self.b1.labels.all()], ["go"])
        new = self.b3.labels.create(name="zig")
        self.assertEqual([b.title for b in new.books], ["Zig"])
        rust.books.add(self.b3)                                # add from the reverse side
        self.assertEqual(sorted(l.name for l in self.b3.labels), ["rust", "zig"])
        # filtering across the relation, both directions
        self.assertEqual(sorted(b.title for b in Book.filter(labels__name="rust")), ["Rust_book", "Zig"])
        self.assertEqual(sorted(l.name for l in Label.filter(books__author__name="Bob")), ["rust", "zig"])
        self.assertEqual(Book.filter(labels__name__in=["rust", "zig"]).count(), 2)          # Zig counted once
        self.assertEqual(len(Book.filter(labels__name__in=["rust", "zig"]).distinct()), 2)
        # prefetch both ways: no query per object
        books = {b.title: b for b in Book.prefetch_related("labels")}
        self.assertEqual(sorted(l.name for l in books["Zig"].labels), ["rust", "zig"])
        labels = {l.name: l for l in Label.prefetch_related("books")}
        self.assertEqual(sorted(b.title for b in labels["rust"].books), ["Rust_book", "Zig"])
        self.b3.labels.clear()
        self.assertEqual(self.b3.labels.count(), 0)
        rust.delete()                                          # link rows go with it (ON DELETE CASCADE)
        self.assertEqual(Book.filter(labels__name="rust").count(), 0)

    def test_reverse_filters(self):
        self.assertEqual([a.name for a in Author.filter(books__title="Zig")], ["Bob"])
        self.assertEqual([a.name for a in Author.filter(books__price__gt=10).distinct()], ["Ann"])
        self.assertEqual(Author.filter(books__price__gt=10).count(), 1)          # Ann has two such books
        self.assertEqual([p.name for p in Publisher.filter(authors__books__title="Rust_book")], ["Acme"])
        self.assertEqual(list(Author.filter(books__isnull=True)), [])

    def test_annotate_group_by(self):
        rows = Author.annotate(n=Count("books"), spent=Sum("books__price")).order_by("-n", "name")
        self.assertEqual([(a.name, a.n, a.spent) for a in rows],
                         [("Ann", 2, decimal.Decimal("42.50")), ("Bob", 1, decimal.Decimal("7.99"))])
        self.assertEqual([a.name for a in Author.annotate(n=Count("books")).filter(n__gt=1)], ["Ann"])
        self.assertEqual(Author.annotate(n=Count("books")).filter(n__gte=1).count(), 2)
        totals = Book.values("author__name").annotate(total=Sum("price"), n=Count("id")).order_by("author__name")
        self.assertEqual(list(totals), [{"author__name": "Ann", "total": decimal.Decimal("42.50"), "n": 2},
                                        {"author__name": "Bob", "total": decimal.Decimal("7.99"), "n": 1}])
        top = Book.values("author__name").annotate(total=Sum("price")).order_by("-total")[:1]
        self.assertEqual(top[0]["author__name"], "Ann")
        lonely = Publisher.create(name="Empty")
        self.assertEqual({p.name: p.n for p in Publisher.annotate(n=Count("authors"))},
                         {"Acme": 1, "Empty": 0})
        with self.assertRaises(ValueError):
            Author.annotate(name=Count("books"))          # clashes with a field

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
        got = ParentV4.get(id=p.id)
        self.assertEqual(got.label, "first")                              # data survived rename + rebuild
        ParentV4.create(label="x" * 100)                                  # widened column
        ParentV4.create(label=None)                                       # now nullable
        q = db.dialect.quote
        self.assertEqual(db.sql("SELECT COUNT(*) FROM %s" % q("mig_kids")).scalar(), 1)  # no cascade fired
        self.assertEqual(diff([ParentV4], db), {"missing_tables": [], "missing_columns": {}, "extra_columns": {}})
        self.assertEqual(diff([ParentV1], db)["missing_columns"], {"mig_parents": ["title", "qty"]})
        self.assertEqual(diff([ParentV1], db)["extra_columns"], {"mig_parents": ["label"]})
        # a failing migration leaves nothing behind
        bad = steps + [Migration("0006_bad", RenameColumn(ParentV4, "label", "name"), RunSQL("SELECT nope"))]
        with self.assertRaises(DatabaseError):
            apply_migrations(bad, db)
        self.assertEqual(ParentV4.get(id=p.id).label, "first")           # rename rolled back
        self.assertNotIn("0006_bad", QuerySet(_AppliedMigration, db).values_list("name", flat=True))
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
            return dict(StatusV1.order_by("code").values_list("code", "name"))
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
        with self.assertRaises(IntegrityError):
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
        self.assertEqual(TicketV1.get(id=t.id).status_id, "open")
        self.assertEqual(names(), {"open": "Open"})
        # a schema change, up and down
        self.assertEqual(os.path.basename(make_migration(v2, "Add note", d)), "0004_add_note.py")
        self.assertIsNone(make_migration(v2, path=d))
        self.assertEqual(upgrade(d, db), ["0004_add_note"])
        self.assertEqual(diff(v2, db), same)
        TicketV2.filter(id=t.id).update(note="n" * 50, title="x" * 100)           # new column, widened column
        TicketV2.create(title=None, status_id="open").delete()                     # now nullable
        TicketV2.filter(id=t.id).update(title="t1")
        self.assertEqual(downgrade(d, db), ["0004_add_note"])
        self.assertEqual(diff(v1, db), same)
        self.assertEqual(TicketV1.get(id=t.id).title, "t1")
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
        self.assertEqual(IxV2.get().title, "keep")
        IxV2.create(a=2 ** 40).delete()                                   # the column is a BIGINT now
        self.assertEqual(downgrade(d, db), ["0002_two"])
        self.assertEqual(IxV1.get().name, "keep")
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
        with self.assertRaises(MultipleObjectsReturned):
            self.db.sql("SELECT %s FROM %s" % (q("title"), books)).one()
        with self.assertRaises(DoesNotExist):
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
        self.assertEqual([b.title for b in Book.filter(lower, active=True)], ["Zig"])
        self.assertEqual([b.title for b in Book.filter(Q(lower) | Q(title="Go 100%")).order_by(sql("lower(title) DESC"))],
                         ["Zig", "Go 100%"])
        rows = db.select("title", sql("length(title) AS n")).from_("books").where(lower).all()
        self.assertEqual(rows, [{"title": "Zig", "n": 3}])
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
            name = Text()
        with self.assertRaisesRegex(RuntimeError, r"Loose is not bound to a database: call db.bind\(\[Loose\]\)"):
            Loose.count()
        with self.assertRaises(RuntimeError):
            Loose(name="x").save()
        with self.assertRaises(RuntimeError):
            upgrade([], None)                                          # the runner needs the database
        other = Database(self.url)
        other.bind([Loose])
        self.assertIs(Loose._meta.db, other)
        self.assertEqual(other.models, [Loose])
        other.bind([Loose])
        self.assertEqual(other.models, [Loose])                            # binding twice adds it once
        self.assertIs(Book._meta.m2m["labels"].through._meta.db, self.db)  # link tables are bound with their model
        self.assertEqual(Loose.using(self.db).sql()[0], 'SELECT t0.%s, t0.%s FROM %s t0' % (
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

    def test_transactions(self):
        with self.assertRaises(RuntimeError):
            with self.db.transaction():
                Publisher.create(name="Gone")
                raise RuntimeError
        self.assertFalse(Publisher.filter(name="Gone").exists())
        with self.db.transaction():
            Publisher.create(name="Kept")
            try:
                with self.db.transaction():
                    Publisher.create(name="Inner")
                    raise ValueError
            except ValueError:
                pass
        self.assertTrue(Publisher.filter(name="Kept").exists())
        self.assertFalse(Publisher.filter(name="Inner").exists())

    def test_bulk_create_and_raw(self):
        objs = Publisher.bulk_create(Publisher(name="P%d" % i) for i in range(50))
        self.assertTrue(all(o.pk for o in objs))
        self.assertEqual(Publisher.filter(name__startswith="P").count(), 50)
        books = Book.bulk_create(Book(title="bulk%d" % i, author=self.bob) for i in range(3))          # auto_now fields
        self.assertTrue(all(b.updated and b.pk for b in books))
        q = self.db.dialect.quote
        rows = self.db.sql("SELECT * FROM %s WHERE %s = :t" % (q("books"), q("title")), t="Zig").as_(Book)
        self.assertEqual([r.title for r in rows], ["Zig"])

    def test_injection_attempts(self):
        evil = "x'; DROP TABLE books; --"
        self.assertEqual(list(Book.filter(title=evil)), [])
        Book.create(title=evil, author=self.bob)
        self.assertEqual(Book.get(title=evil).title, evil)
        for bad in ({"title; DROP TABLE books": 1}, {"title__gt) OR (1=1": 1}):
            with self.assertRaises(ValueError):
                list(Book.filter(**bad))
        with self.assertRaises(ValueError):
            list(Book.order_by("title; DROP TABLE books"))
        self.assertEqual(Book.count(), 4)

    # -- model class methods, upsert ------------------------------------------------------
    def test_query_methods_live_on_the_class(self):
        with self.assertRaises(AttributeError):
            self.ann.filter(name="Bob")   # would read as a query about this row
        with self.assertRaises(AttributeError):
            self.ann.create(name="x")
        self.assertFalse(hasattr(Book, "objects"))
        self.assertEqual(Book.all().count(), 3)

    def test_upsert(self):
        joined = self.ann.joined
        a = Author.upsert(on="email", email="ann@x.io", name="Ann B.")         # match: updates name only
        self.assertEqual((a.pk, a.name, a.joined, a.publisher_id), (self.ann.pk, "Ann B.", joined, self.pub.pk))
        c = Author.upsert(on="email", email="cy@x.io", name="Cy")              # no match: inserts
        self.assertEqual((Author.count(), Author.get(email="cy@x.io").pk), (3, c.pk))
        same = Author.upsert(on=("email",), update=(), email="cy@x.io", name="ignored")
        self.assertEqual((same.pk, same.name), (c.pk, "Cy"))
        a = Author.upsert(on="email", update=["publisher"], email="ann@x.io", name="not set", publisher=None)
        self.assertEqual((a.name, a.publisher_id), ("Ann B.", None))
        with self.assertRaises(ValidationError):
            Author.upsert(on="email", email="d@x.io")                            # name is required
        with self.assertRaises(ValueError):
            Author.upsert(on="nope", email="d@x.io", name="D")
        lab = Label.upsert(on="name", name="py")
        self.assertEqual(Label.upsert(on="name", name="py").pk, lab.pk)          # only `on` given: nothing to update

    # -- query builder ----------------------------------------------------------------------
    def test_select_builder(self):
        db = self.db
        q = (db.select("a.name", n=Count("*"), top=Max("b.pages")).from_("books b")
             .join("authors a", "a.id", "b.author_id").group_by("a.name").having(n__gte=1).order_by("-n"))
        self.assertEqual([(r["name"], r["n"], r["top"]) for r in q.all()], [("Ann", 2, 300), ("Bob", 1, None)])
        self.assertEqual(q.count(), 2)
        self.assertEqual(q.first()["name"], "Ann")
        self.assertEqual(q.having(n__gt=1).value(), "Ann")
        rows = (db.select("b.title", "p.name AS publisher").from_("books b").join("authors a", "a.id", "b.author_id")
                .left_join("publishers p", "p.id", "a.publisher_id").where({"a.name": "Bob"}).all())
        self.assertEqual(rows, [{"title": "Zig", "publisher": None}])
        base = db.select("title").from_("books")
        self.assertEqual([r["title"] for r in base.where(Q(pages__gte=200) | Q(title__startswith="Z"))
                          .order_by("title")], ["Rust_book", "Zig"])
        self.assertEqual(base.where(author_id=self.ann, title__icontains="go").value(), "Go 100%")
        self.assertEqual(base.order_by("title").limit(1).offset(1).value(), "Rust_book")
        self.assertEqual(base.count(), 3)                                    # earlier chains did not change base
        self.assertEqual(db.select().from_("labels").first(), None)
        self.assertEqual(db.select().distinct().from_("books").where(id=self.b3.pk).all()[0]["title"], "Zig")
        for bad in ("title; DROP TABLE books", "a.b.c", "(SELECT 1)", "* x"):
            with self.assertRaises(ValueError):
                db.select(bad).from_("books").all()
        with self.assertRaises(ValueError):
            db.select().from_("books; DROP TABLE books").all()
        with self.assertRaises(ValueError):
            db.select().from_("books").where(**{"title) OR (1=1": 1}).all()
        with self.assertRaises(ValueError):
            db.select().all()                                                # no from_
        self.assertEqual(Book.count(), 3)

    def test_write_builders(self):
        db = self.db
        self.assertEqual(db.insert("labels").values({"name": "a"}, {"name": "b"}).values(name="c").execute(), 3)
        self.assertEqual(list(Label.order_by("name").values_list("name", flat=True)), ["a", "b", "c"])
        db.insert("labels").values(name="a").on_conflict("name", update=()).execute()      # already there: kept
        self.assertEqual(Label.count(), 3)
        with self.assertRaises(IntegrityError):
            db.insert("labels").values(name="a").execute()
        db.insert("publishers").values(name="Acme", id=self.pub.pk).on_conflict("name").execute()  # sets id, same
        db.insert("publishers").values(name="New").on_conflict("name").execute()
        self.assertEqual(Publisher.count(), 2)
        n = db.update("books").set(pages=F("pages") * 2, active=False).where(author_id=self.ann.pk).execute()
        self.assertEqual(n, 2)
        self.assertEqual(Book.get(id=self.b1.pk).pages, 200)
        self.assertEqual(db.update("books").set({"blurb": "x"}).where(title__in=["Zig", "nope"]).execute(), 1)
        self.assertEqual(db.delete("books").where(blurb="x").execute(), 1)
        self.assertEqual(Book.count(), 2)
        with self.assertRaises(ValueError):
            db.update("books").execute()                                     # nothing to set
        with self.assertRaises(ValueError):
            db.insert("labels").values(**{}).execute()                       # no rows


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
                    Book.filter(title__startswith="b%d-" % i).count()
            except Exception as e:  # each thread must get its own connection
                errors.append(e)
            finally:
                db.close()
        ts = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errors, [])
        self.assertEqual(Book.count(), 160)
        app = Hayabusa()
        app.get("/b", lambda c: c.json(Book.select_related("author").order_by("id")[:1].values(
            "title", "price", "isbn", "updated", "author__name")[0]))
        app.get("/obj", lambda c: c.json(Book.order_by("id").first()))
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
        db = Database(url + sep + "max_connections=3")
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
        with self.assertRaises(DatabaseError):
            db.sql("SELECT 1").scalar()
        threading.Timer(0.1, leave.set).start()  # freed while we wait: the query goes through
        self.assertEqual(db.sql("SELECT 1").scalar(), 1)
        t.join()
        self.assertEqual(db.sql("SELECT 1").scalar(), 1)  # and a connection whose thread has ended is taken over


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


class SQLiteTests(Suite, unittest.TestCase):
    url = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "orm_test.db")


@needs_pg
class PostgresTests(Suite, unittest.TestCase):
    url = "postgresql://postgres@127.0.0.1:5433/postgres"


class GeneratedSQL(unittest.TestCase):
    """SQL for databases not available here: checked as text, not executed"""

    def sql(self, url, qs):
        return qs.using(Database(url)).sql()

    def test_mysql(self):
        sql, params = self.sql("mysql://u:p@h/db", Book.filter(author__name__icontains="a", price__gt=5)
                               .order_by("-price")[10:20])
        self.assertIn("FROM `books` t0 LEFT JOIN `authors` t1 ON t0.`author_id` = t1.`id`", sql)
        self.assertIn("LOWER(t1.`name`) LIKE LOWER(%s) ESCAPE '!'", sql)
        self.assertTrue(sql.endswith("ORDER BY t0.`price` DESC LIMIT 10 OFFSET 10"))
        self.assertEqual(params, ["%a%", 5])
        ddl = create_table_sql(Book, MySQLDialect())
        self.assertIn("`id` INT AUTO_INCREMENT PRIMARY KEY", ddl[0])
        self.assertIn("`tags` JSON NOT NULL", ddl[0])
        self.assertIn("`blurb` LONGTEXT", ddl[0])
        self.assertIn("REFERENCES `authors` (`id`) ON DELETE CASCADE", ddl[0])

    def test_mssql(self):
        sql, _ = self.sql("mssql://u:p@h/db", Book.filter(title="x")[5:10])
        self.assertIn("FROM [books] t0 WHERE t0.[title] = ?", sql)
        self.assertTrue(sql.endswith("ORDER BY (SELECT NULL) OFFSET 5 ROWS FETCH NEXT 5 ROWS ONLY"))
        ddl = create_table_sql(Book, MSSQLDialect())
        self.assertIn("[id] INT IDENTITY(1,1) PRIMARY KEY", ddl[0])
        self.assertIn("[isbn] UNIQUEIDENTIFIER NOT NULL", ddl[0])
        self.assertIn("[updated] DATETIMEOFFSET NOT NULL", ddl[0])
        d = MSSQLDialect()
        self.assertEqual(d.concat_insert_returning("[t]", ["[a]"], ["?"], "[id]"),
                         "INSERT INTO [t] ([a]) OUTPUT INSERTED.[id] VALUES (?)")

    def test_oracle(self):
        sql, params = self.sql("oracle://u:p@h/svc", Book.filter(title__in=["a", "b"]).order_by("title")[:3])
        self.assertIn('WHERE t0."title" IN (:1, :2)', sql)
        self.assertTrue(sql.endswith("OFFSET 0 ROWS FETCH NEXT 3 ROWS ONLY"))
        ddl = create_table_sql(Book, OracleDialect())
        self.assertIn('"id" NUMBER(10) GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY', ddl[0])
        self.assertIn('"blurb" CLOB', ddl[0])
        self.assertIn('"active" NUMBER(1) NOT NULL', ddl[0])

    def test_upsert_sql(self):
        args = ('"t"', ['"k"', '"v"'], ["$1", "$2"], ['"k"'])
        self.assertEqual(PostgresDialect().upsert(*args, ['"v"']),
                         'INSERT INTO "t" ("k", "v") VALUES ($1, $2) ON CONFLICT ("k") DO UPDATE SET "v" = excluded."v"')
        self.assertTrue(SQLiteDialect().upsert(*args, []).endswith('ON CONFLICT ("k") DO NOTHING'))
        my = MySQLDialect()
        self.assertEqual(my.upsert("`t`", ["`k`", "`v`"], ["%s", "%s"], ["`k`"], ["`v`"]),
                         "INSERT INTO `t` (`k`, `v`) VALUES (%s, %s) ON DUPLICATE KEY UPDATE `v` = VALUES(`v`)")
        self.assertTrue(my.upsert("`t`", ["`k`"], ["%s"], ["`k`"], []).endswith("UPDATE `k` = `k`"))
        self.assertEqual(MSSQLDialect().upsert("[t]", ["[k]", "[v]"], ["?", "?"], ["[k]"], ["[v]"]),
                         "MERGE INTO [t] WITH (HOLDLOCK) AS tgt USING (SELECT ? AS [k], ? AS [v]) AS src "
                         "ON (tgt.[k] = src.[k]) WHEN MATCHED THEN UPDATE SET tgt.[v] = src.[v] "
                         "WHEN NOT MATCHED THEN INSERT ([k], [v]) VALUES (src.[k], src.[v]);")
        self.assertEqual(OracleDialect().upsert('"t"', ['"k"', '"v"'], [":1", ":2"], ['"k"'], []),
                         'MERGE INTO "t" tgt USING (SELECT :1 "k", :2 "v" FROM dual) src ON (tgt."k" = src."k") '
                         'WHEN NOT MATCHED THEN INSERT ("k", "v") VALUES (src."k", src."v")')

    def test_builder_sql(self):
        ms, ora = Database("mssql://u:p@h/d"), Database("oracle://u:p@h/d")
        sql, params = (ms.select("a.name", n=Count("*")).from_("books b").join("authors a", "a.id", "b.author_id")
                       .where(price__gt=5).group_by("a.name").having(n__gt=1).order_by("-n").limit(10).sql())
        self.assertEqual(sql, "SELECT [a].[name], COUNT(*) [n] FROM [books] [b] JOIN [authors] [a] ON [a].[id] = "
                              "[b].[author_id] WHERE [price] > ? GROUP BY [a].[name] HAVING COUNT(*) > ? "
                              "ORDER BY COUNT(*) DESC OFFSET 0 ROWS FETCH NEXT 10 ROWS ONLY")
        self.assertEqual(params, [5, 1])
        sql, params = ora.update("books").set(price=F("price") + 1).where(id__in=[1, 2]).sql()
        self.assertEqual((sql, params), ('UPDATE "books" SET "price" = ("price" + :1) WHERE "id" IN (:2, :3)',
                                         [1, 1, 2]))
        self.assertEqual(ora.delete("books").sql(), ('DELETE FROM "books"', []))
        sql, params = ora.insert("tags").values(name="x").on_conflict("name").sql()
        self.assertTrue(sql.startswith('MERGE INTO "tags" tgt USING (SELECT :1 "name" FROM dual) src'))
        self.assertEqual(params, ["x"])
        with self.assertRaises(ValueError):
            ora.insert("tags").values(name="x").values(name="y").sql()        # two statements

    def test_migration_sql(self):
        my, ms, ora = (Database(u) for u in ("mysql://u:p@h/d", "mssql://u:p@h/d", "oracle://u:p@h/d"))
        self.assertEqual(RenameColumn(ParentV1, "title", "label").sql(ms),
                         ["EXEC sp_rename N'mig_parents.title', N'label', N'COLUMN'"])
        self.assertEqual(RenameColumn(ParentV1, "title", "label").sql(my),
                         ["ALTER TABLE `mig_parents` RENAME COLUMN `title` TO `label`"])
        self.assertEqual(AlterColumn(ParentV3, "label").sql(my),
                         ["ALTER TABLE `mig_parents` MODIFY COLUMN `label` VARCHAR(100) NULL"])
        self.assertEqual(AlterColumn(ParentV3, "label").sql(ms),
                         ["ALTER TABLE [mig_parents] ALTER COLUMN [label] NVARCHAR(100) NULL"])
        self.assertEqual(AlterColumn(ParentV3, "label").sql(ora),
                         ['ALTER TABLE "mig_parents" MODIFY ("label" VARCHAR2(100 CHAR) NULL)'])
        self.assertEqual(RenameTable("a", "b").sql(my), ["RENAME TABLE `a` TO `b`"])
        self.assertEqual(DropColumn("t", "c").sql(ms), ["DROP INDEX IF EXISTS [ix_t_c] ON [t]",
                                                            "ALTER TABLE [t] DROP COLUMN [c]"])
        sql, _ = Author.using(ms).annotate(n=Count("books")).order_by("-n")[:5].sql()
        self.assertIn("GROUP BY t0.[id], t0.[name]", sql)
        self.assertIn("ORDER BY COUNT(t1.[id]) DESC OFFSET 0 ROWS FETCH NEXT 5 ROWS ONLY", sql)
        sql, _ = Book.using(ora).filter(labels__name="go").sql()
        self.assertIn('LEFT JOIN "books_labels" t1 ON t1."book_id" = t0."id" LEFT JOIN "labels" t2 ON t2."id" = t1."label_id"', sql)

    def test_update_subquery_shape(self):
        db = Database("mysql://u:p@h/db")
        qs = Book.using(db).filter(author__name="Ann")
        comp = _Compiler(Book, db)
        sub = qs._pk_subquery(comp)
        self.assertTrue(sub.startswith("SELECT `id` FROM (SELECT t0.`id` FROM `books` t0 LEFT JOIN"))
        self.assertTrue(sub.endswith(") sub"))  # double wrap: MySQL forbids selecting the updated table directly


if __name__ == "__main__":
    unittest.main(verbosity=1)
