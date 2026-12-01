from relativity.schema import Mapped, Ref, Schema, field
import pytest


def test_mapped_forward_reference_uses_native_foreign_key_rules():
    schema = Schema()

    class Person(schema.Table):
        name: Mapped[str]
        partner: Mapped["Person | None"] = field(default=None)

    first = Person("first")
    second = Person("second")
    schema.add(first)
    schema.add(second)
    assert Person.partner.value_type == Person | None

    first.partner = second
    assert first.partner is second
    with pytest.raises(KeyError, match="invalid reference"):
        first.partner = Person("detached")
    with pytest.raises(KeyError, match="row is referenced"):
        schema.remove(second)


def test_foreign_keys_and_reverse_lookup():
    schema = Schema()

    class Student(schema.Table):
        name: str

    class Course(schema.Table):
        title: str

    class Enrollment(schema.Table):
        student: Ref[Student]
        course: Ref[Course]

    students = schema.index(Enrollment.student)
    schema.index(Enrollment.course)

    alice = Student("alice")
    math = Course("math")
    schema.add(alice)
    schema.add(math)

    enr = Enrollment(schema.ref(alice), schema.ref(math))
    schema.add(enr)
    assert enr.student is alice
    assert list(students.data[alice]) == [enr]

    res = list(
        schema.all(Student, Course, Enrollment).where(
            Student.name == "alice",
            Student == Enrollment.student,
            Course == Enrollment.course,
        )
    )
    assert res == [(alice, math, enr)]

    alice.name = "Alice"
    assert enr.student is alice
    assert enr.student.name == "Alice"

    res = list(
        schema.all(Student, Course, Enrollment).where(
            Student.name == "Alice",
            Student == Enrollment.student,
            Course == Enrollment.course,
        )
    )
    assert res == [(alice, math, enr)]

    with pytest.raises(KeyError):
        schema.remove(alice)

    schema.remove(enr)
    schema.remove(alice)
