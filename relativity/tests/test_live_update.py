import pytest

from relativity.schema import Schema


def test_bulk_update_preserves_live_rows_and_updates_indexes():
    schema = Schema()

    class Item(schema.Table):
        name: str
        active: bool

    schema.ordered_index(Item.name, unique=True)
    schema.index(Item.active)
    first = Item("a", False)
    second = Item("b", False)
    schema.add(first)
    schema.add(second)
    ref = schema.ref(first)

    with pytest.raises(KeyError, match="non-unique"):
        first.name = "b"
    assert first.name == "a"
    assert list(schema.all(Item).filter(Item.name == "a")) == [first]

    first.name = "c"
    assert schema.get(ref) is first
    assert list(schema.all(Item).filter(Item.name == "a")) == []
    assert list(schema.all(Item).filter(Item.name == "c")) == [first]

    first.name = "a"

    assert schema.update({first: {"name": "b"}, second: {"name": "a"}}) == 2
    assert schema.get(ref) is first
    assert list(schema.all(Item).filter(Item.name == "b")) == [first]
    assert schema.all(Item).filter(Item.active == False).update(active=True) == 2
    assert first.active and second.active
    assert list(schema.all(Item).filter(Item.active == False)) == []
    schema.verify()


def test_bulk_update_rejects_entire_batch_on_constraint_failure():
    schema = Schema()

    class Item(schema.Table):
        name: str
        active: bool

    class Link(schema.Table):
        item: "Item"

    schema.index(Item.name, unique=True, where=Item.active == True)
    first = Item("a", True)
    second = Item("a", False)
    schema.add(first)
    schema.add(second)
    link = Link(first)
    schema.add(link)

    with pytest.raises(KeyError, match="non-unique"):
        schema.update({first: {"name": "b"}, second: {"name": "b", "active": True}})
    with pytest.raises(KeyError, match="invalid reference"):
        schema.update({first: {"name": "b"}, link: {"item": Item("unattached", True)}})

    assert (first.name, second.name, second.active) == ("a", "a", False)
    assert link.item is first
    schema.verify()


def test_transaction_stages_edits_and_swaps_unique_values():
    schema = Schema()

    class Item(schema.Table):
        name: str

    schema.index(Item.name, unique=True)
    first = Item("a")
    second = Item("b")
    schema.add(first)
    schema.add(second)

    with schema.transaction() as tr:
        editor = tr.edit(first)
        editor.name = "b"
        tr.edit(second).name = "a"
        assert tr.edit(first).name == "b"
        assert (first.name, second.name) == ("a", "b")

    assert (first.name, second.name) == ("b", "a")
    assert list(schema.all(Item).filter(Item.name == "b")) == [first]
    with pytest.raises(RuntimeError, match="transaction is closed"):
        editor.name = "c"

    with pytest.raises(KeyError, match="non-unique"):
        with schema.transaction() as tr:
            tr.edit(first).name = "a"
    with pytest.raises(ValueError, match="cancel"):
        with schema.transaction() as tr:
            tr.edit(first).name = "c"
            raise ValueError("cancel")

    assert (first.name, second.name) == ("b", "a")
    schema.verify()


def test_transaction_checks_reciprocal_partners_before_editing_live_rows():
    schema = Schema()

    class Person(schema.Table):
        name: str
        partner: "Person | None" = None

    first = Person("first")
    second = Person("second")
    third = Person("third")
    for person in (first, second, third):
        schema.add(person)
    partner_index = schema.index(Person.partner)

    points_back = Person.partner.follow(Person.partner) == Person
    partner_rule = (Person.partner == None) | points_back
    schema.check_updates(Person, partner_rule, message="partners must point to each other")

    with pytest.raises(ValueError, match="partners must point to each other"):
        first.partner = second
    assert first.partner is second.partner is None

    with schema.transaction() as tr:
        tr.edit(first).partner = second
        tr.edit(second).partner = first
        assert first.partner is second.partner is None
    assert first.partner is second
    assert second.partner is first
    assert list(schema.all(Person).filter(partner_rule)) == [first, second, third]
    assert list(schema.all(Person).filter(points_back)) == [first, second]
    same_partner = Person.partner == Person.partner.follow(Person.partner)
    assert list(schema.all(Person).filter(same_partner)) == [third]

    with pytest.raises(ValueError, match="partners must point to each other"):
        with schema.transaction() as tr:
            tr.edit(first).partner = third
            tr.edit(third).partner = first
    assert first.partner is second
    assert second.partner is first
    assert third.partner is None

    with pytest.raises(KeyError, match="invalid reference"):
        third.partner = Person("unattached")

    candidates = {
        "one-sided": {first: {"partner": third}},
        "leaves old partner": {first: {"partner": third}, third: {"partner": first}},
        "complete re-pair": {
            first: {"partner": third},
            third: {"partner": first},
            second: {"partner": None},
        },
        "unpair both": {first: {"partner": None}, second: {"partner": None}},
    }
    valid = []
    original_index = partner_index.data
    for name, edits in candidates.items():
        try:
            schema.validate_update(edits)
        except ValueError as error:
            assert str(error) == "partners must point to each other"
        else:
            valid.append(name)
        assert first.partner is second
        assert second.partner is first
        assert third.partner is None
        assert partner_index.data is original_index

    assert valid == ["complete re-pair", "unpair both"]
    schema.update(candidates[valid[0]])

    assert first.partner is third
    assert third.partner is first
    assert second.partner is None
