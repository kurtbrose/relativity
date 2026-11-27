"""Anonymized examples for the expression extension seam."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import cached_property

import pytest

from relativity.schema import (
    And, Domain, Eq, Evaluator, Expr, Field, Model, Not, Or, Query, Result, Schema, solve_python,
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
    pytest.importorskip("ortools.sat.python.cp_model")
    from relativity.schema.ortools import solve as solve_ortools

    class Slot(Model):
        start: Field[datetime] = Field()
        end: Field[datetime] = Field()

    class Window(Model):
        start: Field[datetime] = Field()
        end: Field[datetime] = Field()
        duration: Field[timedelta] = Field()

    class Spot(Model):
        name: Field[str] = Field()
        garage: Field[str] = Field()
        priority: Field[int] = Field()

    rule = (
        (Slot.start >= Window.start)
        & (Slot.end <= Window.end)
        & (Slot.end == Slot.start + Window.duration)
        & (Slot.end - Slot.start >= timedelta(minutes=30))
    )
    epoch = datetime(2026, 11, 27, tzinfo=timezone.utc)
    day = [epoch + timedelta(minutes=30 * step) for step in range(49)]
    duration = timedelta(minutes=90)
    grid = Domain(day[0], day[-1], step=timedelta(minutes=30))
    inputs = [
        {Spot: Spot("low priority", "east", 1), Window: Window(day[16], day[30], duration)},
        {Spot: Spot("east winner", "east", 2),
         Window: Window(day[16] + timedelta(minutes=1), day[30], duration)},
        {Spot: Spot("later opening", "east", 2), Window: Window(day[18], day[30], duration)},
        {Spot: Spot("west winner", "west", 2), Window: Window(day[16], day[30], duration)},
        {Spot: Spot("infeasible", "east", 3), Window: Window(day[18], day[20], duration)},
        {Spot: Spot("too short", "west", 3), Window: Window(day[16], day[30], timedelta(minutes=15))},
    ]
    query = (
        Query(inputs=inputs, unknowns={Slot.start: grid, Slot.end: grid})
        .where(rule)
        .order_by(Spot.priority.desc(), Slot.start.asc(), Slot.end.desc())
        .group_by(Spot.garage)
        .select(Spot.name, Slot.start, Slot.end)
    )

    expected = [("west winner", day[16], day[19]), ("east winner", day[17], day[20])]
    for execute in (solve_python, solve_ortools):
        result = execute(query)
        assert [(row.value(Spot.name), row.value(Slot.start), row.value(Slot.end))
                for row in result] == expected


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
    assert list(schema.all(Slot).where(Slot.end == Slot.start + hour)) == [matching]
    assert list(schema.all(Slot).where(Slot.end <= Slot.start + hour)) == [matching]


def test_live_fetches_and_solve_inputs_use_the_same_fluent_query():
    schema = Schema()

    class Parcel(schema.Table):
        name: str
        shelf: str
        pieces: int

    rows = [
        Parcel("east first", "east", 3),
        Parcel("east tied", "east", 3),
        Parcel("rejected", "north", 1),
        Parcel("west first", "west", 5),
        Parcel("west lower", "west", 2),
    ]
    for row in rows:
        schema.add(row)
    schema.index(Parcel.shelf)

    def grouped(query: Query[object]) -> Query[Result]:
        return (
            query.where(Parcel.pieces >= 2)
            .order_by(Parcel.pieces.desc())
            .group_by(Parcel.shelf)
            .select(Parcel.shelf, Parcel.name)
        )

    live = grouped(schema.all(Parcel))
    bound = grouped(Query(inputs=[{Parcel: row} for row in rows]))
    assert list(live) == solve_python(bound)
    assert [row.value(Parcel.name) for row in solve_python(bound)] == [
        "west first", "east first"
    ]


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
    local = list(schema.all(Parcel).where(rule))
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
    assert list(schema.all(Parcel).where(rule)) == []
