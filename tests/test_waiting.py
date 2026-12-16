import threading
import time

from beacon.waiting import wait_until


def test_true_at_once_even_with_zero_timeout():
    assert wait_until(lambda: True, 0, threading.Event())


def test_times_out():
    start = time.monotonic()
    assert not wait_until(lambda: False, 0.3, threading.Event(), interval=0.05)
    assert 0.3 <= time.monotonic() - start < 1.0


def test_becomes_true_later():
    deadline = time.monotonic() + 0.2
    assert wait_until(lambda: time.monotonic() >= deadline, 2, threading.Event(), interval=0.05)


def test_stop_event_ends_wait_early():
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    start = time.monotonic()
    assert not wait_until(lambda: False, 10, stop, interval=5)
    assert time.monotonic() - start < 1.0
