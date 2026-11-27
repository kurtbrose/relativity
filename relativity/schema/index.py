from __future__ import annotations

from dataclasses import dataclass, field

from .expr import Expr


@dataclass
class Index:
    expr: Expr
    table: type["Table"]
    data: dict[object, dict[Table, None]]
    unique: bool = False
    where: Expr | None = None


@dataclass
class OrderedIndex(Index):
    data: dict[object, dict[Table, None]] = field(init=False, default_factory=dict)
    keys: list[tuple[object, Table]] = field(default_factory=list)


def index_key(entry: tuple[object, Table]) -> object:
    return entry[0]


__all__ = ["Index", "OrderedIndex"]
