"""Online deadline, contact-window, temperature and energy heuristic."""

from __future__ import annotations

from ..models import Action, Observation, TaskSpec
from .base import Policy
from .thermal_battery_only import EPS, can_compress, within_budget


def _transmission_time(
    obs: Observation, ready_s: float, deadline_s: float, payload_mb: float
) -> float | None:
    """Return busy seconds for prior commitments and payload, or None if it won't fit."""
    # Only aggregate commitments are observable. Model them as ready now and
    # ahead of this task, including during the new task's computation.
    ahead_mb = obs.committed_downlink_mb
    busy_s = 0.0
    for window in obs.windows:
        start = max(obs.now, window.start_s)
        end = min(deadline_s, window.end_s)
        if end <= start:
            continue
        rate = window.rate_mb_per_s
        prior_s = min(end - start, ahead_mb / rate)
        ahead_mb = max(0.0, ahead_mb - prior_s * rate)
        busy_s += prior_s
        available_s = max(0.0, end - max(start + prior_s, ready_s))
        sent_s = min(available_s, payload_mb / rate)
        payload_mb -= sent_s * rate
        busy_s += sent_s
        if ahead_mb <= EPS and payload_mb <= EPS:
            return busy_s
    return None


class JointPolicy(Policy):
    """Prefer feasible direct delivery, then try a resource-safe compression."""

    name = "joint"

    def decide(self, task: TaskSpec, obs: Observation) -> Action:
        if not can_compress(task, obs):
            return Action.DIRECT

        raw_tx_s = _transmission_time(obs, obs.now, task.deadline_s, task.raw_mb)
        if raw_tx_s is not None and within_budget(obs, 0.0, raw_tx_s):
            return Action.DIRECT

        ready_s = obs.now + obs.compute_backlog_s + task.compute_s
        proc_tx_s = _transmission_time(obs, ready_s, task.deadline_s, task.proc_mb)
        if proc_tx_s is not None and within_budget(obs, task.compute_s, proc_tx_s):
            return Action.ONBOARD_COMPUTE
        return Action.DIRECT
