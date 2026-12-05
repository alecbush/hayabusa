TEMPLATE = ("<!doctype html><html><head><title>{{ title }}</title></head><body><h1>{{ title }}</h1><table>"
            "{% for r in rows %}<tr><td>{{ r['id'] }}</td><td>{{ r['name'] }}</td><td>{{ r['price'] }}</td></tr>{% endfor %}"
            "</table></body></html>")
ROWS = [{"id": i, "name": "item%d" % i, "price": i} for i in range(1, 21)]
