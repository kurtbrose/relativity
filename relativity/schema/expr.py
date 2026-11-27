from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime, timedelta
from typing import (
    TYPE_CHECKING, Any, Dict, Generic, Iterator, Mapping, Protocol, Set, TypeVar, get_args,
    get_origin, get_type_hints, overload,
)

if TYPE_CHECKING:
    from .schema import Model, Table


T = TypeVar("T")
U = TypeVar("U")


class Mapped(Protocol[T]):
    """Type contract for a model attribute with class and instance access."""

    @overload
    def __get__(self, instance: None, owner: type) -> Column[T]: ...
    @overload
    def __get__(self, instance: Model | Table, owner: type) -> T: ...

    def __set__(self, instance: Model | Table, value: T) -> None: ...


def _native_type(annotation: object) -> object:
    return get_args(annotation)[0] if get_origin(annotation) is Mapped else annotation


class Expr(Generic[T]):
    def __and__(self: Expr[bool], other: Expr[bool]) -> And:
        return And(self, other)

    def __or__(self: Expr[bool], other: Expr[bool]) -> Or:
        return Or(self, other)

    def __invert__(self: Expr[bool]) -> Not:
        return Not(self)

    def asc(self) -> Order[T]:
        return Order(self)

    def desc(self) -> Order[T]:
        return Order(self, descending=True)

    def eval(self, env: Dict[type[object], object]) -> T:  # pragma: no cover - abstract
        raise NotImplementedError


@dataclass(frozen=True)
class Order(Generic[T]):
    expr: Expr[T]
    descending: bool = False


class _Scalar(Expr[T]):
    def __eq__(self, other: object) -> "Eq":  # type: ignore[override]
        return Eq(self, other)

    def __lt__(self, other: T | Expr[T]) -> InRange:
        return InRange(self, None, False, other, False)

    def __le__(self, other: T | Expr[T]) -> InRange:
        return InRange(self, None, False, other, True)

    def __gt__(self, other: T | Expr[T]) -> InRange:
        return InRange(self, other, False, None, False)

    def __ge__(self, other: T | Expr[T]) -> InRange:
        return InRange(self, other, True, None, False)

    @overload
    def __add__(self: _Scalar[datetime], other: timedelta | Expr[timedelta]) -> Add[datetime]: ...
    @overload
    def __add__(self: _Scalar[timedelta], other: datetime | Expr[datetime]) -> Add[datetime]: ...
    @overload
    def __add__(self: _Scalar[timedelta], other: timedelta | Expr[timedelta]) -> Add[timedelta]: ...

    def __add__(self, other: object) -> Add[Any]:
        return Add(self, other)

    @overload
    def __sub__(self: _Scalar[datetime], other: datetime | Expr[datetime]) -> Subtract[timedelta]: ...
    @overload
    def __sub__(self: _Scalar[datetime], other: timedelta | Expr[timedelta]) -> Subtract[datetime]: ...
    @overload
    def __sub__(self: _Scalar[timedelta], other: timedelta | Expr[timedelta]) -> Subtract[timedelta]: ...

    def __sub__(self, other: object) -> Subtract[Any]:
        return Subtract(self, other)


@dataclass(frozen=True)
class Column(_Scalar[T]):
    table: type
    name: str

    @property
    def value_type(self) -> object:
        owner = getattr(self.table, "__table__", self.table)
        localns = {**vars(owner), owner.__name__: owner}
        return _native_type(get_type_hints(owner, localns=localns)[self.name])

    @overload
    def __get__(self, inst: None, owner: type) -> Column[T]: ...
    @overload
    def __get__(self, inst: Model | Table, owner: type) -> T: ...

    def __get__(self, inst: object | None, owner: type) -> Column[T] | T:
        if inst is None:
            return self
        return inst.__dict__[self.name]

    def __eq__(self, other: object) -> Eq:  # type: ignore[override]
        return Eq(self, other)

    def follow(self, column: Column[U]) -> Follow[U]:
        """Read a field from the row referenced by this column."""
        return Follow(self, column)

    def eval(self, env: Dict[type[object], object]) -> T:  # pragma: no cover - trivial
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
class Follow(Expr[T | None]):
    reference: Column
    column: Column[T]

    def __eq__(self, other: object) -> Eq:  # type: ignore[override]
        return Eq(self, other)

    def eval(self, env: Dict[type[object], object]) -> T | None:
        row = self.reference.eval(env)
        if row is None:
            return None
        return _read_field(env, row, self.column.name)


@dataclass(frozen=True, init=False)
class Tuple(Expr[tuple[object, ...]]):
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


def _value(val: object, env: Dict[type[object], object]) -> Any:
    if isinstance(val, Expr):
        return val.eval(env)
    if isinstance(val, type) and val in env:
        return env[val]
    return val


def _columns_in(value: object) -> Iterator[Column[Any]]:
    if isinstance(value, Column):
        yield value
    elif isinstance(value, Expr):
        if not is_dataclass(value):
            raise TypeError(f"cannot inspect dependencies of {type(value).__name__}")
        for item in fields(value):
            yield from _columns_in(getattr(value, item.name))
    elif isinstance(value, tuple):
        for item in value:
            yield from _columns_in(item)


@dataclass(frozen=True, eq=False)
class _Arithmetic(_Scalar[T]):
    left: object
    right: object
    __hash__ = object.__hash__


class Add(_Arithmetic[T]):
    def eval(self, env: Dict[type[object], object]) -> T:
        return _value(self.left, env) + _value(self.right, env)


class Subtract(_Arithmetic[T]):
    def eval(self, env: Dict[type[object], object]) -> T:
        return _value(self.left, env) - _value(self.right, env)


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
    if isinstance(expr, (Eq, _Arithmetic)):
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
class Eq(Expr[bool]):
    left: object
    right: object

    def eval(self, env: Dict[type[object], object]) -> bool:
        return _value(self.left, env) == _value(self.right, env)


@dataclass(frozen=True)
class InRange(Expr[bool]):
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
class And(Expr[bool]):
    left: Expr[bool]
    right: Expr[bool]

    def eval(self, env: Dict[type[object], object]) -> bool:
        return self.left.eval(env) and self.right.eval(env)


@dataclass(frozen=True)
class Or(Expr[bool]):
    left: Expr[bool]
    right: Expr[bool]

    def eval(self, env: Dict[type[object], object]) -> bool:
        return self.left.eval(env) or self.right.eval(env)


@dataclass(frozen=True)
class Not(Expr[bool]):
    expr: Expr[bool]

    def eval(self, env: Dict[type[object], object]) -> bool:
        return not self.expr.eval(env)


__all__ = [
    "Expr",
    "Mapped",
    "Order",
    "Column",
    "Add",
    "Subtract",
    "Tuple",
    "_value",
    "_tables_in_expr",
    "Eq",
    "InRange",
    "And",
    "Or",
    "Not",
]
