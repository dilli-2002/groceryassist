from concurrent.futures import ThreadPoolExecutor

from groceryassist.limits import Limiter


def test_limit_is_for_each_person_and_wears_off() -> None:
    now = 100.0
    limiter = Limiter(2, 60, lambda: now)
    assert limiter.wait("a") == 0
    now = 130
    assert limiter.wait("a") == 0
    assert limiter.wait("a") == 30  # until the first use is a minute old
    assert limiter.wait("b") == 0
    now = 159.5
    assert limiter.wait("a") == 1  # never 0 while stopped
    now = 160
    assert limiter.wait("a") == 0
    assert limiter.wait("a") == 30


def test_uses_at_the_same_time_are_all_counted() -> None:
    limiter = Limiter(50, 60)
    with ThreadPoolExecutor(8) as pool:
        waits = list(pool.map(limiter.wait, ["a"] * 200))
    assert waits.count(0) == 50


def test_forgets_people_who_left() -> None:
    now = 0.0
    limiter = Limiter(1, 60, lambda: now, most_people=3)
    for person in "abc":
        limiter.wait(person)
    now = 30
    limiter.wait("d")
    assert limiter.wait("a") > 0  # still stopped
    now = 70
    limiter.wait("e")
    assert set(limiter.uses) == {"d", "e"}
