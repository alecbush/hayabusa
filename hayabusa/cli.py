"""hayabusa command line.

    hayabusa new mysite        create a project folder (app.py, models.py, templates/, static/, Dockerfile)
    hayabusa dev [app.py]      debug on 127.0.0.1 by default, restart when a .py file changes
    hayabusa skill [folder]    install the AI agent skill and API reference in folder/.claude/skills/hayabusa

Migration files (in the project folder: models.py with `db = Database(url)` and `db.bind(...)`):

    hayabusa makemigrations [name]        write the next file in migrations/ from what changed in models.py
    hayabusa makemigrations --empty name  write an empty one, for changes to data you write yourself
    hayabusa migrate [up [rev]] [--sql]   apply the files not yet applied, up to rev if given
    hayabusa migrate down [rev] [--sql]   revert the last one, or back to rev (rev stays; "base" reverts all)
    hayabusa migrate check                exit 1 if models.py, migrations/ and the database disagree

--sql prints the statements and runs nothing. Production needs no command: `python app.py` is the server.
"""
import os
import re
import signal
import subprocess
import sys
import time

from . import __version__

FILES = {
    "app.py": '''"""{name}.   Develop:  hayabusa dev      Run:  python app.py"""
import os

from hayabusa import Hayabusa, HTTPException, threaded
from hayabusa import middleware as mw
from hayabusa.db import migrate

from models import Note, db

app = Hayabusa()
app.use(mw.secure_headers(hsts=False))   # set hsts=True once the site is HTTPS-only
app.use(mw.csrf())
app.static("/static", "static")


@app.get("/")
@threaded                                # talks to the database, so it runs on the thread pool
def index(c):
    return c.render("index.html", notes=Note.where().order(-Note.id).limit(50).all())


@app.post("/notes")
@threaded
def add_note(c):
    text = (c.req.parseBody().get("text") or "").strip()
    if not 1 <= len(text) <= 500:
        raise HTTPException(422, "text must be 1-500 characters")
    Note.create(text=text)
    return c.redirect("/", 303)


app.get("/healthz", lambda c: c.text("ok"))   # for load balancers and container health checks


if __name__ == "__main__":
    migrate(db.models)                   # creates tables and adds new columns; never drops anything
    app.listen()                         # PORT, HOST and WEB_CONCURRENCY environment variables apply
''',
    "models.py": '''import os

from datetime import datetime

from hayabusa.db import Database, Model, col

db = Database(os.environ.get("DATABASE_URL", "sqlite:///app.db"))


class Note(Model):
    text: str = col(max_length=500)
    created: datetime = col(auto_now_add=True)


db.bind(Note)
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
ENV DATABASE_URL=sqlite:////var/lib/hayabusa/app.db
WORKDIR /app
RUN useradd --system --uid 10001 app && install -d -o app -m 0700 /var/lib/hayabusa
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# .dockerignore selects the application files.
COPY . .
RUN chmod -R u=rwX,go=rX /app
USER app
EXPOSE 3000
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=10s --timeout=2s CMD python -c "import os, urllib.request as u; u.urlopen('http://127.0.0.1:%s/healthz' % os.getenv('PORT', '3000'), timeout=2).close()"
# exec form: python is PID 1 and gets SIGTERM itself, so in-flight requests drain on `docker stop`
CMD ["python", "app.py"]
''',
    "requirements.txt": f"hayabusa=={__version__}\n",
    ".gitignore": "__pycache__/\n*.pyc\n.env\napp.db*\n",
    ".dockerignore": """# Add any extra application packages here.
**
!requirements.txt
!app.py
!models.py
!migrations/*.py
!templates/**
!static/**

# Keep local files out of included directories too.
**/.*
**/__pycache__
**/*.pyc
**/*.db*
**/*.sqlite*
**/*.key
**/*.pem
**/*.p12
**/*.pfx
""",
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
    print("created %s/\n\n  cd %s\n  hayabusa dev        # default: http://127.0.0.1:3000" % (name, name))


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
    env["HOST"] = env.get("HOST") or "127.0.0.1"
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


def _project():
    """the project as `hayabusa new` lays it out -> (hayabusa.db, models.db): the database and the models bound to it"""
    from hayabusa import db as hdb
    sys.path.insert(0, os.getcwd())
    try:
        db = __import__("models").db
    except (ImportError, AttributeError) as e:
        sys.exit("hayabusa: this needs models.py with db = Database(url) in the current folder (%s)" % e)
    if not isinstance(db, hdb.Database) or not db.models:
        sys.exit("hayabusa: models.db must be a hayabusa.db.Database with models bound to it: db.bind(...)")
    return hdb, db


def makemigrations(args):
    hdb, db = _project()
    path = hdb.make_migration(db.models, ([a for a in args if a != "--empty"] or [None])[0], empty="--empty" in args)
    print("wrote %s: read it, then run `hayabusa migrate`" % path if path else "no changes: models.py matches migrations/")
    if path:
        with open(path, encoding="utf-8") as f:
            up = f.read().partition("\ndown")[0]
        drops = sorted(set(re.findall(r"Drop(?:Table|Column)\([^)]*\)", up)))
        if drops:  # a model left out of db.bind() by mistake reads as "drop its table"
            print("WARNING: this migration DESTROYS DATA: %s" % ", ".join(drops), file=sys.stderr)


def migrate(args):
    hdb, db = _project()
    sql = "--sql" in args
    args = [a for a in args if a != "--sql"] or ["up"]
    if args == ["check"]:
        text = hdb.make_migration(db.models, dry_run=True)
        pending = list(hdb.upgrade("migrations", db, dry_run=True))
        drift = not text and not pending and {k: v for k, v in hdb.diff(db.models, db).items() if v}
        if text:
            print("models.py has changes that no migration file holds (run `hayabusa makemigrations`):\n\n" + text)
        if pending:
            print("not applied to the database (run `hayabusa migrate`): " + ", ".join(pending))
        if drift:
            print("the database differs from the models although every migration is applied: %r" % drift)
        if text or pending or drift:
            sys.exit(1)
        print("up to date")
    elif args[0] in ("up", "down") and len(args) <= 2:
        run = hdb.upgrade if args[0] == "up" else hdb.downgrade
        done = run("migrations", db, dry_run=sql, to=args[1] if len(args) == 2 else None)
        for name in done:
            print("-- %s\n%s" % (name, "\n".join(done[name])) if sql else
                  ("applied " if args[0] == "up" else "reverted ") + name)
        if not done:
            print("nothing to do")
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
        from hayabusa import db as hdb
        try:
            if args[0] == "migrate":
                migrate(args[1:])
            elif args[0] == "makemigrations" and len([a for a in args[1:] if a != "--empty"]) <= 1:
                makemigrations(args[1:])
            else:
                sys.exit(__doc__.strip())
        except (ValueError, hdb.DbError, hdb.PreconditionFailed) as e:  # a clear refusal, not a traceback
            sys.exit("hayabusa %s: %s" % (args[0], e))
    else:
        sys.exit(__doc__.strip())


if __name__ == "__main__":
    main()
