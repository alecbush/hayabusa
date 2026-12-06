"""The three benchmark responses every app serves:
/text -> "Hello, World!"    /json -> {"message": "Hello, World!"}    /html -> a 20-row table from a template."""
TEMPLATE = ("<!doctype html><html><head><title>{{ title }}</title></head><body><h1>{{ title }}</h1><table>"
            "{% for r in rows %}<tr><td>{{ r['id'] }}</td><td>{{ r['name'] }}</td><td>{{ r['price'] }}</td></tr>{% endfor %}"
            "</table></body></html>")
DJANGO_TEMPLATE = TEMPLATE.replace("r['id']", "r.id").replace("r['name']", "r.name").replace("r['price']", "r.price")
ROWS = [{"id": i, "name": "item%d" % i, "price": i} for i in range(1, 21)]
MESSAGE = {"message": "Hello, World!"}
import os

HOST, PORT, WORKERS = "127.0.0.1", 8000, int(os.environ.get("WORKERS", 2))


def jinja_page():
    import jinja2
    return jinja2.Environment(autoescape=True).from_string(TEMPLATE)


# ---- Postgres benchmark (run_db.py): every stack gets POOL database connections per worker process ----
PG_URL = "postgresql://postgres@127.0.0.1:5433/postgres"
N_ITEMS, POOL = 10000, int(os.environ.get("POOL", 32))
_pool = _lock = None


async def pool():
    """the asyncpg pool of this worker process, opened on first use"""
    global _pool, _lock
    if _pool is None:
        import asyncio

        import asyncpg
        _lock = _lock or asyncio.Lock()
        async with _lock:  # the first requests arrive together: open one pool, not one each
            if _pool is None:
                _pool = await asyncpg.create_pool(PG_URL, min_size=POOL, max_size=POOL, ssl=False)
    return _pool


async def db_one():
    from random import randint
    return dict(await (await pool()).fetchrow("SELECT id, name, price FROM bench_items WHERE id = $1", randint(1, N_ITEMS)))


async def db_many():
    from random import randint
    rows = await (await pool()).fetch("SELECT id, name, price FROM bench_items WHERE id >= $1 ORDER BY id LIMIT 20",
                                      randint(1, N_ITEMS - 20))
    return [dict(r) for r in rows]


async def db_update():
    from random import randint
    await (await pool()).execute("UPDATE bench_items SET price = $1 WHERE id = $2", randint(1, 1000), randint(1, N_ITEMS))
    return {"updated": 1}
