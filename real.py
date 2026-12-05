"""Shared 'realistic' handler logic: HMAC bearer auth, request validation, per-request logging."""
import atexit, hashlib, hmac, logging, os, time

SECRET = b"bench-secret"
LOG_PATH = os.environ.get("API_LOG", "/dev/null")  # output discarded by default; the format + write cost is real


class BufferedLog:
    """Same line format as logging's "%(asctime)s INFO %(message)s", written in batches.
    shortcut: up to 1s / 512 lines lost on a hard crash; use stdlib logging if every line must survive a kill -9"""

    def __init__(self, path):
        self.f = open(path, "ab")
        self.buf, self.ts, self.sec, self.flushed = [], b"", 0, time.monotonic()
        atexit.register(self.flush)

    def info(self, fmt, *args):
        now = time.time()
        if int(now) != self.sec:
            self.sec = int(now)
            self.ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)).encode()
        self.buf.append(b"%s,%03d INFO %s\n" % (self.ts, int(now * 1000) % 1000, (fmt % args).encode()))
        if len(self.buf) >= 512 or now - self.flushed > 1:
            self.flush()

    def flush(self):
        if self.buf:
            self.f.write(b"".join(self.buf))
            self.f.flush()
            self.buf.clear()
        self.flushed = time.time()


if os.environ.get("STDLOG") == "1":  # the original stdlib logging setup, for comparison
    log = logging.getLogger("api")
    log.propagate = False
    log.addHandler(logging.FileHandler(LOG_PATH))
    log.handlers[0].setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.setLevel(logging.INFO)
else:
    log = BufferedLog(LOG_PATH)

def make_token(uid="u42"):
    return uid + "." + hmac.new(SECRET, uid.encode(), hashlib.sha256).hexdigest()

def auth(header):
    """-> user id or None"""
    if not header or not header.startswith("Bearer "):
        return None
    uid, _, sig = header[7:].partition(".")
    good = hmac.new(SECRET, uid.encode(), hashlib.sha256).hexdigest()
    return uid if hmac.compare_digest(sig, good) else None

def validate(o):
    """-> (clean dict, None) or (None, error message)"""
    if type(o) is not dict:
        return None, "body must be an object"
    n, p = o.get("name"), o.get("price")
    if type(n) is not str or not 1 <= len(n) <= 50:
        return None, "name must be 1-50 chars"
    if type(p) is not int or not 0 <= p <= 10000:
        return None, "price must be int 0-10000"
    return {"name": n, "price": p}, None
