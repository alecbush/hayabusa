# The examples in a container. Build from the project root:
#   docker build -f deploy/Dockerfile -t hayabusa .
# Keep these demos private. Chat uses demo accounts and the API has no authentication.
#   docker run -p 127.0.0.1:3000:3000 --cpus 1 -m 256m hayabusa
#   docker run -p 127.0.0.1:3000:3000 -e APP=examples/api/app.py hayabusa
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOST=0.0.0.0 PORT=3000 APP=examples/chat/app.py
ENV DATABASE_URL=sqlite:////var/lib/hayabusa/app.db
WORKDIR /app
RUN useradd --system --uid 10001 app && install -d -o app -m 0700 /var/lib/hayabusa
COPY pyproject.toml README.md LICENSE ./
COPY hayabusa hayabusa
RUN pip install --no-cache-dir ".[postgres]"
COPY examples/api/app.py examples/api/bootstrap.py examples/api/
COPY examples/chat/app.py examples/chat/
RUN chmod -R u=rwX,go=rX /app
USER app
EXPOSE 3000
STOPSIGNAL SIGTERM
# exec: python becomes PID 1 and gets docker's SIGTERM directly, so in-flight requests drain on `docker stop`
CMD ["sh", "-c", "exec python \"$APP\""]
