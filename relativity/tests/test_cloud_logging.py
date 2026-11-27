from datetime import datetime, timedelta, timezone

import pytest

from relativity.schema import Field, Model
from relativity.schema.cloud_logging import render_filter


def test_one_log_predicate_filters_native_rows_and_renders_for_cloud_logging():
    class RequestLog(Model):
        timestamp: Field[datetime] = Field()
        request_id: Field[str] = Field()

    start = datetime(2026, 11, 26, 12, tzinfo=timezone(timedelta(hours=-8)))
    end = start + timedelta(minutes=15)
    request_id = 'req."123"'
    predicate = (
        (RequestLog.timestamp >= start)
        & (RequestLog.timestamp < end)
        & (RequestLog.request_id == request_id)
    )
    assert RequestLog.timestamp.value_type is datetime
    assert RequestLog.request_id.value_type is str

    target = RequestLog(start, request_id)
    records = [
        target,
        RequestLog(start, request_id.upper()),
        RequestLog(start - timedelta(seconds=1), request_id),
        RequestLog(end, request_id),
    ]
    assert [row for row in records if predicate.eval({RequestLog: row})] == [target]
    assert render_filter(
        predicate,
        {RequestLog.timestamp: "timestamp", RequestLog.request_id: "jsonPayload.request_id"},
    ) == (
        '((timestamp >= "2026-11-26T20:00:00Z" AND timestamp < "2026-11-26T20:15:00Z")'
        r' AND jsonPayload.request_id =~ "^req\\.\"123\"$")'
    )


def test_cloud_logging_rejects_unmapped_paths_and_unsupported_operands():
    class RequestLog(Model):
        timestamp: datetime
        request_id: str = "default"

    assert RequestLog(datetime(2026, 11, 26, tzinfo=timezone.utc)).request_id == "default"
    with pytest.raises(KeyError):
        render_filter(RequestLog.request_id == "abc", {})
    with pytest.raises(ValueError, match="field path"):
        render_filter(RequestLog.request_id == "abc", {RequestLog.request_id: "x OR y"})
    with pytest.raises(ValueError, match="timezone"):
        render_filter(
            RequestLog.timestamp >= datetime(2026, 11, 26), {RequestLog.timestamp: "timestamp"}
        )
    with pytest.raises(TypeError, match="datetime"):
        render_filter(
            RequestLog.timestamp == RequestLog.request_id, {RequestLog.timestamp: "timestamp"}
        )
