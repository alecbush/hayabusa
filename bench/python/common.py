"""The three benchmark responses every app serves:
/text -> "Hello, World!"    /json -> {"message": "Hello, World!"}    /html -> a 20-row table from a template."""
TEMPLATE = ("<!doctype html><html><head><title>{{ title }}</title></head><body><h1>{{ title }}</h1><table>"
            "{% for r in rows %}<tr><td>{{ r['id'] }}</td><td>{{ r['name'] }}</td><td>{{ r['price'] }}</td></tr>{% endfor %}"
            "</table></body></html>")
DJANGO_TEMPLATE = TEMPLATE.replace("r['id']", "r.id").replace("r['name']", "r.name").replace("r['price']", "r.price")
ROWS = [{"id": i, "name": "item%d" % i, "price": i} for i in range(1, 21)]
MESSAGE = {"message": "Hello, World!"}
HOST, PORT, WORKERS = "127.0.0.1", 8000, 2


def jinja_page():
    import jinja2
    return jinja2.Environment(autoescape=True).from_string(TEMPLATE)
