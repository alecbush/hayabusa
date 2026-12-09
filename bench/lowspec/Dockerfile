# Hayabusa (with the Rust core) and Flask + gunicorn in one image, for bench/lowspec/run.sh.
# The wheels are built on the host (run.sh does it), so the build needs no network.
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=wheels / /wheels
RUN pip install --no-cache-dir --no-index --find-links /wheels hayabusa hayabusa-core "psycopg[binary]" flask sqlalchemy gunicorn
COPY bench/python/common.py bench/python/db_hayabusa.py bench/python/db_flask.py /app/
WORKDIR /app
