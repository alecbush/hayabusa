"""ORM tests. Runs the same suite against SQLite and PostgreSQL (local :5433), and checks the SQL generated for
MySQL, SQL Server and Oracle.   python3 test_orm.py"""
import datetime as dt
import decimal
import os
import re
import tempfile
import time
import unittest
import uuid

from hayabusa import migrations, orm
from hayabusa.orm import Q, F, Count, Sum, Avg, Min, Max
from hayabusa.db import Database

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


class Publisher(orm.Model):
    name = orm.Text(max_length=100, unique=True)


class Author(orm.Model):
    name = orm.Text(max_length=100)
    email = orm.Text(max_length=200, unique=True)
    publisher = orm.ForeignKey(Publisher, related_name="authors", on_delete="SET NULL", null=True)
    joined = orm.DateTime(auto_now_add=True)


class Label(orm.Model):
    name = orm.Text(max_length=50, unique=True)


class Book(orm.Model):
    title = orm.Text(max_length=200, index=True)
    labels = orm.ManyToMany(Label, related_name="books")
    price = orm.Decimal(10, 2, default=0)
    author = orm.ForeignKey(Author, related_name="books", on_delete="CASCADE")
    published = orm.Date(null=True)
    active = orm.Bool(default=True)
    tags = orm.JSON(default=list)
    isbn = orm.UUID(default=uuid.uuid4)
    cover = orm.Bytes(null=True)
    rating = orm.Float(null=True)
    pages = orm.Int(null=True)
    updated = orm.DateTime(auto_now=True)
    blurb = orm.Text(null=True)


class Gadget(orm.Model):
    __table__ = "gadgets_test"
    name = orm.Text(max_length=50)


MODELS = [Publisher, Author, Label, Book]


# schema versions of one table, for the migration tests
class ParentV1(orm.Model):
    __table__ = "mig_parents"
    title = orm.Text(max_length=20)
    qty = orm.Int(null=True, index=True)


class ChildV1(orm.Model):
    __table__ = "mig_children"
    parent = orm.ForeignKey(ParentV1, related_name="+", on_delete="CASCADE")


def bind_all(db):
    """bind every model these tests define to db (each suite runs on its own database)"""
    db.bind(list(orm.Model._registry.values()))


MIG_TABLES = ["mig_kids", "mig_children", "mig_parents", "hayabusa_migrations"]


# two versions of a lookup table and a table that references it, for the migration file tests
class StatusV1(orm.Model):
    __table__ = "mf_statuses"
    code = orm.Text(max_length=10, primary_key=True)
    name = orm.Text(max_length=20)


class TicketV1(orm.Model):
    __table__ = "mf_tickets"
    title = orm.Text(max_length=20)
    legacy = orm.Int(null=True)
    status = orm.ForeignKey(StatusV1, related_name="+", on_delete="RESTRICT")


class StatusV2(orm.Model):
    __table__ = "mf_statuses"
    code = orm.Text(max_length=10, primary_key=True)
    name = orm.Text(max_length=20)


class TicketV2(orm.Model):
    __table__ = "mf_tickets"
    title = orm.Text(max_length=100, null=True)
    note = orm.Text(max_length=50, null=True, index=True)
    status = orm.ForeignKey(StatusV2, related_name="+", on_delete="RESTRICT")


class TicketV3(orm.Model):
    __table__ = "mf_tickets"
    title = orm.Text(max_length=100, null=True)
    note = orm.Text(max_length=50, null=True, index=True)
    status = orm.ForeignKey(StatusV2, related_name="+", on_delete="RESTRICT")
    rank = orm.Int()


class Suite:
    url = None

    @classmethod
    def setUpClass(cls):
        cls.db = Database(cls.url)
        bind_all(cls.db)
        orm.drop_tables(MODELS + [Gadget], cls.db)
        orm.migrate(MODELS, cls.db)

    @classmethod
    def tearDownClass(cls):
        orm.drop_tables(MODELS + [Gadget], cls.db)
        cls.db.close()

    def setUp(self):
        bind_all(self.db)
        Book.objects.delete()
        Author.objects.delete()
        Publisher.objects.delete()
        Label.objects.delete()
        self.pub = Publisher.objects.create(name="Acme")
        self.ann = Author.objects.create(name="Ann", email="ann@x.io", publisher=self.pub)
        self.bob = Author.objects.create(name="Bob", email="bob@x.io")
        self.b1 = Book.objects.create(title="Go 100%", price=decimal.Decimal("12.50"), author=self.ann,
                                      published=dt.date(2020, 1, 2), tags=["x"], rating=4.5, pages=100)
        self.b2 = Book.objects.create(title="Rust_book", price=30, author=self.ann, active=False, pages=300)
        self.b3 = Book.objects.create(title="Zig", price="7.99", author=self.bob)

    # -- schema ---------------------------------------------------------------------
    def test_migrate_is_idempotent_and_additive(self):
        self.assertEqual(orm.migrate(MODELS, self.db), [])
        orm.migrate([Gadget], self.db)
        Gadget.objects.create(name="g")

        class Gadget2(orm.Model):
            __table__ = "gadgets_test"
            name = orm.Text(max_length=50)
            color = orm.Text(max_length=20, default="red")
            weight = orm.Float(null=True, index=True)
        self.db.bind([Gadget2])
        plan = orm.migrate([Gadget2])                                    # the database it is bound to
        self.assertEqual(len(plan), 3)  # two ADD COLUMNs and one index
        self.assertEqual(Gadget2.objects.get(name="g").color, "red")
        with self.assertRaises(ValueError):
            class Gadget3(orm.Model):
                __table__ = "gadgets_test"
                name = orm.Text(max_length=50)
                needed = orm.Int()  # NOT NULL without a default cannot be added to existing rows
            orm.migrate([Gadget3], self.db)

    # -- CRUD and types -------------------------------------------------------------------
    def test_types_round_trip(self):
        when = dt.datetime(2026, 12, 4, 21, 0, 5, 123456, tzinfo=UTC)
        b = Book.objects.create(title="T", price="1234.56", author=self.bob, published=dt.date(1999, 12, 31),
                                tags={"k": [1, "two", None]}, cover=b"\x00\xffbin", rating=0.25, pages=7, active=False)
        g = Book.objects.get(id=b.id)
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
        a = Author.objects.get(id=self.ann.id)
        a.joined = when
        a.save()
        self.assertEqual(Author.objects.get(id=a.id).joined, when)

    def test_save_update_delete_refresh(self):
        b = self.b1
        b.title = "Go 2"
        b.save()
        self.assertEqual(Book.objects.get(id=b.id).title, "Go 2")
        Book.objects.filter(id=b.id).update(title="Go 3")
        self.assertEqual(b.refresh().title, "Go 3")
        b.delete()
        self.assertFalse(Book.objects.filter(id=b.id).exists())
        with self.assertRaises(Book.DoesNotExist):
            Book.objects.get(id=b.id)

    def test_validation(self):
        with self.assertRaises(orm.ValidationError) as e:
            Book(title="x" * 201, price="abc", author=self.ann).save()
        self.assertEqual(set(e.exception.errors), {"title", "price"})
        with self.assertRaises(orm.ValidationError):
            Book(price=1, author=self.ann).save()  # title required
        with self.assertRaises(orm.ValidationError):
            Author.objects.filter(id=self.ann.id).update(joined=dt.datetime(2020, 1, 1))  # naive datetime, tz field
        with self.assertRaises(TypeError):
            Book(nope=1)
        with self.assertRaises(orm.ValidationError):
            Book.objects.filter(id=self.b1.id).update(pages="many")
        with self.assertRaises(orm.ValidationError):
            Book(title="big", price=decimal.Decimal("123456789012"), author=self.ann).save()  # > 10 digits

    def test_integrity(self):
        with self.assertRaises(orm.IntegrityError):
            Author.objects.create(name="Dup", email="ann@x.io")
        self.assertEqual(Author.objects.count(), 2)  # nothing half-written
        obj, created = Publisher.objects.get_or_create(name="Acme")
        self.assertFalse(created)
        obj, created = Publisher.objects.get_or_create(name="New")
        self.assertTrue(created and obj.pk)

    # -- queries ------------------------------------------------------------------
    def test_lookups(self):
        T = lambda qs: sorted(b.title for b in qs)
        self.assertEqual(T(Book.objects.filter(price__gt=10)), ["Go 100%", "Rust_book"])
        self.assertEqual(T(Book.objects.filter(price__lte="12.50")), ["Go 100%", "Zig"])
        self.assertEqual(T(Book.objects.filter(title__contains="100%")), ["Go 100%"])
        self.assertEqual(T(Book.objects.filter(title__contains="_")), ["Rust_book"])  # _ is literal, not a wildcard
        self.assertEqual(T(Book.objects.filter(title__icontains="RUST")), ["Rust_book"])
        self.assertEqual(T(Book.objects.filter(title__startswith="Z")), ["Zig"])
        self.assertEqual(T(Book.objects.filter(title__iexact="zig")), ["Zig"])
        self.assertEqual(T(Book.objects.filter(title__in=["Zig", "nope"])), ["Zig"])
        self.assertEqual(T(Book.objects.filter(title__in=[])), [])
        self.assertEqual(T(Book.objects.filter(published__isnull=False)), ["Go 100%"])
        self.assertEqual(T(Book.objects.filter(pages__range=(50, 150))), ["Go 100%"])
        self.assertEqual(T(Book.objects.filter(active=False)), ["Rust_book"])
        self.assertEqual(T(Book.objects.filter(blurb=None)), ["Go 100%", "Rust_book", "Zig"])
        self.assertEqual(T(Book.objects.exclude(author=self.ann)), ["Zig"])
        self.assertEqual(T(Book.objects.filter(title__ne="Zig")), ["Go 100%", "Rust_book"])

    def test_same_shape_queries_share_sql_but_not_values(self):
        def titles(qs):
            return sorted(b.title for b in qs)
        B = Book.objects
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
        self.assertEqual(T(Book.objects.filter(Q(price__lt=10) | Q(active=False))), ["Rust_book", "Zig"])
        self.assertEqual(T(Book.objects.filter(~Q(author__name="Ann"))), ["Zig"])
        self.assertEqual(T(Book.objects.filter(author__publisher__name="Acme")), ["Go 100%", "Rust_book"])
        self.assertEqual(T(Book.objects.filter(author__id=self.bob.id)), ["Zig"])
        self.assertEqual(T(Book.objects.filter(pages__lt=F("price") * 10)), ["Go 100%"])  # 300 < 300 is false
        self.assertEqual(T(Book.objects.filter(pages__lte=F("price") * 10)), ["Go 100%", "Rust_book"])

    def test_order_slice_count_first(self):
        self.assertEqual([b.title for b in Book.objects.order_by("-price")], ["Rust_book", "Go 100%", "Zig"])
        self.assertEqual([b.title for b in Book.objects.order_by("author__name", "title")],
                         ["Go 100%", "Rust_book", "Zig"])
        self.assertEqual([b.title for b in Book.objects.order_by("price")[1:3]], ["Go 100%", "Rust_book"])
        self.assertEqual([b.title for b in Book.objects.order_by("price")[1:]], ["Go 100%", "Rust_book"])
        self.assertEqual(Book.objects.order_by("price")[2].title, "Rust_book")
        self.assertEqual(Book.objects.count(), 3)
        self.assertEqual(Book.objects.filter(author=self.ann).count(), 2)
        self.assertEqual(Book.objects.order_by("-title").first().title, "Zig")
        self.assertIsNone(Book.objects.filter(title="none").first())
        with self.assertRaises(Book.MultipleObjectsReturned):
            Book.objects.get(author=self.ann)

    def test_values(self):
        rows = Book.objects.filter(author=self.bob).values("title", "author__name", "price")
        self.assertEqual(list(rows), [{"title": "Zig", "author__name": "Bob", "price": decimal.Decimal("7.99")}])
        self.assertEqual(sorted(Book.objects.values_list("title", flat=True)), ["Go 100%", "Rust_book", "Zig"])
        self.assertEqual(Book.objects.filter(title="Zig").values_list("title", "pages")[0], ("Zig", None))

    def test_relations(self):
        b = Book.objects.get(id=self.b1.id)
        self.assertEqual(b.author.name, "Ann")         # lazy load
        self.assertEqual(b.author_id, self.ann.id)
        self.assertEqual(sorted(x.title for x in self.ann.books), ["Go 100%", "Rust_book"])
        self.ann.books.create(title="New", price=1)
        self.assertEqual(self.ann.books.count(), 3)
        self.assertEqual([a.name for a in self.pub.authors], ["Ann"])

    def test_select_related_and_prefetch(self):
        qs = Book.objects.select_related("author__publisher").order_by("title")
        books = list(qs)
        self.assertEqual(books[0].__dict__["_cache"]["author"].name, "Ann")
        self.assertEqual(books[0].author.publisher.name, "Acme")
        self.assertIsNone(books[2].author.publisher)   # Bob has no publisher: LEFT JOIN gives None
        authors = list(Author.objects.prefetch_related("books").order_by("name"))
        self.assertEqual(sorted(b.title for b in authors[0].books), ["Go 100%", "Rust_book"])
        self.assertEqual([b.title for b in authors[1].books], ["Zig"])
        books = list(Book.objects.prefetch_related("author"))
        self.assertTrue(all(b.__dict__["_cache"]["author"].pk == b.author_id for b in books))

    def test_aggregates(self):
        r = Book.objects.aggregate(n=Count("id"), total=Sum("price"), avg=Avg("pages"), lo=Min("price"),
                                   hi=Max("price"), authors=Count("author", distinct=True))
        self.assertEqual(r["n"], 3)
        self.assertEqual(r["total"], decimal.Decimal("50.49"))
        self.assertEqual(r["avg"], 200.0)
        self.assertEqual((r["lo"], r["hi"]), (decimal.Decimal("7.99"), decimal.Decimal("30.00")))
        self.assertEqual(r["authors"], 2)
        self.assertEqual(Book.objects.filter(author__name="Ann").aggregate(n=Count("*"))["n"], 2)

    def test_bulk_update_delete(self):
        n = Book.objects.filter(author__name="Ann").update(price=F("price") * 2, active=True)
        self.assertEqual(n, 2)
        self.assertEqual(Book.objects.get(id=self.b1.id).price, decimal.Decimal("25.00"))
        self.assertEqual(Book.objects.filter(author__publisher__name="Acme").delete(), 2)
        self.assertEqual(Book.objects.count(), 1)

    def test_cascade_and_set_null(self):
        self.pub.delete()
        self.assertIsNone(Author.objects.get(id=self.ann.id).publisher_id)
        self.ann.delete()
        self.assertEqual([b.title for b in Book.objects.all()], ["Zig"])

    def test_many_to_many(self):
        go, rust = Label.objects.create(name="go"), Label.objects.create(name="rust")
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
        self.assertEqual(sorted(b.title for b in Book.objects.filter(labels__name="rust")), ["Rust_book", "Zig"])
        self.assertEqual(sorted(l.name for l in Label.objects.filter(books__author__name="Bob")), ["rust", "zig"])
        self.assertEqual(Book.objects.filter(labels__name__in=["rust", "zig"]).count(), 2)  # Zig counted once
        self.assertEqual(len(Book.objects.filter(labels__name__in=["rust", "zig"]).distinct()), 2)
        # prefetch both ways: no query per object
        books = {b.title: b for b in Book.objects.prefetch_related("labels")}
        self.assertEqual(sorted(l.name for l in books["Zig"].labels), ["rust", "zig"])
        labels = {l.name: l for l in Label.objects.prefetch_related("books")}
        self.assertEqual(sorted(b.title for b in labels["rust"].books), ["Rust_book", "Zig"])
        self.b3.labels.clear()
        self.assertEqual(self.b3.labels.count(), 0)
        rust.delete()                                          # link rows go with it (ON DELETE CASCADE)
        self.assertEqual(Book.objects.filter(labels__name="rust").count(), 0)

    def test_reverse_filters(self):
        self.assertEqual([a.name for a in Author.objects.filter(books__title="Zig")], ["Bob"])
        self.assertEqual([a.name for a in Author.objects.filter(books__price__gt=10).distinct()], ["Ann"])
        self.assertEqual(Author.objects.filter(books__price__gt=10).count(), 1)  # Ann has two such books
        self.assertEqual([p.name for p in Publisher.objects.filter(authors__books__title="Rust_book")], ["Acme"])
        self.assertEqual(list(Author.objects.filter(books__isnull=True)), [])

    def test_annotate_group_by(self):
        rows = Author.objects.annotate(n=Count("books"), spent=Sum("books__price")).order_by("-n", "name")
        self.assertEqual([(a.name, a.n, a.spent) for a in rows],
                         [("Ann", 2, decimal.Decimal("42.50")), ("Bob", 1, decimal.Decimal("7.99"))])
        self.assertEqual([a.name for a in Author.objects.annotate(n=Count("books")).filter(n__gt=1)], ["Ann"])
        self.assertEqual(Author.objects.annotate(n=Count("books")).filter(n__gte=1).count(), 2)
        totals = Book.objects.values("author__name").annotate(total=Sum("price"), n=Count("id")).order_by("author__name")
        self.assertEqual(list(totals), [{"author__name": "Ann", "total": decimal.Decimal("42.50"), "n": 2},
                                        {"author__name": "Bob", "total": decimal.Decimal("7.99"), "n": 1}])
        top = Book.objects.values("author__name").annotate(total=Sum("price")).order_by("-total")[:1]
        self.assertEqual(top[0]["author__name"], "Ann")
        lonely = Publisher.objects.create(name="Empty")
        self.assertEqual({p.name: p.n for p in Publisher.objects.annotate(n=Count("authors"))},
                         {"Acme": 1, "Empty": 0})
        with self.assertRaises(ValueError):
            Author.objects.annotate(name=Count("books"))  # clashes with a field

    def test_migrations(self):
        db, q = self.db, self.db.dialect.quote
        for tname in MIG_TABLES:
            if migrations.table_columns(db, tname):
                db.execute("DROP TABLE %s" % q(tname))
        v1 = [ParentV1, ChildV1]

        def create(db):
            for stmt in orm.migrate(v1, db, dry_run=True):
                db.execute(stmt)

        def bad(db):
            db.execute("UPDATE %s SET %s = 'changed'" % (q("mig_parents"), q("title")))
            db.execute("SELECT nope")

        steps = [migrations.Migration("0001_create", create, down=lambda db: orm.drop_tables(v1, db))]
        self.assertEqual(migrations.upgrade(db, steps, dry_run=True), ["0001_create"])   # runs nothing
        self.assertEqual(migrations.table_columns(db, "mig_parents"), [])
        self.assertEqual(migrations.upgrade(db, steps), ["0001_create"])
        self.assertEqual(migrations.upgrade(db, steps), [])            # each runs once
        p = ParentV1.objects.create(title="first", qty=3)
        with self.assertRaises(orm.DatabaseError):
            migrations.upgrade(db, steps + [migrations.Migration("0002_bad", bad)])
        if db.dialect.name in migrations._TRANSACTIONAL_DDL:              # a failing migration leaves nothing behind
            self.assertEqual(ParentV1.objects.get(id=p.id).title, "first")
        self.assertEqual(migrations._applied(db), ["0001_create"])
        with self.assertRaises(ValueError):                               # no down: nothing is reverted
            migrations.downgrade(db, [migrations.Migration("0001_create", create)])
        self.assertEqual(migrations.downgrade(db, steps, dry_run=True), ["0001_create"])
        self.assertEqual(migrations.downgrade(db, steps), ["0001_create"])
        self.assertEqual(migrations.table_columns(db, "mig_parents"), [])
        with self.assertRaises(TypeError):
            migrations.Migration("x", ["not a function"])
        db.execute("DROP TABLE %s" % q("hayabusa_migrations"))

    def test_migration_files(self):
        db, q = self.db, self.db.dialect.quote
        tables = ["mf_tickets", "mf_statuses", "hayabusa_migrations"]

        def clear():
            for tname in tables:
                if migrations.table_columns(db, tname):
                    db.execute("DROP TABLE %s" % q(tname))

        def names():
            return dict(StatusV1.objects.order_by("code").values_list("code", "name"))
        clear()
        d = os.path.join(tempfile.mkdtemp(), "migrations")
        was, db.migrations = db.migrations, d                             # the files are written for this database
        self.addCleanup(setattr, db, "migrations", was)
        v1, v2 = [StatusV1, TicketV1], [StatusV2, TicketV2]
        same = {"missing_tables": [], "missing_columns": {}, "extra_columns": {}}

        def write(name, *up):  # a data migration: an empty file, filled in by hand
            path = migrations.new(d, name)
            with open(path, "w") as f:
                f.write("def up(db):\n%s\n\ndef down(db):\n    pass\n" % "".join("    db.execute(%s)\n" % x for x in up))
            return os.path.basename(path)

        self.assertEqual(os.path.basename(orm.make_migration(v1)), "0001_initial.py")
        with self.assertRaisesRegex(ValueError, "0001_initial"):          # compared with the database: apply it first
            orm.make_migration(v1)
        self.assertEqual(migrations.upgrade(db), ["0001_initial"])
        self.assertIsNone(orm.make_migration(v1))                         # the models and the database agree
        self.assertEqual(write("statuses", repr("INSERT INTO mf_statuses (code, name) VALUES ('open', 'Open'), ('old', 'Old')")),
                         "0002_statuses.py")
        self.assertEqual(migrations.upgrade(db), ["0002_statuses"])
        self.assertEqual(names(), {"old": "Old", "open": "Open"})
        t = TicketV1.objects.create(title="t1", legacy=7, status_id="old")
        # retire "old": without moving the tickets first, the foreign key refuses the delete and nothing changes
        write("retire_old", repr("DELETE FROM mf_statuses WHERE code = 'old'"))
        with self.assertRaises(orm.IntegrityError):
            migrations.upgrade(db)
        self.assertEqual(names(), {"old": "Old", "open": "Open"})
        os.remove(os.path.join(d, "0003_retire_old.py"))
        write("retire_old",                                               # named parameters, as in any db.execute()
              "'UPDATE mf_tickets SET status_id = :new WHERE status_id = :old', new='open', old='old'",
              "'DELETE FROM mf_statuses WHERE code = :old', old='old'")
        self.assertEqual(migrations.upgrade(db), ["0003_retire_old"])
        self.assertEqual(TicketV1.objects.get(id=t.id).status_id, "open")
        self.assertEqual(names(), {"open": "Open"})
        # a schema change: v2 adds note (indexed) and no longer has legacy
        path = orm.make_migration(v2, "Add note")
        self.assertEqual(os.path.basename(path), "0004_add_note.py")
        with open(path) as f:
            text = f.read()
        self.assertIn("def up(db):\n    db.execute(", text)
        self.assertNotIn("import", text)                                  # plain SQL: the file does not use the ORM
        self.assertEqual(migrations.upgrade(db), ["0004_add_note"])
        self.assertEqual(orm.diff(v2, db), same)
        self.assertIsNone(orm.make_migration(v2))
        TicketV2.objects.filter(id=t.id).update(note="n" * 50)
        with self.assertRaisesRegex(NotImplementedError, "mf_tickets.legacy"):   # a dropped column's definition is gone
            migrations.downgrade(db)
        if db.dialect.name in migrations._TRANSACTIONAL_DDL:
            self.assertEqual(orm.diff(v2, db), same)
        legacy = "db.execute(%r)" % ("ALTER TABLE %s ADD %s INTEGER" % (q("mf_tickets"), q("legacy")))
        with open(path, "w") as f:                                        # so write that line by hand
            f.write(re.sub(r"raise NotImplementedError\(.*\)", lambda m: legacy, text))
        if db.dialect.name in migrations._TRANSACTIONAL_DDL:
            self.assertEqual(migrations.downgrade(db), ["0004_add_note"])
            self.assertEqual(orm.diff(v1, db), same)
            self.assertEqual(TicketV1.objects.get(id=t.id).title, "t1")
            self.assertEqual(migrations.downgrade(db, to="base"), ["0003_retire_old", "0002_statuses", "0001_initial"])
            self.assertEqual(migrations.table_columns(db, "mf_tickets"), [])
            self.assertEqual(migrations.upgrade(db), ["0001_initial", "0002_statuses", "0003_retire_old", "0004_add_note"])
            self.assertEqual(names(), {"open": "Open"})
        with self.assertRaises(ValueError):                               # NOT NULL without a default
            orm.make_migration([StatusV2, TicketV3])
        # a migration is plain Python: it can use the models, through the database it is given
        steps = [migrations.Migration("9001_py", lambda db: StatusV2.objects.using(db).create(code="x", name="X"),
                                      down=lambda db: db.execute("DELETE FROM mf_statuses WHERE code = 'x'"))]
        self.assertEqual(migrations.upgrade(db, steps), ["9001_py"])
        self.assertEqual(names()["x"], "X")
        self.assertEqual(migrations.downgrade(db, steps), ["9001_py"])
        self.assertNotIn("x", names())
        clear()

    def test_query_named_params(self):
        q = self.db.dialect.quote
        books = q("books")
        sql = "SELECT %s FROM %s WHERE author_id = :a AND title IN (:titles) AND title <> ':a' ORDER BY %s" % (
            q("title"), books, q("title"))
        self.assertEqual(self.db.query(sql, a=self.ann, titles=["Go 100%", "Rust_book", "Zig"]),
                         [{"title": "Go 100%"}, {"title": "Rust_book"}])   # instance -> its pk; list -> IN
        self.assertEqual(self.db.query_value("SELECT COUNT(*) FROM %s WHERE title = :t" % books, t="x' OR '1'='1"),
                         0)                                                # values are bound, never pasted
        with self.assertRaises(ValueError):
            self.db.query(sql, a=1)                                            # :titles missing
        with self.assertRaises(ValueError):
            self.db.query(sql, a=1, titles=["x"], typo=2)                      # :typo not in the SQL
        with self.assertRaises(ValueError):
            self.db.query(sql, a=1, titles=[])
        one = "SELECT %s AS t, %s AS p FROM %s WHERE %s = :t" % (q("title"), q("pages"), books, q("title"))
        self.assertEqual(self.db.query_one(one, t="Zig"), {"t": "Zig", "p": None})
        self.assertIsNone(self.db.query_one(one, t="nope"))
        self.assertIsNone(self.db.query_value("SELECT %s FROM %s WHERE %s = :t" % (q("pages"), books, q("title")), t="nope"))
        with self.assertRaises(orm.MultipleObjectsReturned):
            self.db.query_one("SELECT %s FROM %s" % (q("title"), books))
        with self.assertRaises(orm.MultipleObjectsReturned):
            self.db.query_value("SELECT %s FROM %s" % (q("title"), books))
        with self.assertRaises(ValueError):
            self.db.query_value(one, t="Zig")                                  # two columns
        with self.assertRaises(ValueError):                                # two columns both named "id"
            self.db.query("SELECT b.%s, a.%s FROM %s b JOIN %s a ON a.%s = b.%s" % (
                q("id"), q("id"), books, q("authors"), q("id"), q("author_id")))
        self.assertEqual(self.db.execute("UPDATE %s SET %s = :p WHERE %s = :a" % (books, q("pages"), q("author_id")),
                                         p=5, a=self.ann), 2)            # writes return the rows changed

    def test_bind(self):
        class Loose(orm.Model):
            __table__ = "loose_test"
            name = orm.Text()
        with self.assertRaisesRegex(RuntimeError, r"Loose is not bound to a database: call db.bind\(\[Loose\]\)"):
            Loose.objects.count()
        with self.assertRaises(RuntimeError):
            Loose(name="x").save()
        other = Database(self.url)
        other.bind([Loose])
        self.assertIs(Loose._meta.db, other)
        self.assertEqual(other.models, [Loose])
        other.bind([Loose])
        self.assertEqual(other.models, [Loose])                            # binding twice adds it once
        self.assertIs(Book._meta.m2m["labels"].through._meta.db, self.db)  # link tables are bound with their model
        self.assertEqual(Loose.objects.using(self.db).sql()[0], 'SELECT t0.%s, t0.%s FROM %s t0' % (
            self.db.dialect.quote("id"), self.db.dialect.quote("name"), self.db.dialect.quote("loose_test")))
        other.close()

    def test_transactions(self):
        with self.assertRaises(RuntimeError):
            with self.db.transaction():
                Publisher.objects.create(name="Gone")
                raise RuntimeError
        self.assertFalse(Publisher.objects.filter(name="Gone").exists())
        with self.db.transaction():
            Publisher.objects.create(name="Kept")
            try:
                with self.db.transaction():
                    Publisher.objects.create(name="Inner")
                    raise ValueError
            except ValueError:
                pass
        self.assertTrue(Publisher.objects.filter(name="Kept").exists())
        self.assertFalse(Publisher.objects.filter(name="Inner").exists())

    def test_bulk_create_and_raw(self):
        objs = Publisher.objects.bulk_create(Publisher(name="P%d" % i) for i in range(50))
        self.assertTrue(all(o.pk for o in objs))
        self.assertEqual(Publisher.objects.filter(name__startswith="P").count(), 50)
        books = Book.objects.bulk_create(Book(title="bulk%d" % i, author=self.bob) for i in range(3))  # auto_now fields
        self.assertTrue(all(b.updated and b.pk for b in books))
        q = self.db.dialect.quote
        rows = Book.objects.raw("SELECT * FROM %s WHERE %s = %s" % (q("books"), q("title"), self.db.dialect.param(1)),
                                ["Zig"])
        self.assertEqual([r.title for r in rows], ["Zig"])

    def test_injection_attempts(self):
        evil = "x'; DROP TABLE books; --"
        self.assertEqual(list(Book.objects.filter(title=evil)), [])
        Book.objects.create(title=evil, author=self.bob)
        self.assertEqual(Book.objects.get(title=evil).title, evil)
        for bad in ({"title; DROP TABLE books": 1}, {"title__gt) OR (1=1": 1}):
            with self.assertRaises(ValueError):
                list(Book.objects.filter(**bad))
        with self.assertRaises(ValueError):
            list(Book.objects.order_by("title; DROP TABLE books"))
        self.assertEqual(Book.objects.count(), 4)


@needs_pg
class Integration(unittest.TestCase):
    def test_threads_and_server_json(self):
        import threading
        from hayabusa import Hayabusa
        db = Database("postgresql://postgres@127.0.0.1:5433/postgres")
        bind_all(db)
        orm.drop_tables(MODELS, db)
        orm.migrate(MODELS, db)
        a = Author.objects.create(name="T", email="t@x")
        errors = []

        def work(i):
            try:
                for j in range(20):
                    Book.objects.create(title="b%d-%d" % (i, j), price="1.10", author=a)
                    Book.objects.filter(title__startswith="b%d-" % i).count()
            except Exception as e:  # each thread must get its own connection
                errors.append(e)
            finally:
                db.close()
        ts = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errors, [])
        self.assertEqual(Book.objects.count(), 160)
        app = Hayabusa()
        app.get("/b", lambda c: c.json(Book.objects.select_related("author").order_by("id")[:1].values(
            "title", "price", "isbn", "updated", "author__name")[0]))
        app.get("/obj", lambda c: c.json(Book.objects.order_by("id").first()))
        st, _, body = app.request("/b")
        import json
        d = json.loads(body)
        self.assertEqual((st, d["price"], d["author__name"]), (200, "1.10", "T"))
        uuid.UUID(d["isbn"])
        dt.datetime.fromisoformat(d["updated"])
        self.assertEqual(app.request("/obj")[0], 200)
        orm.drop_tables(MODELS, db)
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
        db.execute("DROP TABLE IF EXISTS lim_t")
        db.execute("CREATE TABLE lim_t (n integer)")
        seen, most = set(), [0]

        def fn(i):
            for j in range(15):
                with db.transaction():  # the connection must stay this thread's for the whole block
                    c = db._tl.h.c
                    seen.add(id(c))
                    most[0] = max(most[0], len(db._held))
                    db.execute("INSERT INTO lim_t (n) VALUES (:n)", n=i)
                    self.assertIs(db._tl.h.c, c)
                db.query_value("SELECT COUNT(*) FROM lim_t")
        self.assertEqual(self.run_threads(db, 12, fn), [])
        self.assertEqual(db.query_value("SELECT COUNT(*) FROM lim_t"), 180)
        self.assertLessEqual(most[0], 3)
        self.assertLessEqual(len(seen), 3)  # connections are reused, not reopened
        self.assertFalse([h for h in db._held if h.busy])
        db.execute("DROP TABLE lim_t")
        return db

    def test_sqlite(self):
        import tempfile
        self.check_limit("sqlite:///" + os.path.join(tempfile.mkdtemp(), "lim.db").replace(os.sep, "/"), "?").close()

    @needs_pg
    def test_postgres(self):
        db = self.check_limit("postgresql://postgres@127.0.0.1:5433/postgres", "?")
        pids = set()
        self.assertEqual(self.run_threads(db, 12, lambda i: pids.add(db.query_value("SELECT pg_backend_pid()"))), [])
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
        with self.assertRaises(orm.DatabaseError):
            db.query_value("SELECT 1")
        threading.Timer(0.1, leave.set).start()  # freed while we wait: the query goes through
        self.assertEqual(db.query_value("SELECT 1"), 1)
        t.join()
        self.assertEqual(db.query_value("SELECT 1"), 1)  # and a connection whose thread has ended is taken over


@needs_pg
class MigrationLockTests(unittest.TestCase):
    def test_servers_that_migrate_at_once_take_turns(self):
        import threading
        url = "postgresql://postgres@127.0.0.1:5433/postgres"
        setup = Database(url)
        for tname in ("lock_t", "hayabusa_migrations"):
            setup.execute("DROP TABLE IF EXISTS %s" % tname)
        running, overlap = [0], [0]

        def slow(db):
            running[0] += 1
            overlap[0] = max(overlap[0], running[0])
            time.sleep(0.4)
            db.execute("CREATE TABLE lock_t (n integer)")  # a second run would fail here
            running[0] -= 1
        steps = [migrations.Migration("0001_slow", migrations.RunPython(slow))]
        applied, errors = [], []

        def server():  # its own Database: separate connections, like separate servers
            db = Database(url)
            try:
                applied.extend(migrations.upgrade(db, steps))
            except Exception as e:
                errors.append(e)
            finally:
                db.close()
        ts = [threading.Thread(target=server) for _ in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual((errors, applied, overlap[0]), ([], ["0001_slow"], 1))
        self.assertTrue(setup.query_value("SELECT pg_try_advisory_lock(4841424142555341)"))  # released at the end
        setup.execute("SELECT pg_advisory_unlock(4841424142555341)")
        for tname in ("lock_t", "hayabusa_migrations"):
            setup.execute("DROP TABLE IF EXISTS %s" % tname)
        setup.close()


class SQLiteTests(Suite, unittest.TestCase):
    url = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "orm_test.db")


@needs_pg
class PostgresTests(Suite, unittest.TestCase):
    url = "postgresql://postgres@127.0.0.1:5433/postgres"


class DbModelTests(unittest.TestCase):
    """class X(db.Model) is bound to db without bind(); columns are descriptors"""

    def test_db_model(self):
        from hayabusa.db import Model, Text, Int, ForeignKey, ManyToMany
        db = Database("sqlite:///" + os.path.join(tempfile.mkdtemp(), "m.db"))
        other = Database("sqlite:///" + os.path.join(tempfile.mkdtemp(), "o.db"))
        self.assertIs(db.Model, db.Model)                                # one base per database
        self.assertIsNot(db.Model, other.Model)

        class DbmWriter(db.Model):
            name = Text(max_length=20)

        class DbmNovel(db.Model):
            title = Text(max_length=20)
            pages = Int(null=True)
            writer = ForeignKey(DbmWriter, related_name="novels")
            genres = ManyToMany("DbmGenre", related_name="novels")

        class DbmGenre(db.Model):
            name = Text(max_length=20)

        class DbmEvent(other.Model):
            kind = Text(max_length=20)

        self.assertEqual(db.models, [DbmWriter, DbmNovel, DbmGenre])
        self.assertEqual(other.models, [DbmEvent])
        self.assertIs(DbmNovel._meta.db, db)
        self.assertIs(DbmEvent._meta.db, other)
        self.assertNotIn("Model", Model._registry)                        # the base is not a table
        orm.migrate(db.models)
        orm.migrate(other.models)
        self.assertEqual(sorted(migrations.table_columns(db, "dbm_novels")), ["id", "pages", "title", "writer_id"])
        self.assertEqual(migrations.table_columns(other, "dbm_novels"), [])

        w = DbmWriter.objects.create(name="Ann")
        n = DbmNovel.objects.create(title="Go", writer=w)
        g = DbmGenre.objects.create(name="sf")
        n.genres.add(g)                                                   # the link table uses db too
        self.assertEqual([x.name for x in n.genres.all()], ["sf"])
        self.assertEqual(DbmNovel.objects.get(writer__name="Ann").title, "Go")
        # on the class a column, on an instance its value
        self.assertIsInstance(DbmNovel.title, Text)
        self.assertIsInstance(DbmNovel.writer_id, ForeignKey)             # the column of a foreign key
        self.assertIs(DbmNovel.writer, DbmNovel.writer_id)
        self.assertEqual((n.title, n.pages, n.writer_id, n.writer.name), ("Go", None, w.id, "Ann"))
        bare = DbmNovel.__new__(DbmNovel)                                 # no values loaded
        self.assertIsNone(bare.title)
        db.close()
        other.close()


class GeneratedSQL(unittest.TestCase):
    """SQL for databases not available here: checked as text, not executed"""

    def sql(self, url, qs):
        return qs.using(Database(url)).sql()

    def test_mysql(self):
        sql, params = self.sql("mysql://u:p@h/db", Book.objects.filter(author__name__icontains="a", price__gt=5)
                               .order_by("-price")[10:20])
        self.assertIn("FROM `books` t0 LEFT JOIN `authors` t1 ON t0.`author_id` = t1.`id`", sql)
        self.assertIn("LOWER(t1.`name`) LIKE LOWER(%s) ESCAPE '!'", sql)
        self.assertTrue(sql.endswith("ORDER BY t0.`price` DESC LIMIT 10 OFFSET 10"))
        self.assertEqual(params, ["%a%", 5])
        ddl = orm.create_table_sql(Book, orm.MySQLDialect())
        self.assertIn("`id` INT AUTO_INCREMENT PRIMARY KEY", ddl[0])
        self.assertIn("`tags` JSON NOT NULL", ddl[0])
        self.assertIn("`blurb` LONGTEXT", ddl[0])
        self.assertIn("REFERENCES `authors` (`id`) ON DELETE CASCADE", ddl[0])

    def test_mssql(self):
        sql, _ = self.sql("mssql://u:p@h/db", Book.objects.filter(title="x")[5:10])
        self.assertIn("FROM [books] t0 WHERE t0.[title] = ?", sql)
        self.assertTrue(sql.endswith("ORDER BY (SELECT NULL) OFFSET 5 ROWS FETCH NEXT 5 ROWS ONLY"))
        ddl = orm.create_table_sql(Book, orm.MSSQLDialect())
        self.assertIn("[id] INT IDENTITY(1,1) PRIMARY KEY", ddl[0])
        self.assertIn("[isbn] UNIQUEIDENTIFIER NOT NULL", ddl[0])
        self.assertIn("[updated] DATETIMEOFFSET NOT NULL", ddl[0])
        d = orm.MSSQLDialect()
        self.assertEqual(d.concat_insert_returning("[t]", ["[a]"], ["?"], "[id]"),
                         "INSERT INTO [t] ([a]) OUTPUT INSERTED.[id] VALUES (?)")

    def test_oracle(self):
        sql, params = self.sql("oracle://u:p@h/svc", Book.objects.filter(title__in=["a", "b"]).order_by("title")[:3])
        self.assertIn('WHERE t0."title" IN (:1, :2)', sql)
        self.assertTrue(sql.endswith("OFFSET 0 ROWS FETCH NEXT 3 ROWS ONLY"))
        ddl = orm.create_table_sql(Book, orm.OracleDialect())
        self.assertIn('"id" NUMBER(10) GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY', ddl[0])
        self.assertIn('"blurb" CLOB', ddl[0])
        self.assertIn('"active" NUMBER(1) NOT NULL', ddl[0])

    def test_migration_sql(self):
        my, ms, ora = (Database(u) for u in ("mysql://u:p@h/d", "mssql://u:p@h/d", "oracle://u:p@h/d"))
        self.assertEqual(orm._drop_column_sql(orm._dialect(ms), "t", "c"),
                         ["DROP INDEX IF EXISTS [ix_t_c] ON [t]", "ALTER TABLE [t] DROP COLUMN [c]"])
        self.assertEqual(orm._drop_column_sql(orm._dialect(my), "t", "c"), ["ALTER TABLE `t` DROP COLUMN `c`"])
        sql, _ = Author.objects.using(ms).annotate(n=Count("books")).order_by("-n")[:5].sql()
        self.assertIn("GROUP BY t0.[id], t0.[name]", sql)
        self.assertIn("ORDER BY COUNT(t1.[id]) DESC OFFSET 0 ROWS FETCH NEXT 5 ROWS ONLY", sql)
        sql, _ = Book.objects.using(ora).filter(labels__name="go").sql()
        self.assertIn('LEFT JOIN "books_labels" t1 ON t1."book_id" = t0."id" LEFT JOIN "labels" t2 ON t2."id" = t1."label_id"', sql)

    def test_update_subquery_shape(self):
        db = Database("mysql://u:p@h/db")
        qs = Book.objects.using(db).filter(author__name="Ann")
        comp = orm._Compiler(Book, db)
        sub = qs._pk_subquery(comp)
        self.assertTrue(sub.startswith("SELECT `id` FROM (SELECT t0.`id` FROM `books` t0 LEFT JOIN"))
        self.assertTrue(sub.endswith(") sub"))  # double wrap: MySQL forbids selecting the updated table directly


if __name__ == "__main__":
    unittest.main(verbosity=1)
