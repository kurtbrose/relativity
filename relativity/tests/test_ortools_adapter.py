from datetime import datetime, timedelta, timezone

import pytest

from relativity.schema import Field, Model

pytest.importorskip("ortools.sat.python.cp_model")
from relativity.schema.ortools import CpSatProblem


class Job(Model):
    start: Field[datetime] = Field()
    duration: Field[timedelta] = Field()


def test_solving_for_a_duration_returns_its_native_type():
    start = datetime(2026, 11, 27, tzinfo=timezone.utc)
    deadline = start + timedelta(minutes=5)
    problem = CpSatProblem(inputs={Job: Job(start, timedelta())})
    problem.variable(Job.duration, timedelta(), timedelta(hours=1))
    problem.require(Job.start + Job.duration >= deadline)
    problem.minimize(Job.duration)
    solution = problem.solve()
    assert solution is not None
    assert solution.value(Job.duration) == timedelta(minutes=5)


def test_unsupported_predicate_does_not_install_a_partial_batch():
    class Choice(Model):
        count: Field[int] = Field()

    problem = CpSatProblem()
    problem.variable(Choice.count, 0, 5)
    with pytest.raises(TypeError, match="unsupported expression: Or"):
        problem.require((Choice.count >= 3) & ((Choice.count == 3) | (Choice.count == 4)))
    problem.minimize(Choice.count)
    solution = problem.solve()
    assert solution is not None
    assert solution.value(Choice.count) == 0


def test_temporal_lowering_rejects_mixed_types_and_inexact_values():
    start = datetime(2026, 11, 27, tzinfo=timezone.utc)
    problem = CpSatProblem()
    with pytest.raises(ValueError, match="timezone.utc"):
        problem.variable(Job.start, start.replace(tzinfo=None), start)
    with pytest.raises(ValueError, match="whole seconds"):
        problem.variable(Job.duration, timedelta(), timedelta(microseconds=1))

    problem.variable(Job.start, start, start + timedelta(hours=1))
    with pytest.raises(TypeError, match="same type"):
        problem.require(Job.start == timedelta())
    with pytest.raises(ValueError, match="unbound CP-SAT column"):
        problem.minimize(Job.duration)
