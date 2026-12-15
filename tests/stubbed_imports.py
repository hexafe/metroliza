"""Fresh imports for behavior tests that temporarily replace dependencies."""

from contextlib import ExitStack, contextmanager
from importlib import import_module
import sys


@contextmanager
def fresh_module(module: str, *dependencies: str):
    """Restore both import caches, including missing or independently bound children."""
    with ExitStack() as restore:
        for name in (module, *dependencies):
            parent, _, child = name.rpartition(".")
            package = import_module(parent)
            # patch.dict(sys.modules, ...) alone leaves the stub on the package.
            for cache, key in ((sys.modules, name), (vars(package), child)):
                if key in cache:
                    restore.callback(cache.__setitem__, key, cache.pop(key))
                else:
                    restore.callback(cache.pop, key, None)
        yield import_module(module)
