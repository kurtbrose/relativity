Expression adapter experiments
==============================

A Relativity expression describes an operation over named fields or other
expressions. An evaluator decides how to perform that operation. A field can
belong to an annotated model with no storage, a live Relativity table, or a
model mirrored from SQLAlchemy.

Four examples
-------------

* **Log search.** A timestamp window and request identifier form one predicate.
  Python evaluates it over native records. A Cloud Logging evaluator renders
  the same tree using explicitly mapped field paths.
* **Booking.** Each spot supplies a window and duration as inputs. Start and
  end are unknown UTC datetimes. Both executors consume the same search grid,
  rule, ordering, and grouping, then return the highest-ranked booking per
  garage. CP-SAT uses whole-second integer arithmetic. Python evaluates the
  predicate with native datetime and duration values.
* **Authorization.** A model-field test composes with a custom role check.
  The authorization evaluator short-circuits and shares a lazy role lookup
  across branches. A denial retains the last attempted branch's reason.
  Unexpected loader failures propagate.
* **Relational fake.** One predicate finds parcel records in a Relativity
  schema and in an in-memory SQLite database through SQLAlchemy. The mirror
  can reflect scalar fields or map an existing Relativity declaration by
  name. A composed local check can explicitly delegate an existence test to
  SQL, and the test verifies that an earlier successful branch avoids the
  database call.

The examples use invented records, small domains, and local execution.
From the repository root, install the optional test dependencies and run them
with::

    pip install -e ".[sqlalchemy,ortools]" pytest
    python -m pytest relativity/tests/test_adapter_examples.py relativity/tests/test_cloud_logging.py

Choosing an extension point
---------------------------

``Model`` supplies named fields and declared types. A binding says where those
fields come from. A Python evaluator can read a record. A SQL evaluator can
look up a mapped attribute. A solver evaluator can read a bound input or
return a native decision variable. The field itself carries no choice of
execution engine.

Declare a field as ``Mapped[T]`` when a type checker needs to distinguish
class access from instance access::

    from datetime import datetime

    from relativity.schema import Mapped, Model, field

    class LogRecord(Model):
        timestamp: Mapped[datetime]
        request_id: Mapped[str] = field(default="unknown")

``LogRecord.timestamp`` is a ``Column[datetime]``. On an instance,
``record.timestamp`` is a ``datetime``. A timestamp ordering comparison
requires a datetime operand or another timestamp column and produces a
boolean expression. Python equality accepts a broad operand type.
The annotation supplies this access contract. Use the optional declaration
helper when configuring a default. Both paths install the same runtime
column descriptor.

``Evaluator`` lets an adapter register handlers for the node types it
supports. It passes the execution context through to handlers. A handler
chooses which children to evaluate, which context to give them, and whether
to delegate a subtree. Unhandled expression nodes raise an error. Ordinary
literal values pass through. For example, an authorization evaluator can own
the Boolean operators and call the SQL adapter only when it encounters an
existence-check node. Its lazy loaders belong to the request context, so two
checks can share a lookup without turning it into a global cache.

How much boilerplate moved
---------------------------

All four paths reuse the expression nodes and operator definitions.
The model layer also supplies the class-field versus instance-value
descriptor behavior. The authorization example declares one domain-specific
role node and keeps its exception and lookup semantics in its evaluator.
The booking example supplies inputs, decision domains, and typed expressions in
one query. Relativity owns the fluent builder, global ranking, and grouping.
The backend owns how to find a feasible assignment for each input. The
SQLAlchemy example reflects field metadata and reuses the ORM's existing query
and object lifecycle.

The shared dispatcher is 36 physical lines. Moving the existing Cloud
Logging renderer onto it grew that adapter from 64 to 84 lines. That is a cost
of separating its handlers, so the experiment has demonstrated reuse but
has yet to demonstrate a net reduction for logging. Measure that against
feature-equivalent adapters, including any typed descriptors, operator
methods, and expression containers those adapters would otherwise need.

The live store, Python enumerator, and CP-SAT adapter execute the shared
query. CP-SAT covers basic linear constraints over integers, whole-second UTC
datetimes, and whole-second durations. The booking example uses prebuilt
availability inputs and application-defined booking rules. Calendar loading
and recurrence planning belong to the calling application.

The SQLAlchemy mirror currently translates scalar predicates for a caller's
SQLAlchemy statement. The logging adapter renders filters over present scalar
fields. Both consume expressions. The caller still owns query execution and
result handling for those backends. The authorization evaluator remains an
example. It owns permission-specific short-circuiting, denial reasons, and
request-local caching. Its subtree delegation is explicit.

Running a query
---------------

The same fluent API also builds a live query. With no explicit projection,
iteration returns the original row objects. With a projection, query results
provide typed access through ``value(column)``::

    rows = (
        schema.all(Parcel)
        .where(Parcel.pieces >= 2)
        .order_by(Parcel.pieces.desc())
        .group_by(Parcel.shelf)
        .select(Parcel.shelf, Parcel.name)
    )
    names = [row.value(Parcel.name) for row in rows]

Install the solver dependency with ``pip install "relativity[ortools]"``, or use
the editable-install command above when working from a checkout. The booking
example gives either executor the same request::

    from datetime import timedelta

    from relativity.schema import Domain, Query, solve_python
    from relativity.schema.ortools import solve as solve_ortools

    grid = Domain(earliest, latest, step=timedelta(minutes=30))
    query = (
        Query(inputs=opportunities, unknowns={Slot.start: grid, Slot.end: grid})
        .where(rule)
        .order_by(Spot.priority.desc(), Slot.start.asc(), Slot.end.desc())
        .group_by(Spot.garage)
        .select(Spot.name, Slot.start, Slot.end)
    )
    bookings = solve_ortools(query)  # Or solve_python(query).

An unknown takes precedence over a bound input field. The domain starts at
its lower bound and advances by the specified step up to its inclusive upper
bound. Python enumerates small grids. CP-SAT encodes a stepped domain as a
linear constraint and optimizes the unknown-dependent order terms
lexicographically. Both executors apply the complete ordering to the solved
rows. Group keys use bound inputs, and the first ranked row for each group
is returned. Infeasible inputs produce no row. An exact tie between input
rows preserves their original order. Within one input, either executor may
return any assignment that ties on all ordering terms.
