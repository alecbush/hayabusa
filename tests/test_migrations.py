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
        self.db = Database("sqlite:///" + os.path.join(self.dir, "app.db"))

    def fill(self, name, up, down):
        file = migrations.new(self.path, name)
        with open(file) as f:
            text = f.read()
        text = text.replace("up = [\n]", "up = [migrations.RunSQL(%r)]" % up)
        with open(file, "w") as f:
            f.write(text.replace("down = [\n]", "down = [migrations.RunSQL(%r)]" % down))
        return os.path.basename(file)[:-3]

    def test_files_upgrade_downgrade_status(self):
        a = self.fill("tickets", "CREATE TABLE tickets (id INTEGER PRIMARY KEY)", "DROP TABLE tickets")
        b = self.fill("status", "ALTER TABLE tickets ADD status TEXT", "ALTER TABLE tickets DROP COLUMN status")
        self.assertEqual((a, b), ("0001_tickets", "0002_status"))
        self.assertEqual(migrations.status(self.path, self.db), {"applied": [], "pending": [a, b], "unknown": []})
        self.assertEqual(migrations.upgrade(self.path, self.db), [a, b])
        self.assertEqual(migrations.table_columns(self.db, "tickets"), ["id", "status"])
        self.assertEqual(migrations.upgrade(self.path, self.db), [])
        self.assertEqual(migrations.downgrade(self.path, self.db), [b])
        self.assertEqual(migrations.table_columns(self.db, "tickets"), ["id"])
        self.assertEqual(migrations.upgrade(self.path, self.db), [b])

    def test_unknown_from_another_branch(self):
        a = self.fill("tickets", "CREATE TABLE tickets (id INTEGER PRIMARY KEY)", "DROP TABLE tickets")
        b = self.fill("status", "ALTER TABLE tickets ADD status TEXT", "ALTER TABLE tickets DROP COLUMN status")
        migrations.upgrade(self.path, self.db)
        os.remove(os.path.join(self.path, b + ".py"))       # checked out a branch without it
        c = self.fill("notes", "CREATE TABLE notes (id INTEGER PRIMARY KEY)", "DROP TABLE notes")
        self.assertEqual(c, "0002_notes")                     # numbered from this branch's files
        self.assertEqual(migrations.status(self.path, self.db), {"applied": [a], "pending": [c], "unknown": [b]})
        with self.assertLogs("hayabusa", "WARNING") as logs:
            self.assertEqual(migrations.upgrade(self.path, self.db), [c])   # applies, leaves b alone
        self.assertIn(b, logs.output[0])
        self.assertIn("status", migrations.table_columns(self.db, "tickets"))

    def test_does_not_load_the_orm(self):
        code = ("import sys, tempfile, os\nfrom hayabusa import migrations\nfrom hayabusa.db import Database\n"
                "d = tempfile.mkdtemp()\ndb = Database('sqlite:///' + os.path.join(d, 'a.db'))\n"
                "migrations.upgrade([migrations.Migration('0001', migrations.RunSQL('CREATE TABLE t (x INT)'))], db)\n"
                "assert 'hayabusa.orm' not in sys.modules, 'orm loaded'\n")
        env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        subprocess.run([sys.executable, "-c", code], check=True, env=env)


if __name__ == "__main__":
    unittest.main()
