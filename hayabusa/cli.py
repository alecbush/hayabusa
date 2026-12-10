"""hayabusa command line.

    hayabusa new mysite        create a project folder (app.py, database.py, models.py, templates/, static/, ...)
    hayabusa dev [app.py]      run it for development: one worker, debug on, restart when a .py file changes
    hayabusa skill [folder]    install the AI agent skill and API reference in folder/.claude/skills/hayabusa

Migrations, run in the project folder. Each Database in database.py has its own folder of migration files,
Database(url, migrations="migrations"); models.py, when there is one, binds models to them.

    hayabusa makemigrations [name]        write the next file: the SQL that brings the database up to the models
    hayabusa makemigrations --empty name  write an empty one, for changes you write yourself
    hayabusa migrate [up [rev]] [--dry-run]   apply the files not yet applied, up to rev if given
    hayabusa migrate down [rev] [--dry-run]   revert the last one, or back to rev (rev stays; "base" reverts all)
    hayabusa migrate status               list applied, pending, and unknown (applied, but not in the folder)
    hayabusa migrate check                exit 1 if anything is pending or unknown, or models and database disagree

A migration file is two functions, up(db) and down(db). makemigrations compares the models with the database,
which must have every file applied, and writes SQL for that database's engine.
--db name picks one database of database.py (needed with several for down, a rev, and --empty).
--module mod reads the databases from mod.py instead. --dry-run lists the migrations and runs nothing.
Production needs no command: `python app.py` is the server.
"""
import os
import signal
import subprocess
import sys
import time

FILES = {
    "app.py": '''"""{name}.   Develop:  hayabusa dev      Run:  python app.py"""
import os

from hayabusa import Hayabusa, HTTPException, migrations, threaded
from hayabusa import middleware as mw

from database import db
from models import Note

app = Hayabusa()
app.use(mw.secure_headers(hsts=False))   # set hsts=True once the site is HTTPS-only
app.use(mw.csrf())
app.static("/static", "static")


@app.get("/")
@threaded                                # talks to the database, so it runs on the thread pool
def index(c):
    return c.render("index.html", notes=Note.objects.order_by("-id")[:50])


@app.post("/notes")
@threaded
def add_note(c):
    text = (c.req.parseBody().get("text") or "").strip()
    if not 1 <= len(text) <= 500:
        raise HTTPException(422, "text must be 1-500 characters")
    Note.objects.create(text=text)
    return c.redirect("/", 303)


app.get("/healthz", lambda c: c.text("ok"))   # for load balancers and container health checks


if __name__ == "__main__":
    migrations.upgrade(db)               # applies the migrations/ files not yet applied
    app.listen()                         # PORT, HOST and WEB_CONCURRENCY environment variables apply
''',
    "database.py": '''import os

from hayabusa.db import Database

db = Database(os.environ.get("DATABASE_URL", "sqlite:///app.db"),
              migrations=os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrations"))
''',
    "models.py": '''from hayabusa import orm

from database import db


class Note(orm.Model):
    text = orm.Text(max_length=500)
    created = orm.DateTime(auto_now_add=True)


db.bind([Note])
''',
    "migrations/0001_initial.py": '''"""initial (written for SQLite: for another database, delete this file and run
`hayabusa makemigrations`)"""


def up(db):
    db.execute('CREATE TABLE "notes" ("id" INTEGER PRIMARY KEY AUTOINCREMENT, "text" VARCHAR(500) NOT NULL, '
               '"created" TEXT NOT NULL)')


def down(db):
    db.execute('DROP TABLE "notes"')
''',
    "templates/base.html": '''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{% block title %}{name}{% endblock %}</title>
  <link rel="stylesheet" href="/static/style.css">
</head>
<body>
  <main>
{% block content %}{% endblock %}
  </main>
</body>
</html>
''',
    "templates/index.html": '''{% extends "base.html" %}
{% block content %}
    <h1>{name}</h1>
    <form method="post" action="/notes">
      <label for="text">New note</label>
      <input id="text" name="text" maxlength="500" required autofocus>
      <button>Add</button>
    </form>
    <ul>
      {% for n in notes %}<li>{{ n.text }}</li>
      {% end %}
    </ul>
{% endblock %}
''',
    "static/style.css": '''body { font: 16px/1.5 system-ui, sans-serif; margin: 0; }
main { max-width: 40rem; margin: 2rem auto; padding: 0 1rem; }
input { font: inherit; padding: .4rem; width: 60%; }
button { font: inherit; padding: .4rem 1rem; }
''',
    "Dockerfile": '''FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=3000
WORKDIR /app
RUN useradd --system --uid 10001 app && chown app /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=app . .
USER app
EXPOSE 3000
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=10s --timeout=2s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:3000/healthz', timeout=2)"
# exec form: python is PID 1 and gets SIGTERM itself, so in-flight requests drain on `docker stop`
CMD ["python", "app.py"]
''',
    "requirements.txt": "hayabusa\n",
    ".gitignore": "__pycache__/\n*.pyc\n.env\napp.db*\n",
}


def new(name):
    if os.path.exists(name):
        sys.exit("hayabusa new: %r already exists" % name)
    title = os.path.basename(os.path.normpath(name))
    for rel, text in FILES.items():
        path = os.path.join(name, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text.replace("{name}", title))
    skill(name, quiet=True)
    print("created %s/\n\n  cd %s\n  hayabusa dev        # http://localhost:3000" % (name, name))


def skill(folder=".", quiet=False):
    """copy the skill shipped in the package (SKILL.md + reference.md) where coding agents look for it"""
    import shutil
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skill")
    dest = os.path.join(folder, ".claude", "skills", "hayabusa")
    os.makedirs(dest, exist_ok=True)
    for f in sorted(os.listdir(src)):
        if f.endswith(".md"):
            shutil.copyfile(os.path.join(src, f), os.path.join(dest, f))  # overwrite: the copy follows the installed version
    if not quiet:
        print("installed the hayabusa skill in %s" % dest)


def _stamp(root):
    """newest modification time of the project's .py files"""
    newest = 0.0
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith(".") and x not in ("__pycache__", "node_modules", "venv")]
        for f in files:
            if f.endswith(".py"):
                try:
                    newest = max(newest, os.stat(os.path.join(d, f)).st_mtime)
                except OSError:
                    pass
    return newest


def dev(script):
    if not os.path.exists(script):
        sys.exit("hayabusa dev: %s not found (run it in the project folder, or pass the file)" % script)
    env = dict(os.environ, HAYABUSA_DEBUG="1")
    env.setdefault("WEB_CONCURRENCY", "1")
    win = os.name == "nt"
    root = os.path.dirname(os.path.abspath(script))

    def start():  # Windows: own process group, so the stop signal reaches the server and not this watcher
        return subprocess.Popen([sys.executable, script], env=env,
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if win else 0)

    def stop(p):
        if p.poll() is None:
            p.send_signal(signal.CTRL_BREAK_EVENT if win else signal.SIGTERM)
            try:
                p.wait(15)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

    signal.signal(signal.SIGTERM, signal.default_int_handler)  # a killed watcher still stops its server
    proc, seen = start(), _stamp(root)
    try:
        while True:
            time.sleep(0.5)
            now = _stamp(root)
            if now != seen:  # also restarts a server that exited on a syntax error, once the file is fixed
                seen = now
                print("hayabusa dev: change detected, restarting", flush=True)
                stop(proc)
                proc = start()
    except KeyboardInterrupt:
        pass
    finally:
        stop(proc)


def _options(args):
    """pull --db name and --module mod out of args -> (args, db, module)"""
    out, opts = [], {"--db": None, "--module": "database"}
    it = iter(args)
    for a in it:
        if a in opts:
            opts[a] = next(it, None) or sys.exit("hayabusa: %s needs a value" % a)
        else:
            out.append(a)
    return out, opts["--db"], opts["--module"]


def _databases(module, only=None):
    """the Databases the project defines -> {name: db}; models.py, when there is one, is imported to bind models"""
    from hayabusa.db import Database
    sys.path.insert(0, os.getcwd())
    try:
        mod = __import__(module)
    except ImportError as e:
        sys.exit("hayabusa: this needs %s.py with db = Database(url) in the current folder (%s)" % (module, e))
    if os.path.exists("models.py") and module != "models":
        __import__("models")
    found = {}
    for name, v in vars(mod).items():
        if isinstance(v, Database) and all(v is not d for d in found.values()):
            found[name] = v
    if not found:
        sys.exit("hayabusa: %s.py defines no Database" % module)
    if only is not None:
        if only not in found:
            sys.exit("hayabusa: %s.py has no database %r (it has %s)" % (module, only, ", ".join(found)))
        return {only: found[only]}
    return found


def _one(dbs, what):
    if len(dbs) > 1:
        sys.exit("hayabusa: %s needs --db: there are several databases (%s)" % (what, ", ".join(dbs)))
    return dbs


def makemigrations(args, dbs):
    name = ([a for a in args if a != "--empty"] or [None])[0]
    if "--empty" in args:
        from hayabusa import migrations
        db = next(iter(_one(dbs, "makemigrations --empty").values()))
        print("wrote %s: fill it in, then run `hayabusa migrate`" % migrations.new(db.migrations, name or "data"))
        return
    bound = {n: db for n, db in dbs.items() if db.models}
    if not bound:
        sys.exit("hayabusa makemigrations: no models are bound to a database (write files with --empty name)")
    from hayabusa import orm
    for n, db in bound.items():
        try:
            path = orm.make_migration(db.models, name)
        except ValueError as e:
            sys.exit("hayabusa makemigrations: %s" % e)
        print("wrote %s: read it, then run `hayabusa migrate`" % path if path else
              "no changes: the models of %s match its database" % n)


def migrate(args, dbs):
    from hayabusa import migrations
    dry = "--dry-run" in args
    args = [a for a in args if a != "--dry-run"] or ["up"]
    several = len(dbs) > 1

    def where(n):
        return " (%s)" % n if several else ""

    if args == ["status"]:
        for n, db in dbs.items():
            s = migrations.status(db)
            print("%s%s" % (db.migrations, where(n)))
            for k in ("applied", "pending", "unknown"):
                print("  %-8s %s" % (k, ", ".join(s[k]) or "-"))
    elif args == ["check"]:
        bad = False
        for n, db in dbs.items():
            s = migrations.status(db)
            text = None
            if db.models and not s["pending"]:  # (with files pending the database is behind them anyway)
                from hayabusa import orm
                text = orm.make_migration(db.models, dry_run=True)
            if text:
                print("the models and the database differ%s (run `hayabusa makemigrations`):\n\n%s" % (where(n), text))
            if s["pending"]:
                print("not applied to the database%s (run `hayabusa migrate`): %s" % (where(n), ", ".join(s["pending"])))
            if s["unknown"]:
                print("applied to the database%s but not in %s/: %s" % (where(n), db.migrations, ", ".join(s["unknown"])))
            bad = bad or bool(text or s["pending"] or s["unknown"])
        if bad:
            sys.exit(1)
        print("up to date")
    elif args[0] in ("up", "down") and len(args) <= 2:
        rev = args[1] if len(args) == 2 else None
        if args[0] == "down" or rev is not None:  # a revision belongs to one database's folder
            dbs = _one(dbs, "migrate " + " ".join(args))
        run = migrations.upgrade if args[0] == "up" else migrations.downgrade
        for n, db in dbs.items():
            done = run(db, dry_run=dry, to=rev)
            for name in done:
                verb = ("would apply ", "applied ") if args[0] == "up" else ("would revert ", "reverted ")
                print(verb[not dry] + name + where(n))
            if not done:
                print("nothing to do" + where(n))
    else:
        sys.exit(__doc__.strip())


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) == 2 and args[0] == "new":
        new(args[1])
    elif args and args[0] == "skill" and len(args) <= 2:
        skill(args[1] if len(args) == 2 else ".")
    elif args and args[0] == "dev" and len(args) <= 2:
        dev(args[1] if len(args) == 2 else "app.py")
    elif args and args[0] in ("makemigrations", "migrate"):
        from hayabusa import db, migrations
        rest, only, module = _options(args[1:])
        try:
            if args[0] == "migrate":
                migrate(rest, _databases(module, only))
            elif args[0] == "makemigrations" and len([a for a in rest if a != "--empty"]) <= 1:
                makemigrations(rest, _databases(module, only))
            else:
                sys.exit(__doc__.strip())
        except (ValueError, db.DatabaseError, migrations.PreconditionFailed) as e:  # a clear refusal, not a traceback
            sys.exit("hayabusa %s: %s" % (args[0], e))
    else:
        sys.exit(__doc__.strip())


if __name__ == "__main__":
    main()
