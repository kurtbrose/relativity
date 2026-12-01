"""Render a small subset of Relativity predicates for Cloud Logging."""

from datetime import datetime, timezone
import json
import re
from typing import Mapping

from .evaluator import Evaluator
from .expr import And, Column, Eq, Expr, InRange, Not, Or

_FIELD_PATH = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*")
_REGEX_ESCAPES = str.maketrans({char: "\\" + char for char in r"\.^$|?*+()[]{}"})


_Paths = Mapping[Column, str]
_logging = Evaluator[_Paths]()


def render_filter(predicate: Expr, paths: _Paths) -> str:
    """Render predicates over present, scalar string and timestamp fields.

    Paths are supplied by the adapter caller. String equality uses an
    anchored, case-sensitive regex to preserve Python equality semantics.
    """
    return _logging.evaluate(predicate, paths)


def _path_for(column: Column, paths: _Paths) -> str:
    path = paths[column]
    if not _FIELD_PATH.fullmatch(path):
        raise ValueError(f"unsupported Cloud Logging field path: {path!r}")
    return path


def _timestamp(column: Column, value: object) -> str:
    if column.value_type is not datetime or not isinstance(value, datetime):
        raise TypeError("Cloud Logging comparison requires a datetime field and literal")
    if value.utcoffset() is None:
        raise ValueError("Cloud Logging timestamps must include a timezone")
    utc = value.astimezone(timezone.utc).isoformat().removesuffix("+00:00")
    return json.dumps(utc + "Z")


@_logging.handles(Eq)
def _equal(node: Eq, paths: _Paths) -> str:
    column, value = node.left, node.right
    if isinstance(value, Column) and not isinstance(column, Column):
        column, value = value, column
    if not isinstance(column, Column):
        raise TypeError("Cloud Logging equality requires a field")
    path = _path_for(column, paths)
    if column.value_type is str and isinstance(value, str):
        pattern = "^" + value.translate(_REGEX_ESCAPES) + "$"
        return f"{path} =~ {json.dumps(pattern, ensure_ascii=False)}"
    return f"{path} = {_timestamp(column, value)}"


@_logging.handles(InRange)
def _range(node: InRange, paths: _Paths) -> str:
    if not isinstance(node.col, Column):
        raise TypeError("Cloud Logging range requires a field")
    path = _path_for(node.col, paths)
    bounds = []
    if node.lo is not None:
        op = ">=" if node.lo_inc else ">"
        bounds.append(f"{path} {op} {_timestamp(node.col, node.lo)}")
    if node.hi is not None:
        op = "<=" if node.hi_inc else "<"
        bounds.append(f"{path} {op} {_timestamp(node.col, node.hi)}")
    if not bounds:
        raise ValueError("Cloud Logging range needs at least one bound")
    return bounds[0] if len(bounds) == 1 else f"({' AND '.join(bounds)})"


@_logging.handles(And)
@_logging.handles(Or)
def _combine(node: And | Or, paths: _Paths) -> str:
    op = "AND" if isinstance(node, And) else "OR"
    return f"({_logging.evaluate(node.left, paths)} {op} {_logging.evaluate(node.right, paths)})"


@_logging.handles(Not)
def _negate(node: Not, paths: _Paths) -> str:
    return f"NOT ({_logging.evaluate(node.expr, paths)})"
