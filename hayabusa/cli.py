"""hayabusa command line.

    hayabusa new mysite        create a project folder (app.py, models.py, templates/, static/, Dockerfile)
    hayabusa dev [app.py]      run it for development: one worker, debug on, restart when a .py file changes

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

from hayabusa import Hayabusa, HTTPException, orm, threaded
from hayabusa import middleware as mw

from models import MODELS, Note

orm.connect(os.environ.get("DATABASE_URL", "sqlite:///app.db"))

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
    orm.migrate(MODELS)                  # creates tables and adds new columns; never drops anything
    app.listen()                         # PORT, HOST and WEB_CONCURRENCY environment variables apply
''',
    "models.py": '''from hayabusa import orm


class Note(orm.Model):
    text = orm.Text(max_length=500)
    created = orm.DateTime(auto_now_add=True)


MODELS = [Note]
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
    print("created %s/\n\n  cd %s\n  hayabusa dev        # http://localhost:3000" % (name, name))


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


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) == 2 and args[0] == "new":
        new(args[1])
    elif args and args[0] == "dev" and len(args) <= 2:
        dev(args[1] if len(args) == 2 else "app.py")
    else:
        sys.exit(__doc__.strip())


if __name__ == "__main__":
    main()
