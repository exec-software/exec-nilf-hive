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

    __slots__ = ("_out", "_shape", "_cursor", "_short_circuit")

    def __init__(self, out, shape, *, start=0, short_circuit=False):
        if type(short_circuit) is not bool:
            raise TypeError("short_circuit must be a boolean")
        if not isinstance(shape, layout):
            raise TypeError("expected a writer layout")
        if not isinstance(out, Value):
            raise TypeError("expected a graph array")
        g = current()
        g._use(out)
        self._out, self._shape, self._short_circuit = out, shape, short_circuit
        if isinstance(start, Value):
            g._use(start)
            if short_circuit:
                self._cursor = g.cell(-1)
                self._guard_start(g, start)
                return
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
        self._cursor = g.cell(start)

    def _guard_start(self, g, start):
        width = self._shape.width

        def validate():
            if width & (width - 1) == 0:
                # An aligned, nonnegative i32 has no high or alignment bits.
                g.break_if(start != (start & (_MAX - (width - 1))))
            else:
                g.break_if(start < 0)
                g.break_if(start > _MAX)
                g.break_if(start % width != 0)
            g.break_if(start > self._out.method("len"))
            self._cursor.store(start.cast("i32"))
            g.break_if(True)

        g.loop(validate)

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

        def append():
            for i, value in enumerate(values):
                self._out[at + i if i else at] = value
            self._cursor.store(at + width)

        # Subtract from the limits. Computing at + width before the branch
        # could wrap a signed cursor. A previous failed write cannot recover.
        if self._short_circuit:
            # Give all guards one exit, independent of the number of fields.
            # Only a complete append can replace the failure sentinel.
            self._cursor.store(-1)

            def validate():
                g.break_if(at < 0)
                g.break_if(at > _MAX - width)
                g.break_if(at > self._out.method("len") - width)
                for kind, value in zip(self._shape.fields, values):
                    if isinstance(value, Value):
                        # Compare at the original width before storing. A
                        # truncated i64 or an out-of-range RGB must fail.
                        checked = value.cast("i32") if kind == "i32" else value & _LIMITS[kind][1]
                        g.break_if(value != checked)
                append()
                g.break_if(True)

            g.loop(validate)
            return

        fits = (at >= 0).select(at <= _MAX - width, False)
        fits = fits.select(at <= self._out.method("len") - width, False)
        for kind, value in zip(self._shape.fields, values):
            if isinstance(value, Value):
                lo, hi = _LIMITS[kind]
                fits = fits.select(value >= lo, False).select(value <= hi, False)

        g.branch(fits, append, lambda: self._cursor.store(-1))
