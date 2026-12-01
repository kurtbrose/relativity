"""Shared solve requests and a small exhaustive reference executor."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import product
from math import prod
from typing import TYPE_CHECKING, Any, Generic, Iterator, Mapping, TypeVar, cast

from .expr import Column

if TYPE_CHECKING:
    from .query import Query, Result

Scalar = int | datetime | timedelta
T = TypeVar("T", bound=Scalar)
_Assignment = dict[Column[Any], Scalar]
_Inputs = Mapping[type, object]


@dataclass(frozen=True)
class Domain(Generic[T]):
    """Inclusive bounds on a grid starting at lower."""

    lower: T
    upper: T
    step: int | timedelta | None = None

    def __post_init__(self) -> None:
        kind = type(self.lower)
        if kind not in (int, datetime, timedelta) or type(self.upper) is not kind:
            raise TypeError("domain bounds must have the same scalar type")
        if self.lower > cast(Any, self.upper):
            raise ValueError("domain lower bound exceeds its upper bound")
        step = self.increment
        if kind is int:
            valid = type(step) is int and step > 0
        else:
            valid = type(step) is timedelta and step > timedelta()
        if not valid:
            raise ValueError("domain step must be positive and match the bound type")

    @property
    def increment(self) -> int | timedelta:
        if self.step is not None:
            return self.step
        return 1 if type(self.lower) is int else timedelta(seconds=1)

    def size(self) -> int:
        lower, upper, step = self.lower, self.upper, self.increment
        if isinstance(lower, int) and isinstance(upper, int) and isinstance(step, int):
            return (upper - lower) // step + 1
        if isinstance(lower, datetime) and isinstance(upper, datetime) and isinstance(step, timedelta):
            return (upper - lower) // step + 1
        assert isinstance(lower, timedelta) and isinstance(upper, timedelta) and isinstance(step, timedelta)
        return (upper - lower) // step + 1

    def values(self) -> Iterator[T]:
        lower, step = self.lower, self.increment
        for index in range(self.size()):
            yield cast(T, cast(Any, lower) + index * step)


class _AssignedRow:
    def __init__(self, source: object, fields: Mapping[str, Scalar]) -> None:
        self.__source = source
        self.__fields = fields

    def __getattr__(self, name: str) -> object:
        if name in self.__fields:
            return self.__fields[name]
        return getattr(self.__source, name)


def _bind(inputs: _Inputs, assignment: _Assignment) -> dict[type, object]:
    grouped: dict[type, dict[str, Scalar]] = {}
    for column, value in assignment.items():
        grouped.setdefault(column.table, {})[column.name] = value
    env = dict(inputs)
    for table, fields in grouped.items():
        env[table] = _AssignedRow(env.get(table), fields)
    return env


def solve_python(request: Query, *, max_candidates: int = 100_000) -> list[Result]:
    """Enumerate small finite domains using native expression evaluation."""
    domains = request.unknowns
    if len(request.inputs) * prod(domain.size() for domain in domains.values()) > max_candidates:
        raise ValueError("solve request is too large for Python enumeration")

    def solve_row(inputs: _Inputs) -> _Assignment | None:
        best: _Assignment | None = None
        best_rank: tuple[Any, ...] = ()
        for values in product(*(domain.values() for domain in domains.values())):
            assignment = dict(zip(domains, values))
            env = _bind(inputs, assignment)
            if all(predicate.eval(env) for predicate in request._predicates):
                if not request._ordering:
                    return assignment
                rank = request._rank(env)
                if best is None or request._compare(rank, best_rank) < 0:
                    best, best_rank = assignment, rank
        return best

    return request._execute(solve_row)
