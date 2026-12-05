import django
from django.conf import settings

from common import DJANGO_TEMPLATE, MESSAGE, ROWS

# no middleware at all: the leanest Django can be (a default project runs seven)
settings.configure(DEBUG=False, SECRET_KEY="bench", ROOT_URLCONF=__name__, ALLOWED_HOSTS=["*"], MIDDLEWARE=[],
                   TEMPLATES=[{"BACKEND": "django.template.backends.django.DjangoTemplates"}], LOGGING_CONFIG=None)
django.setup()

from django.core.wsgi import get_wsgi_application  # noqa: E402
from django.http import HttpResponse, JsonResponse  # noqa: E402
from django.template import engines  # noqa: E402
from django.urls import path  # noqa: E402

page = engines["django"].from_string(DJANGO_TEMPLATE)
urlpatterns = [
    path("text", lambda r: HttpResponse("Hello, World!", content_type="text/plain")),
    path("json", lambda r: JsonResponse(MESSAGE)),
    path("html", lambda r: HttpResponse(page.render({"title": "Items", "rows": ROWS}))),
]
app = get_wsgi_application()
