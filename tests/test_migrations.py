"""hayabusa.migrations without the ORM: files, upgrade, downgrade, status.
Runs on Linux, macOS and Windows:   python tests/test_migrations.py"""
import os
import subprocess
import sys
import tempfile
import unittest

from hayabusa import migrations
from hayabusa.db import Database


class RawMigrationTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "migrations")
        self.db = Database("sqlite:///" + os.path.join(self.dir, "app.db"), migrations=self.path)

    def fill(self, name, up, down):
        file = migrations.new(self.path, name)
        with open(file, "w") as f:
            f.write("def up(db):\n    db.execute(%r)\n\n\ndef down(db):\n    db.execute(%r)\n" % (up, down))
        return os.path.basename(file)[:-3]

    def test_new_file_must_be_filled_in(self):
        migrations.new(self.path, "later")
        with self.assertRaises(NotImplementedError):
            migrations.upgrade(self.db)
        self.assertEqual(migrations.status(self.db)["pending"], ["0001_later"])
        with open(os.path.join(self.path, "0002_empty.py"), "w") as f:
            f.write("x = 1\n")
        with self.assertRaisesRegex(ValueError, "0002_empty defines no up"):
            migrations.status(self.db)

    def test_up_is_plain_python(self):
        """a check is an if: this one adopts a table the database already has"""
        self.db.execute("CREATE TABLE tickets (id INTEGER PRIMARY KEY)")
        file = migrations.new(self.path, "tickets")
        with open(file, "w") as f:
            f.write("from hayabusa import migrations\n\n\ndef up(db):\n"
                    "    if not migrations.table_columns(db, 'tickets'):\n"
                    "        db.execute('CREATE TABLE tickets (id INTEGER PRIMARY KEY)')\n"
                    "    for n in (1, 2):\n        db.execute('INSERT INTO tickets (id) VALUES (:n)', n=n)\n")
        self.assertEqual(migrations.upgrade(self.db, dry_run=True), ["0001_tickets"])
        self.assertEqual(self.db.query_value("SELECT COUNT(*) FROM tickets"), 0)
        self.assertEqual(migrations.upgrade(self.db), ["0001_tickets"])
        self.assertEqual(self.db.query_value("SELECT COUNT(*) FROM tickets"), 2)
        with self.assertRaises(ValueError):                    # no down(db)
            migrations.downgrade(self.db)

    def test_files_upgrade_downgrade_status(self):
        a = self.fill("tickets", "CREATE TABLE tickets (id INTEGER PRIMARY KEY)", "DROP TABLE tickets")
        b = self.fill("status", "ALTER TABLE tickets ADD status TEXT", "ALTER TABLE tickets DROP COLUMN status")
        self.assertEqual((a, b), ("0001_tickets", "0002_status"))
        self.assertEqual(migrations.status(self.db), {"applied": [], "pending": [a, b], "unknown": []})
        self.assertEqual(migrations.upgrade(self.db), [a, b])
        self.assertEqual(migrations.table_columns(self.db, "tickets"), ["id", "status"])
        self.assertEqual(migrations.upgrade(self.db), [])
        self.assertEqual(migrations.downgrade(self.db), [b])
        self.assertEqual(migrations.table_columns(self.db, "tickets"), ["id"])
        self.assertEqual(migrations.upgrade(self.db), [b])

    def test_unknown_from_another_branch(self):
        a = self.fill("tickets", "CREATE TABLE tickets (id INTEGER PRIMARY KEY)", "DROP TABLE tickets")
        b = self.fill("status", "ALTER TABLE tickets ADD status TEXT", "ALTER TABLE tickets DROP COLUMN status")
        migrations.upgrade(self.db)
        os.remove(os.path.join(self.path, b + ".py"))       # checked out a branch without it
        c = self.fill("notes", "CREATE TABLE notes (id INTEGER PRIMARY KEY)", "DROP TABLE notes")
        self.assertEqual(c, "0002_notes")                     # numbered from this branch's files
        self.assertEqual(migrations.status(self.db), {"applied": [a], "pending": [c], "unknown": [b]})
        with self.assertLogs("hayabusa", "WARNING") as logs:
            self.assertEqual(migrations.upgrade(self.db), [c])   # applies, leaves b alone
        self.assertIn(b, logs.output[0])
        self.assertIn("status", migrations.table_columns(self.db, "tickets"))

    def test_each_database_has_its_own_folder(self):
        self.fill("tickets", "CREATE TABLE tickets (id INTEGER PRIMARY KEY)", "DROP TABLE tickets")
        other = Database("sqlite:///" + os.path.join(self.dir, "other.db"), migrations=os.path.join(self.dir, "other"))
        file = migrations.new(other.migrations, "events")
        with open(file, "w") as f:
            f.write("def up(db):\n    db.execute('CREATE TABLE events (id INTEGER PRIMARY KEY)')\n")
        self.assertEqual(migrations.upgrade(self.db), ["0001_tickets"])
        self.assertEqual(migrations.upgrade(other), ["0001_events"])
        self.assertEqual(migrations.table_columns(other, "tickets"), [])
        self.assertEqual(migrations.table_columns(self.db, "events"), [])

    def test_does_not_load_the_orm(self):
        code = ("import sys, tempfile, os\nfrom hayabusa import migrations\nfrom hayabusa.db import Database\n"
                "d = tempfile.mkdtemp()\ndb = Database('sqlite:///' + os.path.join(d, 'a.db'))\n"
                "migrations.upgrade(db, [migrations.Migration('0001', lambda db: db.execute('CREATE TABLE t (x INT)'))])\n"
                "assert 'hayabusa.orm' not in sys.modules, 'orm loaded'\n")
        env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        subprocess.run([sys.executable, "-c", code], check=True, env=env)


class CommandLineTests(unittest.TestCase):
    """hayabusa migrate in a project with two databases and no models"""

    def test_two_databases(self):
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "database.py"), "w") as f:
            f.write("from hayabusa.db import Database\n"
                    "main = Database('sqlite:///main.db', migrations='migrations/main')\n"
                    "events = Database('sqlite:///events.db', migrations='migrations/events')\n")
        env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

        def run(*args, code=0):
            out = subprocess.run([sys.executable, "-m", "hayabusa", *args], cwd=root, env=env,
                                 capture_output=True, text=True)
            self.assertEqual(out.returncode, code, out.stdout + out.stderr)
            return out.stdout + out.stderr

        self.assertIn("needs --db", run("makemigrations", "--empty", "x", code=1))
        self.assertIn("no models", run("makemigrations", code=1))
        for db, table in (("main", "tickets"), ("events", "log")):
            path = run("makemigrations", "--empty", table, "--db", db).split()[1].rstrip(":")
            with open(os.path.join(root, path), "w") as f:
                f.write("def up(db):\n    db.execute('CREATE TABLE %s (id INT)')\n\n\n"
                        "def down(db):\n    db.execute('DROP TABLE %s')\n" % (table, table))
        self.assertIn("pending  0001_tickets", run("migrate", "status"))
        self.assertIn("not applied", run("migrate", "check", code=1))
        self.assertIn("would apply 0001_log (events)", run("migrate", "--dry-run"))
        out = run("migrate")
        self.assertIn("applied 0001_tickets (main)", out)
        self.assertIn("applied 0001_log (events)", out)
        self.assertIn("up to date", run("migrate", "check"))
        self.assertIn("needs --db", run("migrate", "down", code=1))
        os.rename(os.path.join(root, "migrations", "events", "0001_log.py"), os.path.join(root, "0001_log.py"))
        self.assertIn("unknown  0001_log", run("migrate", "status", "--db", "events"))
        self.assertIn("not in migrations/events/: 0001_log", run("migrate", "check", code=1))


if __name__ == "__main__":
    unittest.main()
