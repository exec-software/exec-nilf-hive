"""Trace complete, fixed-width records into a caller-owned NIL array."""

from __future__ import annotations

from dataclasses import dataclass

from .author import current
from .graph import Value


_MAX = (1 << 31) - 1
_LIMITS = {"i32": (-1 << 31, _MAX), "rgb": (0, 0xFFFFFF)}


@dataclass(frozen=True, init=False)
class layout:
    """The ordered fields of one array<i32> record. RGB is packed 0xRRGGBB."""

    __slots__ = ("fields",)
    fields: tuple[str, ...]

    def __init__(self, *fields):
        if not fields:
            raise ValueError("a writer layout needs at least one field")
        for kind in fields:
            if type(kind) is not str or kind not in _LIMITS:
                raise ValueError("writer fields must be 'i32' or 'rgb'")
        object.__setattr__(self, "fields", fields)

    @property
    def width(self):
        return len(self.fields)


class writer:
    """A graph-local append cursor. Failure leaves the record untouched and used at -1."""

    __slots__ = ("_out", "_shape", "_cursor")

    def __init__(self, out, shape, *, start=0):
        if not isinstance(shape, layout):
            raise TypeError("expected a writer layout")
        if not isinstance(out, Value):
            raise TypeError("expected a graph array")
        g = current()
        g._use(out)
        if isinstance(start, Value):
            g._use(start)
            valid = (start >= 0).select(start <= _MAX, False)
            valid = valid.select(start % shape.width == 0, False)
            valid = valid.select(start <= out.method("len"), False)
            start = valid.select(start, -1).cast("i32")
        elif type(start) is not int:
            raise TypeError("writer start must be an integer or a graph value")
        elif not 0 <= start <= _MAX or start % shape.width:
            start = -1
        elif start:
            start = (out.method("len") >= start).select(start, -1)
        self._out, self._shape, self._cursor = out, shape, g.cell(start)

    @property
    def used(self):
        """Read the element count including the initial prefix, or -1 on failure."""
        return current().read(self._cursor)

    def emit(self, *values):
        """Preflight one record, then write its scalar fields in effect order."""
        width = self._shape.width
        if len(values) != width:
            raise TypeError(f"expected {width} writer fields, got {len(values)}")
        g = current()
        # Check the whole host call before adding any operations to this region.
        for i, (kind, value) in enumerate(zip(self._shape.fields, values)):
            lo, hi = _LIMITS[kind]
            if isinstance(value, Value):
                g._use(value)
            elif type(value) is not int:
                raise TypeError(f"writer field {i} requires an integer or a graph value")
            elif not lo <= value <= hi:
                raise ValueError(f"writer field {i} outside {kind}")

        at = self.used
        # Subtract from the limits. Computing at + width before the branch
        # could wrap a signed cursor. A previous failed write cannot recover.
        fits = (at >= 0).select(at <= _MAX - width, False)
        fits = fits.select(at <= self._out.method("len") - width, False)
        for kind, value in zip(self._shape.fields, values):
            if isinstance(value, Value):
                lo, hi = _LIMITS[kind]
                fits = fits.select(value >= lo, False).select(value <= hi, False)

        def append():
            for i, value in enumerate(values):
                self._out[at + i if i else at] = value
            self._cursor.store(at + width)

        g.branch(fits, append, lambda: self._cursor.store(-1))
