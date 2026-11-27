"""Render a small subset of Relativity predicates for Cloud Logging."""

from datetime import datetime, timezone
import json
import re
from typing import Mapping

from .expr import And, Column, Eq, Expr, InRange, Not, Or

_FIELD_PATH = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*")
_REGEX_ESCAPES = str.maketrans({char: "\\" + char for char in r"\.^$|?*+()[]{}"})


def render_filter(predicate: Expr, paths: Mapping[Column, str]) -> str:
    """Render predicates over present, scalar string and timestamp fields.

    Paths are supplied by the adapter caller. String equality uses an
    anchored, case-sensitive regex to preserve Python equality semantics.
    """
    def path_for(column: Column) -> str:
        path = paths[column]
        if not _FIELD_PATH.fullmatch(path):
            raise ValueError(f"unsupported Cloud Logging field path: {path!r}")
        return path

    def timestamp(column: Column, value: object) -> str:
        if column.value_type is not datetime or not isinstance(value, datetime):
            raise TypeError("Cloud Logging comparison requires a datetime field and literal")
        if value.utcoffset() is None:
            raise ValueError("Cloud Logging timestamps must include a timezone")
        utc = value.astimezone(timezone.utc).isoformat().removesuffix("+00:00")
        return json.dumps(utc + "Z")

    def render(node: Expr) -> str:
        if isinstance(node, Eq):
            column, value = node.left, node.right
            if isinstance(value, Column) and not isinstance(column, Column):
                column, value = value, column
            if isinstance(column, Column):
                path = path_for(column)
                if column.value_type is str and isinstance(value, str):
                    pattern = "^" + value.translate(_REGEX_ESCAPES) + "$"
                    return f"{path} =~ {json.dumps(pattern, ensure_ascii=False)}"
                return f"{path} = {timestamp(column, value)}"
        if isinstance(node, InRange) and isinstance(node.col, Column):
            path = path_for(node.col)
            bounds = []
            if node.lo is not None:
                op = ">=" if node.lo_inc else ">"
                bounds.append(f"{path} {op} {timestamp(node.col, node.lo)}")
            if node.hi is not None:
                op = "<=" if node.hi_inc else "<"
                bounds.append(f"{path} {op} {timestamp(node.col, node.hi)}")
            if bounds:
                return bounds[0] if len(bounds) == 1 else f"({' AND '.join(bounds)})"
        if isinstance(node, And):
            return f"({render(node.left)} AND {render(node.right)})"
        if isinstance(node, Or):
            return f"({render(node.left)} OR {render(node.right)})"
        if isinstance(node, Not):
            return f"NOT ({render(node.expr)})"
        raise TypeError(f"unsupported Cloud Logging expression: {type(node).__name__}")

    return render(predicate)
