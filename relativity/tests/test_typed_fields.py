from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from relativity.schema import Add, Column, InRange, Mapped, Model, Order, Subtract, field
from relativity.schema.cloud_logging import render_filter

if TYPE_CHECKING:
    from typing_extensions import assert_type


class SearchRecord(Model):
    timestamp: Mapped[datetime]
    request_id: Mapped[str] = field(default="unknown")


def test_typed_fields_share_the_existing_expression_nodes() -> None:
    start = datetime(2026, 11, 27, tzinfo=timezone.utc)
    record = SearchRecord(timestamp=start)
    predicate = SearchRecord.timestamp >= start

    if TYPE_CHECKING:
        assert_type(SearchRecord.timestamp, Column[datetime])
        assert_type(record.timestamp, datetime)
        assert_type(record.request_id, str)
        assert_type(predicate, InRange)
        assert_type(SearchRecord.timestamp.asc(), Order[datetime])
        assert_type(predicate.eval({SearchRecord: record}), bool)
        SearchRecord.timestamp >= "yesterday"  # type: ignore[operator]
        SearchRecord(timestamp="yesterday")  # type: ignore[arg-type]

    assert SearchRecord.timestamp.value_type is datetime
    assert record.request_id == "unknown"
    assert predicate.eval({SearchRecord: record})
    assert render_filter(predicate, {SearchRecord.timestamp: "timestamp"}) == (
        'timestamp >= "2026-11-27T00:00:00Z"'
    )


def test_mapped_subclass_redeclares_a_required_field_and_inherits_defaults() -> None:
    class ExtendedRecord(SearchRecord):
        timestamp: Mapped[datetime]
        source: Mapped[str] = field(default="test")

    start = datetime(2026, 11, 27, tzinfo=timezone.utc)
    record = ExtendedRecord(timestamp=start)
    assert record.timestamp == start
    assert record.request_id == "unknown"
    assert record.source == "test"
    assert ExtendedRecord.timestamp.table is ExtendedRecord


class Timing(Model):
    start: Mapped[datetime]
    duration: Mapped[timedelta]


def test_datetime_arithmetic_retains_result_types() -> None:
    start = datetime(2026, 11, 27, tzinfo=timezone.utc)
    duration = timedelta(minutes=90)
    end = Timing.start + Timing.duration
    elapsed = end - Timing.start
    previous_start = Timing.start - timedelta(minutes=30)
    env: dict[type[object], object] = {Timing: Timing(start, duration)}

    if TYPE_CHECKING:
        assert_type(end, Add[datetime])
        assert_type(elapsed, Subtract[timedelta])
        assert_type(previous_start, Subtract[datetime])
        assert_type(elapsed >= timedelta(minutes=30), InRange)
        Timing.start + Timing.start  # type: ignore[operator]
        elapsed >= start  # type: ignore[operator]

    assert end.eval(env) == start + duration
    assert elapsed.eval(env) == duration
    assert previous_start.eval(env) == start - timedelta(minutes=30)
    assert (elapsed >= timedelta(minutes=30)).eval(env)
