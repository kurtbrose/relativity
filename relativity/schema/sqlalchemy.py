"""Experimental bindings for scalar fields on existing SQLAlchemy models."""

from dataclasses import dataclass, fields as record_fields

from sqlalchemy import and_, inspect, not_, or_

from .evaluator import Evaluator
from .expr import And, Column, Eq, Expr, InRange, Not, Or
from .schema import Model, Table


@dataclass(frozen=True)
class Mirror:
    mapped: type
    fields: type[Model] | type[Table]

    def predicate(self, expr: Expr):
        """Translate a predicate for use in a SQLAlchemy WHERE clause."""
        return _sql.evaluate(expr, self)


def mirror(mapped: type, *, fields: type[Model] | type[Table] | None = None) -> Mirror:
    """Reflect scalar attributes or bind an existing Relativity model by name."""
    mapped_fields = inspect(mapped).column_attrs
    if fields is not None:
        missing = {item.name for item in record_fields(fields)} - set(mapped_fields.keys())
        if missing:
            raise ValueError(f"unmapped fields: {', '.join(sorted(missing))}")
        return Mirror(mapped, fields)

    annotations = {}
    for prop in mapped_fields:
        try:
            annotations[prop.key] = prop.columns[0].type.python_type
        except NotImplementedError:
            annotations[prop.key] = object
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


@_sql.handles(And)
@_sql.handles(Or)
def _combine(node: And | Or, binding: Mirror):
    combine = and_ if isinstance(node, And) else or_
    return combine(_sql.evaluate(node.left, binding), _sql.evaluate(node.right, binding))


@_sql.handles(Not)
def _negate(node: Not, binding: Mirror):
    return not_(_sql.evaluate(node.expr, binding))
