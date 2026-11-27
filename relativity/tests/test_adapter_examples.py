"""Anonymized examples for the expression extension seam."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import cached_property

import pytest

from relativity.schema import (
    Add, And, Column, Eq, Evaluator, Expr, Field, InRange, Model, Not, Or, Schema, Subtract,
)


def test_permission_adapter_preserves_lazy_loading_and_denial_order():
    class Actor(Model):
        operator: bool

    class Denied(Exception):
        pass

    @dataclass
    class Request:
        actor: Actor
        load_roles: Callable[[], set[str]]

        @cached_property
        def roles(self):
            return self.load_roles()

    @dataclass(frozen=True)
    class HasRole(Expr):
        name: str

    auth = Evaluator[Request]()

    @auth.handles(HasRole)
    def role(node, request):
        if node.name not in request.roles:
            raise Denied(f"{node.name} required")

    @auth.handles(Eq)
    def field_check(node, request):
        if not node.eval({Actor: request.actor}):
            raise Denied("operator required")

    @auth.handles(Or)
    def either(node, request):
        try:
            auth.evaluate(node.left, request)
        except Denied:
            auth.evaluate(node.right, request)

    @auth.handles(And)
    def both(node, request):
        auth.evaluate(node.left, request)
        auth.evaluate(node.right, request)

    @auth.handles(Not)
    def negate(node, request):
        try:
            auth.evaluate(node.expr, request)
        except Denied:
            return
        raise Denied("negated rule passed")

    loads = []

    def load_roles():
        loads.append("roles")
        return {"reader"}

    rule = (Actor.operator == True) | (
        (HasRole("editor") | HasRole("reader")) & ~HasRole("suspended")
    )
    auth.evaluate(rule, Request(Actor(True), load_roles))
    assert loads == []
    auth.evaluate(rule, Request(Actor(False), load_roles))
    assert loads == ["roles"]
    with pytest.raises(Denied, match="reader required"):
        auth.evaluate(rule, Request(Actor(False), set))

    def broken_loader():
        raise RuntimeError("lookup failed")

    with pytest.raises(RuntimeError, match="lookup failed"):
        auth.evaluate(rule, Request(Actor(False), broken_loader))


def test_booking_adapter_binds_known_fields_and_solves_unknowns():
    cp = pytest.importorskip("ortools.sat.python.cp_model")

    class Slot(Model):
        start: Field[datetime] = Field()
        end: Field[datetime] = Field()

    class Window(Model):
        start: Field[datetime] = Field()
        end: Field[datetime] = Field()
        duration: Field[timedelta] = Field()

    rule = (
        (Slot.start >= Window.start)
        & (Slot.end <= Window.end)
        & (Slot.end == Slot.start + Window.duration)
        & (Slot.end - Slot.start >= timedelta(minutes=30))
    )

    @dataclass
    class Problem:
        model: cp.CpModel
        window: Window
        variables: dict

    solver = Evaluator[Problem]()
    epoch = datetime(2026, 11, 27, tzinfo=timezone.utc)

    def lower(value, problem):
        if isinstance(value, datetime):
            if value.tzinfo is not timezone.utc:
                raise ValueError("the booking example requires UTC timestamps")
            value = value - epoch
        if isinstance(value, timedelta):
            if value.microseconds:
                raise ValueError("the booking example uses whole seconds")
            return value // timedelta(seconds=1)
        return solver.evaluate(value, problem)

    @solver.handles(Column)
    def column(node, problem):
        if node.table is Window:
            return lower(node.eval({Window: problem.window}), problem)
        return problem.variables[node]

    @solver.handles(Add)
    def add(node, problem):
        return lower(node.left, problem) + lower(node.right, problem)

    @solver.handles(Subtract)
    def subtract(node, problem):
        return lower(node.left, problem) - lower(node.right, problem)

    @solver.handles(Eq)
    def equal(node, problem):
        problem.model.add(lower(node.left, problem) == lower(node.right, problem))

    @solver.handles(InRange)
    def range_(node, problem):
        value = lower(node.col, problem)
        if node.lo is not None:
            limit = lower(node.lo, problem)
            problem.model.add(value >= limit if node.lo_inc else value > limit)
        if node.hi is not None:
            limit = lower(node.hi, problem)
            problem.model.add(value <= limit if node.hi_inc else value < limit)

    @solver.handles(And)
    def both(node, problem):
        solver.evaluate(node.left, problem)
        solver.evaluate(node.right, problem)

    def earliest(window):
        model = cp.CpModel()
        start = model.new_int_var(0, 86_400, "start")
        end = model.new_int_var(0, 86_400, "end")
        solver.evaluate(rule, Problem(model, window, {Slot.start: start, Slot.end: end}))
        model.minimize(start)
        backend = cp.CpSolver()
        status = backend.solve(model)
        if status == cp.INFEASIBLE:
            return None
        assert status == cp.OPTIMAL
        return Slot(
            epoch + timedelta(seconds=backend.value(start)),
            epoch + timedelta(seconds=backend.value(end)),
        )

    day = [epoch + timedelta(minutes=30 * step) for step in range(49)]
    duration = timedelta(minutes=90)
    for window, expected in [
        (Window(day[16], day[30], duration), (day[16], day[19])),
        (Window(day[18], day[20], duration), None),
        (Window(day[16], day[30], timedelta(minutes=15)), None),
    ]:
        result = earliest(window)
        assert (None if result is None else (result.start, result.end)) == expected
        candidates = [
            (start, start + window.duration)
            for start in day
            if rule.eval({Slot: Slot(start, start + window.duration), Window: window})
        ]
        assert (min(candidates) if candidates else None) == expected


def test_query_ordered_index_handles_row_dependent_arithmetic_bounds():
    schema = Schema()

    class Slot(schema.Table):
        start: datetime
        end: datetime

    start = datetime(2026, 11, 27, tzinfo=timezone.utc)
    hour = timedelta(hours=1)
    matching = Slot(start, start + hour)
    other = Slot(start, start + 2 * hour)
    schema.add(matching)
    schema.add(other)
    schema.ordered_index(Slot.end)
    assert list(schema.all(Slot).filter(Slot.end == Slot.start + hour)) == [matching]
    assert list(schema.all(Slot).filter(Slot.end <= Slot.start + hour)) == [matching]


def test_relational_fake_and_sqlalchemy_mirror_share_a_predicate():
    sql = pytest.importorskip("sqlalchemy")
    from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

    from relativity.schema.sqlalchemy import mirror

    class Base(DeclarativeBase):
        pass

    class StoredParcel(Base):
        __tablename__ = "parcel"
        id: Mapped[int] = mapped_column(primary_key=True)
        shelf: Mapped[str]
        pieces: Mapped[int]

    schema = Schema()

    class Parcel(schema.Table):
        shelf: str
        pieces: int

    schema.index(Parcel.shelf)
    rule = (Parcel.shelf == "east") & (Parcel.pieces >= 2)
    records = [("east", 2), ("east", 1), ("west", 5)]
    for shelf, pieces in records:
        schema.add(Parcel(shelf, pieces))
    local = list(schema.all(Parcel).filter(rule))
    assert [(row.shelf, row.pieces) for row in local] == [("east", 2)]

    binding = mirror(StoredParcel, fields=Parcel)
    reflected = mirror(StoredParcel)
    assert reflected.fields.pieces.value_type is int
    engine = sql.create_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            session.add_all([StoredParcel(shelf=shelf, pieces=pieces) for shelf, pieces in records])
            fetched = session.scalars(sql.select(StoredParcel).where(binding.predicate(rule))).all()
            assert [(row.shelf, row.pieces) for row in fetched] == [("east", 2)]
            assert rule.eval({Parcel: fetched[0]})
            assert reflected.predicate(reflected.fields.pieces >= 2).compare(StoredParcel.pieces >= 2)

            @dataclass(frozen=True)
            class ExistsInDatabase(Expr):
                predicate: Expr

            check = Evaluator[bool]()
            queries = []

            @check.handles(Or)
            def either(node, operator):
                return check.evaluate(node.left, operator) or check.evaluate(node.right, operator)

            @check.handles(ExistsInDatabase)
            def exists(node, _operator):
                queries.append(node.predicate)
                query = sql.select(StoredParcel).where(binding.predicate(node.predicate))
                return session.scalar(sql.select(query.exists()))

            @dataclass(frozen=True)
            class IsOperator(Expr):
                pass

            @check.handles(IsOperator)
            def is_operator(_node, operator):
                return operator

            mixed = IsOperator() | ExistsInDatabase(rule)
            assert check.evaluate(mixed, True)
            assert queries == []
            assert check.evaluate(mixed, False)
            assert queries[0] is rule and len(queries) == 1
            with pytest.raises(TypeError, match="unsupported expression"):
                binding.predicate(mixed)
    finally:
        engine.dispose()

    matched = local[0]
    matched.pieces = 1
    assert list(schema.all(Parcel).filter(rule)) == []
