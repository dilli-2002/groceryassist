from groceryassist.memory import Memory


def test_forgets_after_a_while() -> None:
    now = 0.0
    memory: Memory[str] = Memory(seconds=60, clock=lambda: now)
    memory.add("a", "one")
    now = 59
    assert memory.get("a") == "one"
    now = 60
    assert memory.get("a") is None
    assert not memory.results


def test_drops_what_was_not_used_for_longest() -> None:
    memory: Memory[int] = Memory(seconds=60, most=2)
    memory.add("a", 1)
    memory.add("b", 2)
    memory.get("a")
    memory.add("c", 3)
    assert [memory.get(key) for key in "abc"] == [1, None, 3]
