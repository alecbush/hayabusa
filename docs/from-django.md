# Coming from Django

Hayabusa covers the same ground as Django's core (routing, views, templates, ORM, migrations, sessions, CSRF, static files) with far less machinery, and adds things Django leaves to other packages (a production server, WebSockets). It is deliberately smaller: there is no admin, no forms library and no user system.

## How the pieces map

| Django | Hayabusa |
|---|---|
| `django-admin startproject` | `hayabusa new mysite` |
| `manage.py runserver` | `hayabusa dev` |
| gunicorn or uvicorn in front of `wsgi.py` / `asgi.py` | `python app.py` |
| `settings.py` | arguments and environment variables; no settings module |
| `urls.py` with `path("posts/<int:id>/", view)` | `@app.get("/posts/:id{[0-9]+}")` |
| `include("blog.urls")` | `app.route("/blog", blog_app)` |
| a view taking `request` | a handler taking `c`; the request is `c.req` |
| `request.GET["q"]`, `request.POST`, `request.body` | `c.req.query("q")`, `c.req.parseBody()`, `c.req.body` |
| `JsonResponse(data)` | `c.json(data)` |
| `render(request, "page.html", ctx)` | `c.render("page.html", **ctx)` |
| `redirect("/")` | `c.redirect("/")` |
| `raise Http404` | `raise HTTPException(404)` |
| `MIDDLEWARE = [...]` | `app.use(...)` |
| `SecurityMiddleware` | `mw.secure_headers()` |
| `CsrfViewMiddleware` and `{% csrf_token %}` | `mw.csrf()`; forms need no token |
| `SessionMiddleware`, `request.session` | `mw.session(secret)`, `c.get("session")` |
| `django-cors-headers` | `mw.cors()` |
| `{% static %}`, `collectstatic`, WhiteNoise | `app.static("/static", "static")` |
| `models.Model`, `objects.filter(...)` | `orm.Model`, `objects.filter(...)` |
| `makemigrations` + `migrate` | `orm.migrate(MODELS)` for additions; `orm.Migration(...)` for the rest |
| `transaction.atomic()` | `db.transaction()` |
| Django Channels + Redis | `upgradeWebSocket`, `app.publish()` |
| `django.test.Client` | `app.request()` |

## A view, side by side

Django:

```python
# urls.py
urlpatterns = [path("books/", views.book_list)]

# views.py
def book_list(request):
    books = Book.objects.filter(title__icontains=request.GET.get("q", "")).select_related("author")[:20]
    return render(request, "books.html", {"books": books})
```

Hayabusa:

```python
@app.get("/books")
@threaded
def book_list(c):
    books = Book.objects.filter(title__icontains=c.req.query("q") or "").select_related("author")[:20]
    return c.render("books.html", books=books)
```

## What is different

**Handlers are inline unless marked.** Django runs every view in a worker thread or process of the server you chose. In Hayabusa a handler runs on the event loop unless it is `@threaded`. Views that query the database must be `@threaded`. Starting with `Hayabusa(threaded=True)` gives you Django's behaviour everywhere. See [Concurrency](concurrency.md).

**Templates use Python expressions.** There are no filters or custom tags: `{{ name|upper }}` becomes `{{ name.upper() }}`, and `{% for %}...{% endfor %}` works as before. Output is escaped by default, as in Django; `{{ value|safe }}` becomes `{{! value }}`. See [Templates](templates.md).

**ORM field names are shorter.** `CharField` and `TextField` are `orm.Text`, `IntegerField` is `orm.Int`, `DecimalField` is `orm.Decimal`, `DateTimeField` is `orm.DateTime`, `JSONField` is `orm.JSON`. Lookups (`__gte`, `__icontains`, `__in`, relations with `__`), `Q`, `F`, `select_related`, `prefetch_related`, `aggregate` and `annotate` work the way you expect. Not available: `Subquery`, window functions, database functions, model inheritance, signals, `Meta` options, custom managers.

**Migrations are written by hand.** `orm.migrate()` adds new tables and columns automatically. Renames, drops and type changes are one line each (`orm.RenameColumn(Book, "name", "title")`), and there is no autodetector generating files. See [ORM](orm.md#migrations).

**Sessions live in the cookie.** There is no session table. The data is signed, not encrypted, and limited to about 4 KB. See [Middleware](middleware.md#sessions).

**No settings module, no apps registry.** An app is a Python object. Configuration is arguments and environment variables.

## What is not included

- An admin interface
- A forms and validation library (validate in the handler; the ORM validates fields on save)
- Users, password hashing, permissions and groups. For passwords use `hashlib.scrypt` from the standard library, or `argon2-cffi`.
- Internationalization and time-zone conversion in templates
- Email, caching and file-storage frameworks
- Management commands and signals
- The ecosystem of third-party Django packages

If a project depends on the admin or on Django packages, Django remains the better choice. Hayabusa suits services and sites where you want the speed, a single process to deploy, and code you can read end to end.
