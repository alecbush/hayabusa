"""Django ORM on psycopg 3, persistent connections (one per server thread)."""
from random import randint

import django
from django.conf import settings

from common import N_ITEMS

settings.configure(DEBUG=False, SECRET_KEY="bench", ROOT_URLCONF=__name__, ALLOWED_HOSTS=["*"], MIDDLEWARE=[],
                   LOGGING_CONFIG=None, DATABASES={"default": {
                       "ENGINE": "django.db.backends.postgresql", "NAME": "postgres", "USER": "postgres",
                       "HOST": "127.0.0.1", "PORT": 5433, "CONN_MAX_AGE": None, "OPTIONS": {"sslmode": "disable"}}})
django.setup()

from django.core.wsgi import get_wsgi_application  # noqa: E402
from django.db import models  # noqa: E402
from django.http import JsonResponse  # noqa: E402
from django.urls import path  # noqa: E402


class Item(models.Model):
    name = models.TextField()
    price = models.IntegerField()

    class Meta:
        app_label = "bench"
        db_table = "bench_items"
        managed = False


def as_dict(o):
    return {"id": o.id, "name": o.name, "price": o.price}


urlpatterns = [
    path("db/one", lambda r: JsonResponse(as_dict(Item.objects.get(id=randint(1, N_ITEMS))))),
    path("db/many", lambda r: JsonResponse(
        [as_dict(o) for o in Item.objects.filter(id__gte=randint(1, N_ITEMS - 20)).order_by("id")[:20]], safe=False)),
    path("db/update", lambda r: JsonResponse(
        {"updated": Item.objects.filter(id=randint(1, N_ITEMS)).update(price=randint(1, 1000))})),
]
app = get_wsgi_application()
