from collections.abc import Callable

import pytest

from relativity.schema import Domain, Field, Model, Result, Query, solve_python


class Batch(Model):
    count: Field[int] = Field()
    label: Field[str] = Field()
    reserve: Field[int] = Field(default=0)


def test_python_solves_on_the_declared_grid_and_projects_bound_fields():
    batch = Batch(0, "sample")
    request = (
        Query(
            inputs=[{Batch: batch}],
            unknowns={Batch.count: Domain(1, 8, step=3), Batch.reserve: Domain(0, 5)},
        )
        .where(Batch.count >= 2, Batch.reserve <= Batch.count)
        .order_by(Batch.count.asc(), Batch.reserve.desc())
        .select(Batch.count, Batch.reserve, Batch.label)
    )
    executors: list[Callable[[Query], list[Result]]] = [solve_python]
    try:
        from relativity.schema.ortools import solve
    except ModuleNotFoundError as error:
        if error.name != "ortools":
            raise
    else:
        executors.append(solve)
    for execute in executors:
        result, = execute(request)
        assert result.value(Batch.count) == 4
        assert result.value(Batch.reserve) == 4
        assert result.value(Batch.label) == "sample"
    assert batch.count == 0


def test_python_checks_the_search_size_before_enumerating():
    request = Query(unknowns={Batch.count: Domain(0, 100_000)}).where(Batch.count >= 0)
    with pytest.raises(ValueError, match="too large"):
        solve_python(request)


def test_groups_must_come_from_bound_fields():
    request = Query(unknowns={Batch.count: Domain(0, 2)}).group_by(Batch.count)
    with pytest.raises(ValueError, match="bound inputs"):
        solve_python(request)
