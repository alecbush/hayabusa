import tornado.httpserver
import tornado.ioloop
import tornado.web

from common import HOST, MESSAGE, PORT, ROWS, WORKERS, jinja_page

page = jinja_page()


class Text(tornado.web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "text/plain")
        self.write("Hello, World!")


class Json(tornado.web.RequestHandler):
    def get(self):
        self.write(MESSAGE)


class Html(tornado.web.RequestHandler):
    def get(self):
        self.write(page.render(title="Items", rows=ROWS))


if __name__ == "__main__":
    server = tornado.httpserver.HTTPServer(tornado.web.Application([("/text", Text), ("/json", Json), ("/html", Html)]))
    server.bind(PORT, HOST)
    server.start(WORKERS)
    tornado.ioloop.IOLoop.current().start()
