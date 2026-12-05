# Build from the project root:  docker build -f deploy/Dockerfile -t fastframe .
#   docker run -p 3000:3000 --cpus 1 -m 256m fastframe            (fastview demo)
#   docker run -p 3000:3000 -e APP=chat.py fastframe               (any app file)
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOST=0.0.0.0 PORT=3000 APP=demo_server.py
WORKDIR /app
RUN useradd --system --uid 10001 app && chown app /app
COPY --chown=app fastframe2.py fastdb.py orm.py fastview.py tpl.py chat.py demo_ui.py demo_server.py example_orm.py example_db.py ./
USER app
EXPOSE 3000
STOPSIGNAL SIGTERM
# exec: python becomes PID 1 and gets docker's SIGTERM directly, so in-flight requests drain on `docker stop`
CMD ["sh", "-c", "exec python \"$APP\""]
