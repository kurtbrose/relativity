"""Shared solve requests and a small exhaustive reference executor."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import product
from math import prod
from typing import Any, Generic, Iterator, Mapping, TypeVar, cast

from .expr import Column, Expr

Scalar = int | datetime | timedelta
T = TypeVar("T", bound=Scalar)
Value = TypeVar("Value")
Objective = Expr[int] | Expr[datetime] | Expr[timedelta]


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


@dataclass(frozen=True)
class Solution:
    _values: Mapping[Column[Any], object]

    def value(self, column: Column[Value]) -> Value:
        """Read a selected column in its declared Python type."""
        return cast(Value, self._values[column])


@dataclass(frozen=True)
class SolveRequest:
    inputs: Mapping[type, object]
    unknowns: Mapping[Column[Any], Domain[Any]]
    where: Expr[bool]
    select: tuple[Column[Any], ...]
    minimize: Objective | None = None

    def __post_init__(self) -> None:
        for column, domain in self.unknowns.items():
            if column.value_type is not type(domain.lower):
                raise TypeError(f"domain type does not match {column.name}")
        for column in self.select:
            if column not in self.unknowns and column.table not in self.inputs:
                raise ValueError(f"selected column is unbound: {column.name}")

    def _project(self, assignment: Mapping[Column[Any], object]) -> Solution:
        return Solution({
            column: assignment[column] if column in assignment else getattr(
                self.inputs[column.table], column.name
            )
            for column in self.select
        })


class _AssignedRow:
    def __init__(self, source: object, fields: Mapping[str, Scalar]) -> None:
        self.__source = source
        self.__fields = fields

    def __getattr__(self, name: str) -> object:
        if name in self.__fields:
            return self.__fields[name]
        return getattr(self.__source, name)


def solve_python(request: SolveRequest, *, max_candidates: int = 100_000) -> Solution | None:
    """Enumerate a small finite request using native expression evaluation."""
    domains = request.unknowns
    if prod(domain.size() for domain in domains.values()) > max_candidates:
        raise ValueError("solve request is too large for Python enumeration")

    best: dict[Column[Any], Scalar] | None = None
    best_score: Any = None
    for values in product(*(domain.values() for domain in domains.values())):
        assignment = dict(zip(domains, values))
        grouped: dict[type, dict[str, Scalar]] = {}
        for column, value in assignment.items():
            grouped.setdefault(column.table, {})[column.name] = value
        env = dict(request.inputs)
        for table, fields in grouped.items():
            env[table] = _AssignedRow(env.get(table), fields)
        if request.where.eval(env):
            if request.minimize is None:
                return request._project(assignment)
            score = request.minimize.eval(env)
            if best is None or score < best_score:
                best, best_score = assignment, score
    return None if best is None else request._project(best)
