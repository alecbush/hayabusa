"""what hayabusa.db raises: one tree under DbError"""


class DbError(Exception):
    """every error this module raises is one of these: catch DbError for all of them"""


class NotFound(DbError):
    """get() or one() matched no row. Each model has its own: except Book.NotFound"""


class MultipleFound(DbError):
    """get() or one() matched more than one row"""


class Conflict(DbError):
    """the database refused a write: a unique, foreign key, not-null or check constraint"""


class Unavailable(DbError):
    """the database cannot be reached: the connect failed, the connection was lost, or every connection
    stayed in use for pool_timeout seconds"""


class NotLoaded(DbError):
    """book.author was read, and the query that gave the book did not load it: add include(Book.author)"""


class PreconditionFailed(DbError):
    """a migration's precondition is false and its on_fail is halt"""


class ValidationError(DbError, ValueError):
    """values a model refuses, before anything is sent: .errors maps each field to its message"""

    def __init__(self, errors):
        super().__init__("; ".join("%s: %s" % kv for kv in errors.items()))
        self.errors = errors
