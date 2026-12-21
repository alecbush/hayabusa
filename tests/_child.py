"""Keep forked children out of the parent unittest runner."""
import os
import traceback
from contextlib import contextmanager


@contextmanager
def child_process():
    status = 1
    try:
        yield
        status = 0
    except BaseException:
        traceback.print_exc()
    finally:
        os._exit(status)
