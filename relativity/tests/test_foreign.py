from relativity.schema import Schema, Ref
import pytest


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
        schema.all(Student, Course, Enrollment).filter(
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
        schema.all(Student, Course, Enrollment).filter(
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
