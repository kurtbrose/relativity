from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Callable, TypeVar, cast

import pytest

from relativity.schema import Column, Query

if TYPE_CHECKING:
    from typing_extensions import assert_type

sql = pytest.importorskip("sqlalchemy")
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from relativity.schema.sqlalchemy import mirror


class Base(DeclarativeBase):
    pass


class Account(Base):
    __tablename__ = "account"
    id: Mapped[int] = mapped_column(primary_key=True)


class Reservation(Base):
    __tablename__ = "reservation"
    id: Mapped[int] = mapped_column(primary_key=True)
    renter_id: Mapped[int]
    host_id: Mapped[int]
    guest_id: Mapped[int | None]


def test_permission_scans_only_the_request_objects_without_issuing_sql():
    actor = Account(id=10)
    unrelated = Reservation(id=1, renter_id=20, host_id=21)
    guest = Reservation(id=2, renter_id=30, host_id=31, guest_id=10)
    host = Reservation(id=3, renter_id=40, host_id=10)
    renter = Reservation(id=4, renter_id=10, host_id=41)
    accounts, reservations = mirror(Account), mirror(Reservation)
    who = accounts.column(Account.id)
    renter_id = reservations.column(Reservation.renter_id)
    host_id = reservations.column(Reservation.host_id)
    guest_id = reservations.column(Reservation.guest_id)
    reservation_id = reservations.column(Reservation.id)
    is_party = (renter_id == who) | (host_id == who) | (guest_id == who)
    assert guest_id.value_type == int | None
    if TYPE_CHECKING:
        assert_type(guest_id, Column[int | None])

    statements: list[str] = []
    engine = sql.create_engine("sqlite://")
    sql.event.listen(
        engine, "before_cursor_execute",
        lambda _conn, _cursor, statement, *_: statements.append(statement),
    )
    try:
        Base.metadata.create_all(engine)
        with Session(engine, expire_on_commit=False) as session:
            session.add_all([actor, unrelated, guest, host, renter])
            session.commit()
            statements.clear()

            def parties(*targets: Reservation) -> Query[tuple[Reservation, Account]]:
                return Query.from_rows(
                    reservations.source(targets), accounts.source([actor])
                ).where(is_party)

            assert list(parties()) == []
            assert list(parties(unrelated)) == []
            rows = list(parties(guest, host, renter, unrelated))
            assert rows == [(guest, actor), (host, actor), (renter, actor)]
            assert rows[0][0] is guest

            ids = parties(guest, host, renter).order_by(reservation_id.desc()).select(reservation_id)
            assert [row.value(reservation_id) for row in ids] == [4, 3, 2]
            assert statements == []
    finally:
        engine.dispose()


def test_row_source_keeps_original_objects_and_checks_model_type():
    source = mirror(Reservation)
    reservation = Reservation(id=1, renter_id=20, host_id=21)
    query = Query.from_rows(source.source([reservation])).where(
        source.column(Reservation.renter_id) == 10
    )
    if TYPE_CHECKING:
        assert_type(query, Query[Reservation])
    assert list(query) == []

    reservation.renter_id = 10
    assert next(iter(query)) is reservation
    with pytest.raises(TypeError, match="one live table"):
        query.update(renter_id=11)
    with pytest.raises(TypeError, match="expected instances of Reservation"):
        source.source([Account(id=10)])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="outside this mirror"):
        source.column(Account.id)


T = TypeVar("T")


class _Targets:
    def __init__(self, rows: tuple[object, ...]):
        self.rows: dict[type, object] = {}
        for row in rows:
            if type(row) in self.rows:
                raise ValueError("duplicate target")
            self.rows[type(row)] = row

    def get(self, model: type[T]) -> T:
        if model not in self.rows:
            raise ValueError("missing target")
        return cast(T, self.rows[model])


def _party_using_bag(actor: Account, targets: tuple[object, ...]) -> bool:
    reservation = _Targets(targets).get(Reservation)
    return actor.id in (reservation.renter_id, reservation.host_id, reservation.guest_id)


def _party_query():
    accounts, reservations = mirror(Account), mirror(Reservation)
    actor_id = accounts.column(Account.id)
    renter = reservations.column(Reservation.renter_id)
    host = reservations.column(Reservation.host_id)
    guest = reservations.column(Reservation.guest_id)
    rule = (renter == actor_id) | (host == actor_id) | (guest == actor_id)

    def matches(actor: Account, targets: tuple[object, ...]) -> bool:
        rows = tuple(row for row in targets if type(row) is Reservation)
        if len(rows) != 1:
            raise ValueError("duplicate target" if rows else "missing target")
        query = Query.from_rows(reservations.source(rows), accounts.source([actor]))
        return next(iter(query.where(rule)), None) is not None

    return matches


_party_using_query = _party_query()


@dataclass
class _Request:
    actor: Account
    targets: tuple[object, ...]
    operator: bool
    load_admin_membership: Callable[[], bool]

    @cached_property
    def admin_membership(self) -> bool:
        return self.load_admin_membership()


def _authorize(
    request: _Request, is_party: Callable[[Account, tuple[object, ...]], bool]
) -> None:
    if request.operator or is_party(request.actor, request.targets) or request.admin_membership:
        return
    raise PermissionError("Only a party or admin may view the reservation")


@pytest.mark.parametrize("is_party", [_party_using_bag, _party_using_query], ids=["bag", "query"])
def test_auth_boilerplate_comparison_preserves_decisions_and_lookup_cost(is_party):
    actor = Account(id=10)
    party = Reservation(id=1, renter_id=20, host_id=21, guest_id=10)
    unrelated = Reservation(id=2, renter_id=20, host_id=21)
    calls = []

    def load_admin():
        calls.append("membership")
        return True

    _authorize(_Request(actor, (unrelated,), True, load_admin), is_party)
    _authorize(_Request(actor, (party,), False, load_admin), is_party)
    assert calls == []

    request = _Request(actor, (unrelated,), False, load_admin)
    _authorize(request, is_party)
    _authorize(request, is_party)
    assert calls == ["membership"]

    with pytest.raises(PermissionError, match="Only a party or admin"):
        _authorize(_Request(actor, (unrelated,), False, lambda: False), is_party)
    for targets, message in [((), "missing target"), ((party, unrelated), "duplicate target")]:
        with pytest.raises(ValueError, match=message):
            _authorize(_Request(actor, targets, False, load_admin), is_party)
    assert calls == ["membership"]
