from collections.abc import Callable

import pytest

from relativity.schema import Domain, Field, Model, Solution, SolveRequest, solve_python


class Batch(Model):
    count: Field[int] = Field()
    label: Field[str] = Field()


def test_python_solves_on_the_declared_grid_and_projects_bound_fields():
    batch = Batch(0, "sample")
    request = SolveRequest(
        inputs={Batch: batch},
        unknowns={Batch.count: Domain(1, 8, step=3)},
        where=Batch.count >= 2,
        minimize=Batch.count,
        select=(Batch.count, Batch.label),
    )
    executors: list[Callable[[SolveRequest], Solution | None]] = [solve_python]
    try:
        from relativity.schema.ortools import solve
    except ModuleNotFoundError as error:
        if error.name != "ortools":
            raise
    else:
        executors.append(solve)
    for execute in executors:
        result = execute(request)
        assert result is not None
        assert result.value(Batch.count) == 4
        assert result.value(Batch.label) == "sample"
    assert batch.count == 0


def test_python_checks_the_search_size_before_enumerating():
    request = SolveRequest(
        inputs={},
        unknowns={Batch.count: Domain(0, 100_000)},
        where=Batch.count >= 0,
        select=(Batch.count,),
    )
    with pytest.raises(ValueError, match="too large"):
        solve_python(request)
