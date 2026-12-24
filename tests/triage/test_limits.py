from ai_desk.triage.limits import LiveSlots, SlidingWindowLimiter


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_window_slides() -> None:
    clock = Clock()
    limiter = SlidingWindowLimiter(2, clock=clock)

    assert limiter.hit("a") is None
    clock.now += 30
    assert limiter.hit("a") is None
    clock.now += 10
    assert limiter.hit("a") == 20
    clock.now += 19.5
    assert limiter.hit("a") == 1
    clock.now += 0.5
    assert limiter.hit("a") is None
    # The second hit is still inside the window.
    assert limiter.hit("a") == 30


def test_keys_are_independent() -> None:
    limiter = SlidingWindowLimiter(1, clock=Clock())

    assert limiter.hit("a") is None
    assert limiter.hit("a") == 60
    assert limiter.hit("b") is None


def test_idle_keys_are_pruned() -> None:
    clock = Clock()
    limiter = SlidingWindowLimiter(5, clock=clock)
    for number in range(100):
        limiter.hit(str(number))

    clock.now += 61
    limiter.hit("new")

    assert len(limiter) == 1


def test_number_of_keys_is_capped() -> None:
    limiter = SlidingWindowLimiter(5, clock=Clock(), max_keys=3)
    for number in range(10):
        limiter.hit(str(number))

    assert len(limiter) == 3


def test_live_slots() -> None:
    slots = LiveSlots(2)

    assert slots.try_acquire()
    assert slots.try_acquire()
    assert not slots.try_acquire()
    slots.release()
    assert slots.try_acquire()
