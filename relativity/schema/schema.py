from __future__ import annotations

import dataclasses
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field
from functools import wraps
from bisect import bisect_right
from threading import RLock
from types import UnionType
from typing import (
    TYPE_CHECKING, ClassVar, Generic, Iterator, Mapping, TypeVar, Union, get_args, get_origin,
    get_type_hints, overload,
)

if TYPE_CHECKING:
    from typing_extensions import dataclass_transform
else:
    try:  # pragma: no cover - for Python <3.11
        from typing import dataclass_transform
    except ImportError:  # pragma: no cover - fallback for old Python
        try:
            from typing_extensions import dataclass_transform
        except ImportError:  # pragma: no cover - minimal stub
            def dataclass_transform(*args, **kwargs):  # type: ignore[unused-argument]
                def decorator(cls):
                    return cls

                return decorator


from ._util import _dict_field
from .expr import Expr, Column, Tuple, _ProposedEnv, _tables_in_expr
from .index import Index, OrderedIndex, index_key

T = TypeVar("T")


def _locked(method):
    @wraps(method)
    def run(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return run


class Ref(Generic[T]):
    """Legacy annotation for a field whose value is a direct row reference."""


class Field(Generic[T]):
    """Declare a field with typed expression access on the class."""

    @overload
    def __init__(self) -> None: ...
    @overload
    def __init__(self, *, default: T) -> None: ...

    def __init__(self, *, default: object = dataclasses.MISSING) -> None:
        self.default = default
        self._column: Column[T]

    def __set_name__(self, owner: type, name: str) -> None:
        self._column = Column(owner, name)

    @overload
    def __get__(self, instance: None, owner: type) -> Column[T]: ...
    @overload
    def __get__(self, instance: Model | Table, owner: type) -> T: ...

    def __get__(self, instance: Model | Table | None, owner: type) -> Column[T] | T:
        return self._column.__get__(instance, owner)

    def __set__(self, instance: object, value: T) -> None:
        instance.__dict__[self._column.name] = value


def _declare_columns(cls: type) -> set[str]:
    declared = {name: value for name, value in vars(cls).items() if isinstance(value, Field)}
    if declared:
        annotations = dict(vars(cls).get("__annotations__", {}))
        resolved = (
            get_type_hints(cls)
            if any(isinstance(annotations.get(name), str) for name in declared)
            else annotations
        )
        for name, descriptor in declared.items():
            annotation = resolved.get(name)
            if get_origin(annotation) is not Field:
                raise TypeError(f"{cls.__name__}.{name} requires a Field[T] annotation")
            annotations[name] = get_args(annotation)[0]
            setattr(cls, name, field(default=descriptor.default))
        cls.__annotations__ = annotations
    dataclass(eq=False, frozen=True)(cls)
    names = tuple(item.name for item in dataclasses.fields(cls))
    for name in names:
        setattr(cls, name, declared.get(name) or Column(cls, name))
    return set(names)


@dataclass_transform(frozen_default=True, eq_default=False, field_specifiers=(Field,))
class Model:
    """An annotated record and expression namespace with no backing table."""

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        _declare_columns(cls)


@dataclass_transform(field_specifiers=(Field,))
class Table:
    """Base class for tables whose stored rows support checked field assignment."""

    __schema__: ClassVar["Schema"]
    _schema_ctx: ClassVar["Schema | None"] = None

    def __init_subclass__(cls, *, schema: "Schema" | None = None, **kw) -> None:  # type: ignore[override]
        super().__init_subclass__(**kw)
        if schema is None:
            schema = Table._schema_ctx
        if schema is None:  # pragma: no cover - defensive
            raise TypeError("schema.Table subclass without schema")
        field_names = _declare_columns(cls)
        frozen_setattr = cls.__setattr__

        def set_field(row: Table, name: str, value: object) -> None:
            owner = row.__schema__
            with owner._lock:
                if name in field_names and owner._contains(row):
                    owner.update({row: {name: value}})
                else:
                    frozen_setattr(row, name, value)

        cls.__setattr__ = set_field
        cls.__schema__ = schema
        schema._tables.setdefault(cls, {})
        Table._schema_ctx = None


class _RowEdit:
    def __init__(self, transaction: _Transaction, row: Table) -> None:
        object.__setattr__(self, "_transaction", transaction)
        object.__setattr__(self, "_row", row)

    def __getattr__(self, name: str) -> object:
        changes = self._transaction._changes_for(self._row)
        if name in changes:
            return changes[name]
        return getattr(self._row, name)

    def __setattr__(self, name: str, value: object) -> None:
        self._transaction._changes_for(self._row)[name] = value


class _Transaction:
    def __init__(self) -> None:
        self._edits: dict[Table, dict[str, object]] = {}
        self._open = True

    def _changes_for(self, row: Table) -> dict[str, object]:
        if not self._open:
            raise RuntimeError("transaction is closed")
        return self._edits.setdefault(row, {})

    def edit(self, row: Table) -> _RowEdit:
        """Return an editor whose field assignments are staged until commit."""
        if not self._open:
            raise RuntimeError("transaction is closed")
        return _RowEdit(self, row)


@dataclass(repr=False)
class Schema:
    _tables: dict[type[Table], dict[Table, None]] = _dict_field()
    _indices: dict[Expr, Index] = _dict_field()
    _lock: RLock = field(default_factory=RLock, init=False, compare=False)
    _update_checks: list[tuple[type[Table], Expr, str]] = field(
        default_factory=list, init=False, compare=False
    )

    @property
    def Table(self) -> type[Table]:
        Table._schema_ctx = self

        class _Shim:
            @staticmethod
            def __mro_entries__(bases):  # drop self, keep Table
                return (Table,)

        return _Shim()  # type: ignore[misc]

    def _contains(self, row: object) -> bool:
        return row in self._tables.get(type(row), {})

    @_locked
    def ref(self, row: T) -> T:
        if not self._contains(row):
            raise KeyError("row is not in this schema")
        return row

    def get(self, row: T) -> T:
        return self.ref(row)

    def _reference_fields(self, table: type[Table]):
        annotations = table.__dict__.get("__annotations__", {})
        if any(isinstance(typ, str) for typ in annotations.values()):
            localns = {cls.__name__: cls for cls in self._tables}
            localns[table.__name__] = table
            annotations = get_type_hints(table, localns=localns)
        for name, typ in annotations.items():
            nullable = False
            if get_origin(typ) in (Union, UnionType):
                args = get_args(typ)
                if len(args) == 2 and type(None) in args:
                    nullable = True
                    typ = next(arg for arg in args if arg is not type(None))
            if get_origin(typ) is Ref:
                typ = get_args(typ)[0]
            if isinstance(typ, type) and issubclass(typ, Table):
                yield name, typ, nullable

    def _check_refs(self, row: Table) -> None:
        for name, target_type, nullable in self._reference_fields(type(row)):
            target = getattr(row, name)
            if target is None and nullable:
                continue
            if not isinstance(target, target_type) or not self._contains(target):
                raise KeyError("invalid reference")

    @_locked
    def add(self, row: Table) -> None:
        if row.__schema__ is not self:
            raise KeyError("row belongs to another schema")
        if self._contains(row):
            return
        self._check_refs(row)
        pending = []
        for idx in self._indices.values():
            if getattr(idx.table, "__table__", idx.table) is not type(row):
                continue
            env = {idx.table: row}
            if idx.where is not None and not idx.where.eval(env):
                continue
            key = idx.expr.eval(env)
            if isinstance(idx, OrderedIndex):
                pos = bisect_right(idx.keys, key, key=index_key)
                if idx.unique and pos and idx.keys[pos - 1][0] == key:
                    raise KeyError("duplicate key for unique index")
                pending.append((idx, key, pos))
            else:
                if idx.unique and key in idx.data:
                    raise KeyError("duplicate key for unique index")
                if not idx.unique:
                    hash(key)
                pending.append((idx, key, None))

        self._tables[type(row)][row] = None
        for idx, key, pos in pending:
            if isinstance(idx, OrderedIndex):
                idx.keys.insert(pos, (key, row))
            else:
                idx.data.setdefault(key, {})[row] = None

    @_locked
    def remove(self, row: Table, *, check_refs: bool = True) -> None:
        if not self._contains(row):
            raise KeyError("row is not in this schema")
        if check_refs:
            for table, rows in self._tables.items():
                for name, target_type, _ in self._reference_fields(table):
                    if not isinstance(row, target_type):
                        continue
                    idx = self._indices.get(getattr(table, name))
                    if idx is not None and idx.where is None and not isinstance(idx, OrderedIndex):
                        referenced = row in idx.data
                    else:
                        referenced = any(getattr(other, name) is row for other in rows)
                    if referenced:
                        raise KeyError("row is referenced")

        for idx in self._indices.values():
            if getattr(idx.table, "__table__", idx.table) is not type(row):
                continue
            env = {idx.table: row}
            if idx.where is not None and not idx.where.eval(env):
                continue
            key = idx.expr.eval(env)
            if isinstance(idx, OrderedIndex):
                idx.keys.remove((key, row))
            else:
                bucket = idx.data[key]
                del bucket[row]
                if not bucket:
                    del idx.data[key]
        del self._tables[type(row)][row]

    def all(self, *tables: type[Table]) -> "Query[object]":
        if not tables:
            raise TypeError("Schema.all() requires at least one table")
        from .query import Query  # import here to avoid circular
        return Query(_schema=self, _tables=tables)

    @_locked
    def index(self, *exprs: Expr, unique: bool = False, where: Expr | None = None) -> Index:
        """Create an index on one or more expressions.

        Multiple expressions are combined into :class:`Tuple`, allowing
        composite indexes.  Such indexes may be queried either with a
        matching ``Tuple`` expression or with separate equality predicates
        on each component (``a == x`` and ``b == y``) which the planner
        now treats as a single probe.

        ``unique`` enforces that the indexed expression yields distinct
        values for all rows.  ``where`` creates a partial index storing
        only rows for which the predicate evaluates to true.
        """
        if not exprs:
            raise TypeError("Schema.index() requires at least one expression")
        expr = exprs[0] if len(exprs) == 1 else Tuple(*exprs)
        tables = _tables_in_expr(expr)
        _tables_in_expr(where)
        if len(tables) != 1:
            raise TypeError("index expressions must reference exactly one table")
        tbl = tables.pop()
        idx = Index(expr, tbl, {}, unique, where)
        self._rebuild(idx, {})
        self._indices[expr] = idx
        return idx

    @_locked
    def ordered_index(
        self, *exprs: Expr, unique: bool = False, where: Expr | None = None
    ) -> OrderedIndex:
        if not exprs:
            raise TypeError("Schema.ordered_index() requires at least one expression")
        expr = exprs[0] if len(exprs) == 1 else Tuple(*exprs)
        tables = _tables_in_expr(expr)
        _tables_in_expr(where)
        if len(tables) != 1:
            raise TypeError("index expressions must reference exactly one table")
        tbl = tables.pop()
        idx = OrderedIndex(expr, tbl, unique=unique, where=where)
        self._rebuild(idx, {})
        self._indices[expr] = idx
        return idx

    @_locked
    def verify(self) -> None:
        for idx in self._indices.values():
            rebuilt = copy(idx)
            try:
                self._rebuild(rebuilt, {})
            except KeyError as error:
                raise AssertionError("duplicate key for unique index") from error
            if isinstance(idx, OrderedIndex):
                valid = idx.keys == rebuilt.keys
            else:
                valid = idx.data == rebuilt.data
            if not valid:
                raise AssertionError("index out of sync")

    @_locked
    def rebuild(self, index: Index) -> None:
        self._rebuild(index, {})

    def _rebuild(self, index: Index, proposed: Mapping[Table, Table]) -> None:
        base = getattr(index.table, "__table__", index.table)
        entries = []
        for row in self._tables.get(base, {}):
            candidate = proposed.get(row, row)
            env = {index.table: candidate}
            if index.where is None or index.where.eval(env):
                entries.append((index.expr.eval(env), row))

        if isinstance(index, OrderedIndex):
            entries.sort(key=index_key)
            if index.unique and any(
                index_key(a) == index_key(b) for a, b in zip(entries, entries[1:])
            ):
                raise KeyError("non-unique value for unique index")
            index.keys = entries
        else:
            data = {}
            for key, row in entries:
                bucket = data.setdefault(key, {})
                if index.unique and bucket:
                    raise KeyError("non-unique value for unique index")
                bucket[row] = None
            index.data = data

    @_locked
    def rebuild_all(self) -> None:
        for idx in list(self._indices.values()):
            self.rebuild(idx)

    @contextmanager
    def transaction(self) -> Iterator[_Transaction]:
        """Stage row edits and validate them as a batch on normal exit."""
        transaction = _Transaction()
        try:
            yield transaction
        finally:
            transaction._open = False
        self.update(transaction._edits)

    @_locked
    def check_updates(
        self, table: type[Table], predicate: Expr, *, message: str = "update check failed"
    ) -> None:
        """Require a query predicate to hold for each row of a table on update.

        The predicate sees the final proposed values across the batch.
        """
        if table not in self._tables:
            raise ValueError("check table must belong to this schema")
        if not isinstance(predicate, Expr) or _tables_in_expr(predicate, allow_follow=True) - {table}:
            raise ValueError("check must be an expression on the specified table")
        self._update_checks.append((table, predicate, message))

    def _prepare_update(
        self, edits: Mapping[Table, Mapping[str, object]]
    ) -> tuple[dict[Table, Table], list[tuple[Index, Index]]]:
        proposed: dict[Table, Table] = {}
        for row, changes in edits.items():
            if not self._contains(row):
                raise KeyError("row is not in this schema")
            fields = {item.name for item in dataclasses.fields(row)}
            unknown = changes.keys() - fields
            if unknown:
                raise TypeError(f"unknown row fields: {', '.join(sorted(unknown))}")
            if changes:
                candidate = object.__new__(type(row))
                object.__setattr__(candidate, "__dict__", {**vars(row), **changes})
                self._check_refs(candidate)
                proposed[row] = candidate

        if not proposed:
            return proposed, []

        env = _ProposedEnv(proposed)
        for table, predicate, message in self._update_checks:
            env.clear()
            for row in self._tables[table]:
                env[table] = row
                if not predicate.eval(env):
                    raise ValueError(message)

        affected = {type(row) for row in proposed}
        indexes: list[tuple[Index, Index]] = []
        for index in self._indices.values():
            if getattr(index.table, "__table__", index.table) in affected:
                staged = copy(index)
                self._rebuild(staged, proposed)
                indexes.append((index, staged))
        return proposed, indexes

    @_locked
    def validate_update(self, edits: Mapping[Table, Mapping[str, object]]) -> None:
        """Run the batch's update checks without publishing any changes."""
        self._prepare_update(edits)

    @_locked
    def update(self, edits: Mapping[Table, Mapping[str, object]]) -> int:
        """Validate a batch against its final state, then edit the original rows.

        Schema queries and writes serialize with this operation. Direct reads
        of live rows can observe a batch while it is being applied.
        """
        proposed, indexes = self._prepare_update(edits)
        for row, candidate in proposed.items():
            object.__setattr__(row, "__dict__", vars(candidate))
        for index, staged in indexes:
            if isinstance(index, OrderedIndex):
                index.keys = staged.keys
            else:
                index.data = staged.data
        return len(proposed)


def alias(table: type[Table]) -> type[Table]:
    class _Alias:
        __table__ = table

    for name in table.__dataclass_fields__:  # type: ignore[attr-defined]
        setattr(_Alias, name, Column(_Alias, name))

    return _Alias


__all__ = ["Field", "Model", "Schema", "Table", "Ref", "alias"]
