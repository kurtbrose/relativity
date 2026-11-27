"""Experimental bindings for scalar fields on existing SQLAlchemy models."""

from dataclasses import dataclass, fields as record_fields, is_dataclass
from typing import Generic, Iterable, TypeVar, cast

from sqlalchemy import and_, inspect, not_, or_
from sqlalchemy.orm import InstrumentedAttribute

from .evaluator import Evaluator
from .expr import And, Column, Eq, Expr, InRange, Not, Or
from .query import RowSource
from .schema import Model, Table


T = TypeVar("T")
Value = TypeVar("Value")


@dataclass(frozen=True)
class Mirror(Generic[T]):
    mapped: type[T]
    fields: type[Model] | type[Table]

    def column(self, attribute: InstrumentedAttribute[Value]) -> Column[Value]:
        """Resolve a scalar SQLAlchemy attribute while keeping its value type."""
        if getattr(self.mapped, attribute.key, None) is not attribute:
            raise ValueError("attribute is outside this mirror")
        column = getattr(self.fields, attribute.key, None)
        if not isinstance(column, Column):
            raise ValueError("attribute is not a mirrored scalar column")
        return cast(Column[Value], column)

    def source(self, rows: Iterable[T]) -> RowSource[T]:
        """Bind existing ORM objects for a local Relativity query."""
        records = tuple(rows)
        if any(not isinstance(record, self.mapped) for record in records):
            raise TypeError(f"expected instances of {self.mapped.__name__}")
        return RowSource(self.fields, records)

    def predicate(self, expr: Expr):
        """Translate a predicate for use in a SQLAlchemy WHERE clause."""
        return _sql.evaluate(expr, self)


def mirror(mapped: type[T], *, fields: type[Model] | type[Table] | None = None) -> Mirror[T]:
    """Reflect scalar attributes or bind an existing Relativity model by name."""
    mapped_fields = inspect(mapped).column_attrs
    if fields is not None:
        if not is_dataclass(fields):
            raise TypeError("mirror fields must be a declared Relativity model or table")
        missing = {item.name for item in record_fields(fields)} - set(mapped_fields.keys())
        if missing:
            raise ValueError(f"unmapped fields: {', '.join(sorted(missing))}")
        return Mirror(mapped, fields)

    annotations = {}
    for prop in mapped_fields:
        column = prop.columns[0]
        try:
            native_type = column.type.python_type
        except NotImplementedError:
            native_type = object
        annotations[prop.key] = native_type | None if getattr(column, "nullable", False) else native_type
    fields = type(mapped.__name__, (Model,), {"__annotations__": annotations})
    return Mirror(mapped, fields)


_sql = Evaluator[Mirror]()


@_sql.handles(Column)
def _column(node: Column, binding: Mirror):
    if node.table is not binding.fields:
        raise ValueError("column is outside this mirror")
    return getattr(binding.mapped, node.name)


@_sql.handles(Eq)
def _equal(node: Eq, binding: Mirror):
    return _sql.evaluate(node.left, binding) == _sql.evaluate(node.right, binding)


@_sql.handles(InRange)
def _range(node: InRange, binding: Mirror):
    column = _sql.evaluate(node.col, binding)
    conditions = []
    if node.lo is not None:
        lo = _sql.evaluate(node.lo, binding)
        conditions.append(column >= lo if node.lo_inc else column > lo)
    if node.hi is not None:
        hi = _sql.evaluate(node.hi, binding)
        conditions.append(column <= hi if node.hi_inc else column < hi)
    if not conditions:
        raise ValueError("SQL range needs at least one bound")
    return and_(*conditions)


def _combine(node: And | Or, binding: Mirror):
    combine = and_ if isinstance(node, And) else or_
    return combine(_sql.evaluate(node.left, binding), _sql.evaluate(node.right, binding))


_sql.handles(And)(_combine)
_sql.handles(Or)(_combine)


@_sql.handles(Not)
def _negate(node: Not, binding: Mirror):
    return not_(_sql.evaluate(node.expr, binding))
