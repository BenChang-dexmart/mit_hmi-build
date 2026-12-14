"""Bounded interleavings of two motion producers, stop announcement, stop commit and close.

The oracle marks every existing request cancelled at a stop. It knows nothing about epochs.
A fresh explicit request after the stop may proceed until close.
"""

from functools import lru_cache


def explore(atomic, allow_close=True):
    @lru_cache(None)
    def visit(epoch, closed, stop, tasks):
        successors = []
        cancelled = tuple((stage, ticket, stage != 0) for stage, ticket, _ in tasks)
        if allow_close and not closed:
            successors.append(("close", (epoch, True, stop, cancelled)))
        if stop < 2:
            successors.append((("press", "stop")[stop], (epoch + 1, closed, stop + 1, cancelled)))
        for i, (stage, token, invalid) in enumerate(tasks):
            if stage == 3:
                continue
            if (stage == 1 or (stage == 2 and atomic)) and (closed or token != epoch):
                continue
            if stage == 2 and (closed or invalid):
                return (f"stale send {i}",)
            updated = list(tasks)
            updated[i] = (stage + 1, epoch if stage == 0 else token, invalid)
            action = ("request", "check", "send")[stage]
            successors.append((f"{action} {i}", (epoch, closed, stop, tuple(updated))))
        for action, state in successors:
            violation = visit(*state)
            if violation:
                return (action, *violation)
        return ()

    result = visit(0, False, 0, ((0, -1, False), (0, -1, False)))
    return result, visit.cache_info().currsize


def test_only_atomic_commit_rejects_stale_work():
    counterexample, _ = explore(False, allow_close=False)
    assert "stop" in counterexample
    violation, states = explore(True)
    print(f"split check: {counterexample}; atomic: {states} states")
    assert not violation, violation
    assert states > 100
