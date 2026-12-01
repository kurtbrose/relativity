from __future__ import annotations

from dataclasses import dataclass, field, replace
from functools import cmp_to_key
from itertools import product
from bisect import bisect_left, bisect_right
from typing import Any, Callable, Generic, Iterable, Iterator, Mapping, Sequence, TypeVar, cast, overload

from .expr import Add, Column, Expr, Eq, Follow, InRange, Order, Subtract, Tuple, _columns_in, _value
from .index import OrderedIndex, index_key
from .solve import Domain, _Assignment, _Inputs, _bind
if True:  # pragma: no cover - for type checking without runtime import
    from .schema import Schema, Table  # type: ignore


_ROW_DEPENDENT = (Add, Subtract, Follow)


@dataclass(frozen=True)
class SourcePlan:
    table: type["Table"]
    scan: "Scan"


class Scan:
    def run(self, schema: "Schema", env: dict[type["Table"], object] | None = None) -> list[object]:
        raise NotImplementedError


@dataclass(frozen=True)
class FullScan(Scan):
    base: type

    def run(self, s: "Schema", env: dict[type["Table"], object] | None = None) -> list[object]:
        return list(s._tables.get(self.base, {}))


@dataclass(frozen=True)
class EqScan(Scan):
    base: type
    index_expr: Expr
    key: Any
    ordered: bool

    def run(self, s: "Schema", env: dict[type["Table"], object] | None = None) -> list[object]:
        idx = s._indices[self.index_expr]
        key_env = env or {}
        key = (
            tuple(_value(k, key_env) for k in self.key)
            if isinstance(self.key, tuple)
            else _value(self.key, key_env)
        )
        if self.ordered:
            keys = idx.keys
            lo = bisect_left(keys, key, key=index_key)
            hi = bisect_right(keys, key, key=index_key)
            return [row for _, row in keys[lo:hi]]
        return list(idx.data.get(key, {}))


@dataclass(frozen=True)
class RangeScan(Scan):
    base: type
    index: OrderedIndex
    lo: object | None
    lo_inc: bool
    hi: object | None
    hi_inc: bool

    def run(self, s: "Schema", env: dict[type["Table"], object] | None = None) -> list[object]:
        keys = self.index.keys
        lower = bisect_left if self.lo_inc else bisect_right
        upper = bisect_right if self.hi_inc else bisect_left
        lo = 0 if self.lo is None else lower(keys, _value(self.lo, env or {}), key=index_key)
        hi = len(keys) if self.hi is None else upper(keys, _value(self.hi, env or {}), key=index_key)
        return [row for _, row in keys[lo:hi]]


@dataclass(frozen=True)
class BoolScan(Scan):
    base: type
    index_expr: Expr

    def run(self, s: "Schema", env: dict[type["Table"], object] | None = None) -> list[object]:
        idx = s._indices[self.index_expr]
        return list(idx.data.get(True, {}))


def _norm_one(pred: Expr) -> Expr:
    if isinstance(pred, Eq):
        left, right = pred.left, pred.right
        if isinstance(right, Expr) and not isinstance(left, Expr):
            return Eq(right, left)
        if isinstance(left, Expr) and not isinstance(right, Expr):
            return pred
        if repr(left) > repr(right):
            return Eq(right, left)
        return pred
    return pred


def _normalize(preds: Sequence[Expr]) -> list[Expr]:
    ranges: dict[Expr, InRange] = {}
    others: list[Expr] = []
    for p in preds:
        np = _norm_one(p)
        if isinstance(np, InRange) and not isinstance(np.lo, _ROW_DEPENDENT) and not isinstance(
            np.hi, _ROW_DEPENDENT
        ):
            col = np.col
            existing = ranges.get(col)
            if existing:
                lo, lo_inc = existing.lo, existing.lo_inc
                hi, hi_inc = existing.hi, existing.hi_inc
                if np.lo is not None:
                    if lo is None or np.lo > lo or (np.lo == lo and not np.lo_inc):
                        lo, lo_inc = np.lo, np.lo_inc
                    elif np.lo == lo:
                        lo_inc = lo_inc and np.lo_inc
                if np.hi is not None:
                    if hi is None or np.hi < hi or (np.hi == hi and not np.hi_inc):
                        hi, hi_inc = np.hi, np.hi_inc
                    elif np.hi == hi:
                        hi_inc = hi_inc and np.hi_inc
                ranges[col] = InRange(col, lo, lo_inc, hi, hi_inc)
            else:
                ranges[col] = np
        else:
            others.append(np)
    return list(ranges.values()) + others


class Planner:
    def __init__(self, schema: "Schema") -> None:
        self.s = schema

    def plan(
        self, tables: Sequence[type["Table"]], preds: Sequence[Expr]
    ) -> tuple[list[SourcePlan], list[Expr]]:
        remaining = list(preds)
        plans: list[SourcePlan] = []
        for t in tables:
            base = getattr(t, "__table__", t)
            scan = self._pick_scan_for_table(base, remaining)
            plans.append(SourcePlan(t, scan))
        return plans, remaining

    def _pick_scan_for_table(self, base: type, preds: list[Expr]) -> Scan:
        # Check for composite indexes matching multiple equality predicates
        for idx_expr, idx in self.s._indices.items():
            if not self._same_base(idx.table, base):
                continue
            if not isinstance(idx_expr, Tuple):
                continue
            if idx.where is not None and idx.where not in preds:
                continue
            keys: list[object] = []
            used: list[Expr] = []
            for sub in idx_expr.exprs:
                match = False
                for pred in preds:
                    if isinstance(pred, Eq):
                        for expr, other in ((pred.left, pred.right), (pred.right, pred.left)):
                            if expr is sub and not isinstance(other, _ROW_DEPENDENT):
                                keys.append(other)
                                used.append(pred)
                                match = True
                                break
                        if match:
                            break
                if not match:
                    break
            else:
                for p in used:
                    preds.remove(p)
                if idx.where is not None:
                    preds.remove(idx.where)
                ordered = isinstance(idx, OrderedIndex)
                return EqScan(base, idx_expr, tuple(keys), ordered)

        for pred in list(preds):
            if isinstance(pred, Eq):
                for expr, other in ((pred.left, pred.right), (pred.right, pred.left)):
                    if isinstance(other, _ROW_DEPENDENT):
                        continue
                    idx = self.s._indices.get(expr)
                    if idx and self._same_base(idx.table, base):
                        if idx.where is not None and idx.where not in preds:
                            continue
                        ordered = isinstance(idx, OrderedIndex)
                        preds.remove(pred)
                        if idx.where is not None:
                            preds.remove(idx.where)
                        if not isinstance(other, Expr) and not isinstance(other, type):
                            key = _value(other, {})
                            return EqScan(base, expr, key, ordered)
                        return EqScan(base, expr, other, ordered)
        for pred in list(preds):
            r = self._range_scan_for_pred(base, pred, preds)
            if r is not None:
                preds.remove(pred)
                return r
        for pred in list(preds):
            idx = self.s._indices.get(pred)
            if idx and self._same_base(idx.table, base):
                if idx.where is not None and idx.where not in preds:
                    continue
                preds.remove(pred)
                if idx.where is not None:
                    preds.remove(idx.where)
                return BoolScan(base, pred)
        return FullScan(base)
    def _range_scan_for_pred(self, base: type, pred: Expr, preds: list[Expr]) -> RangeScan | None:
        def ordered_idx(expr: Expr) -> OrderedIndex | None:
            idx = self.s._indices.get(expr)
            if (
                isinstance(idx, OrderedIndex)
                and self._same_base(idx.table, base)
                and (idx.where is None or idx.where in preds)
            ):
                return idx
            return None

        if isinstance(pred, InRange):
            if isinstance(pred.lo, _ROW_DEPENDENT) or isinstance(pred.hi, _ROW_DEPENDENT):
                return None
            idx = ordered_idx(pred.col)
            if idx:
                if idx.where is not None:
                    preds.remove(idx.where)
                return RangeScan(base, idx, pred.lo, pred.lo_inc, pred.hi, pred.hi_inc)
        return None

    @staticmethod
    def _same_base(tbl: type, base: type) -> bool:
        idx_base = getattr(tbl, "__table__", tbl)
        return idx_base is base


R = TypeVar("R", covariant=True)
Value = TypeVar("Value")
Other = TypeVar("Other")


@dataclass(frozen=True)
class Result:
    _values: Mapping[Column[Any], object]

    def value(self, column: Column[Value]) -> Value:
        """Read a selected column in its declared Python type."""
        return cast(Value, self._values[column])


@dataclass(frozen=True)
class RowSource(Generic[R]):
    """A model namespace and the existing objects it is bound to."""

    model: type
    rows: tuple[R, ...]


@dataclass(frozen=True)
class Query(Iterable[R]):
    """One fluent query for live rows, supplied rows, or bounded solve inputs."""

    unknowns: Mapping[Column[Any], Domain[Any]] = field(default_factory=dict)
    inputs: Sequence[_Inputs] = field(default_factory=lambda: ({},))
    _schema: Schema | None = field(default=None, repr=False)
    _tables: tuple[type[Table], ...] = field(default=(), repr=False)
    _row_sources: tuple[RowSource[object], ...] = field(default=(), repr=False)
    _predicates: tuple[Expr[bool], ...] = field(default=(), repr=False)
    _ordering: tuple[Order[Any], ...] = field(default=(), repr=False)
    _groups: tuple[Expr[Any], ...] = field(default=(), repr=False)
    _selected: tuple[Column[Any], ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        for column, domain in self.unknowns.items():
            if column.value_type is not type(domain.lower):
                raise TypeError(f"domain type does not match {column.name}")

    @overload
    @classmethod
    def from_rows(cls, source: RowSource[Value], /) -> Query[Value]: ...

    @overload
    @classmethod
    def from_rows(
        cls, first: RowSource[Value], second: RowSource[Other], /
    ) -> Query[tuple[Value, Other]]: ...

    @overload
    @classmethod
    def from_rows(cls, *sources: RowSource[object]) -> Query[object]: ...

    @classmethod
    def from_rows(cls, *sources: RowSource[object]) -> Query[object]:
        """Build a read-only query over supplied rows, without a storage engine."""
        if not sources:
            raise TypeError("from_rows() requires at least one source")
        if len({source.model for source in sources}) != len(sources):
            raise ValueError("each row source needs a distinct model namespace")
        return Query(_row_sources=sources)

    def where(self, *predicates: Expr[bool]) -> Query[R]:
        return replace(self, _predicates=(*self._predicates, *predicates))

    def order_by(self, *ordering: Order[Any]) -> Query[R]:
        return replace(self, _ordering=(*self._ordering, *ordering))

    def group_by(self, *keys: Expr[Any]) -> Query[R]:
        """Keep the first ranked result for each group key."""
        return replace(self, _groups=(*self._groups, *keys))

    def select(self, *columns: Column[Any]) -> Query[Result]:
        return cast("Query[Result]", replace(self, _selected=columns))

    def _rank(self, env: dict[type, object]) -> tuple[Any, ...]:
        return tuple(order.expr.eval(env) for order in self._ordering)

    def _varies(self, expression: Expr[Any]) -> bool:
        return any(column in self.unknowns for column in _columns_in(expression))

    def _compare(self, left: tuple[Any, ...], right: tuple[Any, ...]) -> int:
        for a, b, order in zip(left, right, self._ordering):
            if a != b:
                precedes = a > b if order.descending else a < b
                return -1 if precedes else 1
        return 0

    def _finalize(self, envs: Iterable[dict[type, object]]) -> Iterator[dict[type, object]]:
        if self._ordering:
            rank_key = cmp_to_key(self._compare)
            envs = sorted(envs, key=lambda env: rank_key(self._rank(env)))

        seen = set()
        for env in envs:
            if self._groups:
                group = tuple(key.eval(env) for key in self._groups)
                if group in seen:
                    continue
                seen.add(group)
            yield env

    def _project(self, env: dict[type, object], columns: Sequence[Column[Any]]) -> Result:
        return Result({column: column.eval(env) for column in columns})

    def _execute(self, solve_row: Callable[[_Inputs], _Assignment | None]) -> list[Result]:
        if self._schema is not None or self._row_sources:
            raise TypeError("this query is bound to a row source")
        if any(self._varies(key) for key in self._groups):
            raise ValueError("solve groups must depend on bound inputs")
        candidates = []
        for inputs in self.inputs:
            assignment = solve_row(inputs)
            if assignment is not None:
                candidates.append(_bind(inputs, assignment))
        columns = self._selected or tuple(self.unknowns)
        return [self._project(env, columns) for env in self._finalize(candidates)]

    def __iter__(self) -> Iterator[R]:
        if self._row_sources:
            models = tuple(source.model for source in self._row_sources)
            yield from self._results(self._scan_rows(models), models)
            return
        schema = self._schema
        if schema is None:
            raise TypeError("pass this query to a solve executor")
        with schema._lock:
            results = list(self._results(self._scan(schema), self._tables))
        yield from results

    def _results(
        self, envs: Iterable[dict[type, object]], models: Sequence[type]
    ) -> Iterator[R]:
        for env in self._finalize(envs):
            if self._selected:
                yield cast(R, self._project(env, self._selected))
            else:
                rows = tuple(env[model] for model in models)
                yield cast(R, rows[0] if len(rows) == 1 else rows)

    def _scan_rows(self, models: tuple[type, ...]) -> Iterator[dict[type, object]]:
        for rows in product(*(source.rows for source in self._row_sources)):
            env = dict(zip(models, rows))
            if all(predicate.eval(env) for predicate in self._predicates):
                yield env

    def update(self, **changes: object) -> int:
        """Apply the same checked edit to live rows selected by this query."""
        schema = self._schema
        if schema is None or len(self._tables) != 1 or self._selected:
            raise TypeError("update() requires one live table without projection")
        with schema._lock:
            rows = (cast("Table", env[self._tables[0]]) for env in self._finalize(self._scan(schema)))
            return schema.update(dict.fromkeys(rows, changes))

    def _scan(self, schema: Schema) -> Iterator[dict[type, object]]:
        planner = Planner(schema)
        plans, residual = planner.plan(self._tables, _normalize(self._predicates))
        env: dict[type, object] = {}

        def backtrack(index: int) -> Iterator[dict[type, object]]:
            if index == len(plans):
                if all(pred.eval(env) for pred in residual):
                    yield env.copy()
                return
            plan = plans[index]
            for row in plan.scan.run(schema, env):
                env[plan.table] = row
                yield from backtrack(index + 1)
            env.pop(plan.table, None)

        results = backtrack(0)
        if self._ordering and len(self._tables) == 1:
            table = self._tables[0]
            base = getattr(table, "__table__", table)
            positions = {row: pos for pos, row in enumerate(schema._tables.get(base, {}))}
            yield from sorted(results, key=lambda item: positions[item[table]])
        else:
            yield from results


__all__ = ["Query", "Result", "RowSource"]
