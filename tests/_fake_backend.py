"""Test-only fake backend (Phase 5G.1). Never shipped.

A pure-Python implementation of the parts of omopbridge.backend.RBackend that the
conversion policy's constructor paths, plain() and Runtime.session() need. It proves those
paths work without rpy2 imported. It does not emulate R beyond that."""
import contextlib
import threading


class FakeHandle:
    __slots__ = ("kind", "data", "names")

    def __init__(self, kind, data, names=None):
        self.kind, self.data, self.names = kind, list(data), names

    def __repr__(self):
        return f"FakeHandle({self.kind}, {self.data!r})"


_NULL = FakeHandle("NULL", [])


class FakeBackend:
    name = "fake"

    def __init__(self):
        self.lock = threading.RLock()

    # lifecycle
    def already_started(self):
        return False

    def start(self, interactive=False):
        pass

    def info(self):
        return {"backend": self.name}

    def session(self):
        return contextlib.nullcontext()

    def disable_release_in_forked_child(self):
        return True

    def fork_guard_available(self):
        return True

    # evaluation (not needed by the constructor paths)
    def eval_source(self, code):
        raise NotImplementedError

    def member(self, env, name):
        raise NotImplementedError

    def call(self, fn, args, quote=True):
        raise NotImplementedError

    # construction
    def null(self):
        return _NULL

    def vector(self, kind, values, coerce=None, has_na=True, mask=None):
        if kind == "list":
            return FakeHandle(kind, values)
        f = coerce or (lambda v: v)
        if mask is not None:
            return FakeHandle(kind, [None if m else f(v) for v, m in zip(values, mask)])
        if not has_na:
            return FakeHandle(kind, [f(v) for v in values])
        return FakeHandle(kind, [None if v is None else f(v) for v in values])

    def vector_from_array(self, kind, array, na=None):
        vals = array.tolist()
        if kind == "logical":
            vals = [bool(v) for v in vals]
        if na is not None:
            vals = [None if m else v for v, m in zip(vals, na.tolist())]
        return FakeHandle(kind, vals)

    def double_from_bytes(self, buf):
        return FakeHandle("double", memoryview(bytes(buf)).cast("d").tolist())

    # introspection
    def is_handle(self, value):
        return isinstance(value, FakeHandle)

    def is_null(self, handle):
        return handle is _NULL or handle is None

    def typeof(self, handle):
        return handle.kind

    def names(self, handle):
        return handle.names

    def length(self, handle):
        return len(handle.data)

    def item(self, handle, index):
        return handle.data[index]

    def iter_values(self, handle):
        return iter(handle.data)

    def values(self, handle, coerce=None):
        return [None if v is None else (coerce(v) if coerce else v) for v in handle.data]

    def buffer(self, handle):
        raise NotImplementedError

    def set_console(self, out, err):
        pass

    def set_interrupt_pending(self, pending):
        return False

    def interrupt_pending(self):
        return False

    def native(self, handle):
        return handle
