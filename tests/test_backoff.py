from free_llm_harness.backoff import DecorrelatedJitterBackoff


def test_backoff_retry_after_numeric():
    b = DecorrelatedJitterBackoff(base_delay_s=0.2, cap_delay_s=5.0, max_attempts=3, retry_budget_s=10.0, seed=1)
    d = b.compute_delay_s(previous_delay_s=0.2, retry_after_header="2")
    assert d >= 2.0


def test_backoff_respects_cap():
    b = DecorrelatedJitterBackoff(base_delay_s=0.5, cap_delay_s=1.0, max_attempts=3, retry_budget_s=10.0, seed=1)
    d = b.compute_delay_s(previous_delay_s=5.0, retry_after_header=None)
    assert 0.5 <= d <= 1.0
