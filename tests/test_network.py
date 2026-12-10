"""Woken up before the Wi-Fi: the collection waits for the network, without calling École Directe."""

from skoolathome import network


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_the_network_comes_back_after_the_wake_up():
    clock, calls = Clock(), []

    def resolve(host, port):
        calls.append(clock.now)
        if clock.now < 12:
            raise OSError("Temporary failure in name resolution")

    assert network.wait_for("api.ecoledirecte.com", resolve=resolve, sleep=clock.sleep, clock=clock)
    assert calls == [0, 5, 10, 15]


def test_no_network_at_all_gives_up_without_any_call():
    clock = Clock()

    def resolve(host, port):
        raise OSError("no network")

    assert not network.wait_for("api.ecoledirecte.com", timeout=60, resolve=resolve, sleep=clock.sleep, clock=clock)
    assert clock.now == 60
