from lookalike.limits import RateLimiter, client_ip


class Clock:
    def __init__(self, t=1_796_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_per_ip_window():
    c = Clock()
    rl = RateLimiter(per_ip=3, window_s=60, daily_budget=100, clock=c)
    assert [rl.allow("a") for _ in range(4)] == [True, True, True, False]
    assert rl.allow("b")                      # other visitors unaffected
    assert 1 <= rl.retry_after("a") <= 60
    c.t += 61
    assert rl.allow("a")                      # window slid


def test_daily_budget_resets_each_utc_day():
    c = Clock()
    rl = RateLimiter(per_ip=10, window_s=60, daily_budget=100, clock=c)
    assert rl.budget_left(5000) == 100        # first sight of today
    assert rl.budget_left(5090) == 10
    assert rl.budget_left(5120) == -20
    c.t += 86_400
    assert rl.budget_left(5120) == 100


def test_client_ip():
    assert client_ip({"x-forwarded-for": "1.2.3.4, 10.0.0.1"}, "172.18.0.5") == "1.2.3.4"
    assert client_ip({}, "127.0.0.1") == "127.0.0.1"
