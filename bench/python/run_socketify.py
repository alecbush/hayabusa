import os

from socketify import App

from common import MESSAGE, PORT, ROWS, WORKERS, jinja_page

page = jinja_page()


def html(res, req):
    res.write_header("Content-Type", "text/html; charset=utf-8")
    res.end(page.render(title="Items", rows=ROWS))


def run():
    app = App()
    app.get("/text", lambda res, req: res.end("Hello, World!"))
    app.get("/json", lambda res, req: res.end(MESSAGE))
    app.get("/html", html)
    app.listen(PORT, lambda config: None)
    app.run()


if __name__ == "__main__":
    for _ in range(WORKERS - 1):  # one process per worker on a shared port, as socketify's docs do it
        if os.fork() == 0:
            break
    run()
