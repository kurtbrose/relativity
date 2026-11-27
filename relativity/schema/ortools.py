"""Optional CP-SAT lowering for integer and whole-second UTC expressions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence, cast

from ortools.sat.python import cp_model

from .evaluator import Evaluator
from .expr import Add, And, Column, Eq, Expr, InRange, Order, Subtract
from .query import Query, Result
from .solve import Domain, Scalar, T, _Assignment

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_SECOND = timedelta(seconds=1)
_Constraint = cp_model.BoundedLinearExpression | bool


@dataclass(frozen=True)
class _Term:
    value: int | cp_model.LinearExpr
    kind: type[Scalar]


def _encode(value: Scalar) -> int:
    if type(value) is int:
        return value
    if isinstance(value, datetime):
        if value.tzinfo is not timezone.utc:
            raise ValueError("CP-SAT timestamps must use timezone.utc")
        value = value - _EPOCH
    if isinstance(value, timedelta):
        if value.microseconds:
            raise ValueError("CP-SAT temporal values must use whole seconds")
        return value // _SECOND
    raise TypeError(f"unsupported CP-SAT scalar: {type(value).__name__}")


class _CpSatProblem:
    """Bind concrete records and choose values for explicitly declared columns.

    Supports linear arithmetic, equality, ranges, and conjunctions. Temporal
    columns use whole-second UTC datetimes or whole-second timedeltas.
    """

    def __init__(self, *, inputs: Mapping[type, object] | None = None) -> None:
        self._inputs = dict(inputs or {})
        self._model = cp_model.CpModel()
        self._variables: dict[Column[Any], cp_model.IntVar] = {}

    def variable(
        self, column: Column[T], lower: T, upper: T, *, step: int | timedelta | None = None
    ) -> None:
        """Declare an unknown, overriding any input value for this column."""
        kind = column.value_type
        if kind not in (int, datetime, timedelta) or type(lower) is not kind or type(upper) is not kind:
            raise TypeError("CP-SAT variable bounds must match the column's scalar type")
        if column in self._variables:
            raise ValueError(f"column is already a variable: {column.table.__name__}.{column.name}")
        lo, hi = _encode(lower), _encode(upper)
        domain = Domain(lower, upper, step)
        increment = _encode(domain.increment)
        name = f"{column.table.__name__}.{column.name}"
        variable = self._model.new_int_var(lo, hi, name)
        if increment != 1:
            offset = self._model.new_int_var(0, (hi - lo) // increment, f"{name}.step")
            self._model.add(variable == lo + increment * offset)
        self._variables[column] = variable

    def require(self, *predicates: Expr[bool]) -> None:
        """Add constraints after the entire batch has been translated."""
        constraints = [
            constraint
            for predicate in predicates
            for constraint in _predicates.evaluate(predicate, self)
        ]
        for constraint in constraints:
            self._model.add(constraint)

    def solve(self, ordering: Sequence[Order[Any]] = ()) -> Result | None:
        """Optimize each ordering term while fixing all preceding optima."""
        solver = cp_model.CpSolver()
        objectives = [(self._lower(order.expr).value, order.descending) for order in ordering]
        for index, (expression, descending) in enumerate(objectives or [(None, False)]):
            if expression is not None:
                optimize = self._model.maximize if descending else self._model.minimize
                optimize(expression)
            status = solver.solve(self._model)
            if status == cp_model.INFEASIBLE:
                return None
            if status != cp_model.OPTIMAL:
                raise RuntimeError(f"CP-SAT did not solve the problem: {solver.status_name(status)}")
            if expression is not None and index + 1 < len(objectives):
                self._model.add(expression == solver.value(expression))
        values: dict[Column[Any], Scalar] = {}
        for column, variable in self._variables.items():
            value = solver.value(variable)
            kind = column.value_type
            if kind is datetime:
                values[column] = _EPOCH + value * _SECOND
            elif kind is timedelta:
                values[column] = value * _SECOND
            else:
                values[column] = value
        return Result(values)

    def _lower(self, value: object) -> _Term:
        if isinstance(value, Expr):
            return _scalars.evaluate(value, self)
        kind = type(value)
        if kind not in (int, datetime, timedelta):
            raise TypeError(f"unsupported CP-SAT scalar: {kind.__name__}")
        return _Term(_encode(cast(Scalar, value)), cast(type[Scalar], kind))


def solve(request: Query) -> list[Result]:
    """Run a query with CP-SAT and apply its shared ordering and grouping."""
    ordering = tuple(order for order in request._ordering if request._varies(order.expr))

    def solve_row(inputs: Mapping[type, object]) -> _Assignment | None:
        problem = _CpSatProblem(inputs=inputs)
        for column, domain in request.unknowns.items():
            problem.variable(column, domain.lower, domain.upper, step=domain.step)
        problem.require(*request._predicates)
        result = problem.solve(ordering)
        if result is None:
            return None
        return {column: result.value(column) for column in request.unknowns}

    return request._execute(solve_row)


_scalars = Evaluator[_CpSatProblem]()
_predicates = Evaluator[_CpSatProblem]()


@_scalars.handles(Column)
def _column(node: Column[Any], problem: _CpSatProblem) -> _Term:
    if node in problem._variables:
        return _Term(problem._variables[node], cast(type[Scalar], node.value_type))
    if node.table in problem._inputs:
        term = problem._lower(node.eval(problem._inputs))
        if term.kind is not node.value_type:
            raise TypeError(f"CP-SAT input does not match the declared type of {node.name}")
        return term
    raise ValueError(f"unbound CP-SAT column: {node.table.__name__}.{node.name}")


_ADDITION = {
    (int, int): int,
    (datetime, timedelta): datetime,
    (timedelta, datetime): datetime,
    (timedelta, timedelta): timedelta,
}
_SUBTRACTION = {
    (int, int): int,
    (datetime, datetime): timedelta,
    (datetime, timedelta): datetime,
    (timedelta, timedelta): timedelta,
}


def _arithmetic(node: Add[Any] | Subtract[Any], problem: _CpSatProblem) -> _Term:
    left, right = problem._lower(node.left), problem._lower(node.right)
    add = isinstance(node, Add)
    result = (_ADDITION if add else _SUBTRACTION).get((left.kind, right.kind))
    if result is None:
        raise TypeError("unsupported CP-SAT arithmetic operand types")
    value = left.value + right.value if add else left.value - right.value
    return _Term(value, result)


_scalars.handles(Add)(_arithmetic)
_scalars.handles(Subtract)(_arithmetic)


def _matching_bound(term: _Term, value: object, problem: _CpSatProblem) -> int | cp_model.LinearExpr:
    bound = problem._lower(value)
    if term.kind is not bound.kind:
        raise TypeError("CP-SAT comparison requires operands of the same type")
    return bound.value


@_predicates.handles(Eq)
def _equal(node: Eq, problem: _CpSatProblem) -> list[_Constraint]:
    left = problem._lower(node.left)
    return [left.value == _matching_bound(left, node.right, problem)]


@_predicates.handles(InRange)
def _range(node: InRange, problem: _CpSatProblem) -> list[_Constraint]:
    term = problem._lower(node.col)
    constraints: list[_Constraint] = []
    if node.lo is not None:
        bound = _matching_bound(term, node.lo, problem)
        constraints.append(term.value >= bound if node.lo_inc else term.value > bound)
    if node.hi is not None:
        bound = _matching_bound(term, node.hi, problem)
        constraints.append(term.value <= bound if node.hi_inc else term.value < bound)
    return constraints


@_predicates.handles(And)
def _both(node: And, problem: _CpSatProblem) -> list[_Constraint]:
    return _predicates.evaluate(node.left, problem) + _predicates.evaluate(node.right, problem)
