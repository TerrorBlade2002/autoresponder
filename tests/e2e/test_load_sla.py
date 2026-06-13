"""Phase 6 hardening: the 10-concurrent-within-2-min SLA. Ten inbound replies are
processed concurrently through the full pipeline (per-lead advisory locks, outbox,
scheduler) — all must succeed, each correctly, well inside the budget.
"""
from __future__ import annotations

import threading
import time

from db.models import Lead


def test_ten_concurrent_replies_meet_sla(scenario, policy_config):
    n = 10
    errors: list[Exception] = []
    statuses: dict[int, str] = {}
    barrier = threading.Barrier(n)

    def worker(i: int) -> None:
        try:
            barrier.wait()  # release all 10 at once -> maximum concurrency
            result = scenario.inject(
                thread_id=f"load-{i}", body="Interested, please share details"
            )
            statuses[i] = result.status
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    start = time.perf_counter()
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.perf_counter() - start

    assert not errors, f"concurrent processing raised: {errors}"
    sla = policy_config.cadence.reply_sla_seconds  # the configured 2-min budget
    assert elapsed < sla, f"10 concurrent took {elapsed:.2f}s (>{sla}s SLA)"
    # Every reply produced a correct Stage-1 transition...
    assert all(s == "awaiting_details" for s in statuses.values())
    assert len(statuses) == n
    # ...and exactly 10 leads + 10 Stage-1 sends landed (no double/missed sends).
    with scenario.sm() as s:
        created = s.query(Lead).filter(Lead.status == "awaiting_details").count()
    assert created == n
    assert scenario.sent_count == n


def test_burst_throughput_is_well_within_daily_volume(scenario):
    """600+/day ~= 0.4/s average. Sanity: a 60-reply burst clears in well under
    the per-reply budget, confirming throughput headroom."""
    n = 60
    start = time.perf_counter()
    for i in range(n):
        scenario.inject(thread_id=f"burst-{i}", body="Interested, share details")
    elapsed = time.perf_counter() - start
    assert scenario.sent_count == n
    assert elapsed < 60  # 60 replies in <60s -> >1/s, far above 0.4/s needed
