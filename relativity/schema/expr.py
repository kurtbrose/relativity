from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Mapping, Set, get_type_hints


class Expr:
    def __and__(self, other: "Expr") -> "Expr":
        return And(self, other)

    def __or__(self, other: "Expr") -> "Expr":
        return Or(self, other)

    def __invert__(self) -> "Expr":
        return Not(self)

    def eval(self, env: Dict[type[object], object]) -> Any:  # pragma: no cover - abstract
        raise NotImplementedError


@dataclass(frozen=True)
class Column(Expr):
    table: type
    name: str

    @property
    def value_type(self) -> object:
        owner = getattr(self.table, "__table__", self.table)
        return get_type_hints(owner)[self.name]

    def __get__(self, inst: object | None, owner: type) -> object:
        if inst is None:
            return self
        return inst.__dict__[self.name]

    def __eq__(self, other: object) -> "Eq":  # type: ignore[override]
        return Eq(self, other)

    def __lt__(self, other: object) -> "InRange":  # type: ignore[override]
        return InRange(self, None, False, other, False)

    def __le__(self, other: object) -> "InRange":  # type: ignore[override]
        return InRange(self, None, False, other, True)

    def __gt__(self, other: object) -> "InRange":  # type: ignore[override]
        return InRange(self, other, False, None, False)

    def __ge__(self, other: object) -> "InRange":  # type: ignore[override]
        return InRange(self, other, True, None, False)

    def follow(self, column: Column) -> Follow:
        """Read a field from the row referenced by this column."""
        return Follow(self, column)

    def eval(self, env: Dict[type[object], object]) -> Any:  # pragma: no cover - trivial
        return _read_field(env, env[self.table], self.name)


class _ProposedEnv(dict[type[object], object]):
    def __init__(self, proposed: Mapping[object, object]) -> None:
        super().__init__()
        self.proposed = proposed


def _read_field(env: Dict[type[object], object], row: object, name: str) -> Any:
    if isinstance(env, _ProposedEnv):
        row = env.proposed.get(row, row)
    return getattr(row, name)


@dataclass(frozen=True)
class Follow(Expr):
    reference: Column
    column: Column

    def __eq__(self, other: object) -> Eq:  # type: ignore[override]
        return Eq(self, other)

    def eval(self, env: Dict[type[object], object]) -> Any:
        row = self.reference.eval(env)
        if row is None:
            return None
        return _read_field(env, row, self.column.name)


@dataclass(frozen=True, init=False)
class Tuple(Expr):
    exprs: tuple[Expr, ...]

    def __init__(self, *exprs: Expr):
        object.__setattr__(self, "exprs", tuple(exprs))

    def __eq__(self, other: object) -> "Eq":  # type: ignore[override]
        return Eq(self, other)

    def __lt__(self, other: object) -> "InRange":  # type: ignore[override]
        return InRange(self, None, False, other, False)

    def __le__(self, other: object) -> "InRange":  # type: ignore[override]
        return InRange(self, None, False, other, True)

    def __gt__(self, other: object) -> "InRange":  # type: ignore[override]
        return InRange(self, other, False, None, False)

    def __ge__(self, other: object) -> "InRange":  # type: ignore[override]
        return InRange(self, other, True, None, False)

    def eval(self, env: Dict[type[object], object]) -> Any:  # pragma: no cover - trivial
        return tuple(expr.eval(env) for expr in self.exprs)


def _value(val: object, env: Dict[type[object], object]) -> object:
    if isinstance(val, Expr):
        return val.eval(env)
    if isinstance(val, type) and val in env:
        return env[val]
    return val


def _tables_in_expr(expr: object, *, allow_follow: bool = False) -> Set[type["Table"]]:
    if isinstance(expr, Column):
        return {expr.table}
    if isinstance(expr, Follow):
        if not allow_follow:
            raise ValueError("indexes cannot follow row references")
        return {expr.reference.table}
    if isinstance(expr, Tuple):
        tables: Set[type["Table"]] = set()
        for sub in expr.exprs:
            tables |= _tables_in_expr(sub, allow_follow=allow_follow)
        return tables
    if isinstance(expr, Eq):
        return _tables_in_expr(expr.left, allow_follow=allow_follow) | _tables_in_expr(
            expr.right, allow_follow=allow_follow
        )
    if isinstance(expr, InRange):
        tables = _tables_in_expr(expr.col, allow_follow=allow_follow)
        if isinstance(expr.lo, Expr):
            tables |= _tables_in_expr(expr.lo, allow_follow=allow_follow)
        if isinstance(expr.hi, Expr):
            tables |= _tables_in_expr(expr.hi, allow_follow=allow_follow)
        return tables
    if isinstance(expr, And) or isinstance(expr, Or):
        return _tables_in_expr(expr.left, allow_follow=allow_follow) | _tables_in_expr(
            expr.right, allow_follow=allow_follow
        )
    if isinstance(expr, Not):
        return _tables_in_expr(expr.expr, allow_follow=allow_follow)
    return set()


@dataclass(frozen=True)
class Eq(Expr):
    left: object
    right: object

    def eval(self, env: Dict[type[object], object]) -> bool:
        return _value(self.left, env) == _value(self.right, env)


@dataclass(frozen=True)
class InRange(Expr):
    col: Expr
    lo: object | None
    lo_inc: bool
    hi: object | None
    hi_inc: bool

    def __invert__(self) -> Expr:  # type: ignore[override]
        parts: list[Expr] = []
        if self.lo is not None:
            parts.append(InRange(self.col, None, False, self.lo, not self.lo_inc))
        if self.hi is not None:
            parts.append(InRange(self.col, self.hi, not self.hi_inc, None, False))
        if not parts:
            return Not(self)
        if len(parts) == 1:
            return parts[0]
        return Or(parts[0], parts[1])

    def eval(self, env: Dict[type[object], object]) -> bool:
        val = _value(self.col, env)
        if self.lo is not None:
            lo = _value(self.lo, env)
            if val < lo or (val == lo and not self.lo_inc):
                return False
        if self.hi is not None:
            hi = _value(self.hi, env)
            if val > hi or (val == hi and not self.hi_inc):
                return False
        return True


@dataclass(frozen=True)
class And(Expr):
    left: Expr
    right: Expr

    def eval(self, env: Dict[type[object], object]) -> bool:
        return self.left.eval(env) and self.right.eval(env)


@dataclass(frozen=True)
class Or(Expr):
    left: Expr
    right: Expr

    def eval(self, env: Dict[type[object], object]) -> bool:
        return self.left.eval(env) or self.right.eval(env)


@dataclass(frozen=True)
class Not(Expr):
    expr: Expr

    def eval(self, env: Dict[type[object], object]) -> bool:
        return not self.expr.eval(env)


__all__ = [
    "Expr",
    "Column",
    "Tuple",
    "_value",
    "_tables_in_expr",
    "Eq",
    "InRange",
    "And",
    "Or",
    "Not",
]
