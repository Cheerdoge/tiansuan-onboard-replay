"""Online deadline, contact-window, temperature, energy, and quality heuristic."""

from __future__ import annotations

from ..models import BYTE_EPS, TIME_EPS, Action, Observation, TaskSpec
from .base import Policy
from .thermal_battery_only import can_compress, within_budget


def _prior_tx_time(obs: Observation) -> float:
    """Return projected busy downlink seconds for already committed data across remaining horizon."""
    ahead_bytes = obs.committed_downlink_bytes
    if ahead_bytes <= BYTE_EPS:
        return 0.0
    end_limit = obs.horizon_s
    busy_s = 0.0
    for window in obs.windows:
        start = max(obs.now, window.start_s)
        end = min(end_limit, window.end_s) if end_limit is not None else window.end_s
        if end <= start:
            continue
        rate = window.rate_bytes_per_s
        prior_s = min(end - start, ahead_bytes / rate)
        ahead_bytes = max(0.0, ahead_bytes - prior_s * rate)
        busy_s += prior_s
        if ahead_bytes <= BYTE_EPS:
            break
    return busy_s


def _transmission_time(
    obs: Observation, ready_s: float, deadline_s: float, payload_bytes: float
) -> float | None:
    """Return busy seconds for prior commitments and payload, or None if it won't fit."""
    if payload_bytes <= BYTE_EPS:
        if ready_s <= deadline_s + TIME_EPS:
            return _prior_tx_time(obs)
        return None

    # Only aggregate commitments are observable. Model them as ready now and
    # ahead of this task, including during the new task's computation.
    ahead_bytes = obs.committed_downlink_bytes
    busy_s = 0.0
    for window in obs.windows:
        start = max(obs.now, window.start_s)
        end = min(deadline_s, window.end_s)
        if end <= start:
            continue
        rate = window.rate_bytes_per_s
        prior_s = min(end - start, ahead_bytes / rate)
        ahead_bytes = max(0.0, ahead_bytes - prior_s * rate)
        busy_s += prior_s
        available_s = max(0.0, end - max(start + prior_s, ready_s))
        sent_s = min(available_s, payload_bytes / rate)
        payload_bytes -= sent_s * rate
        busy_s += sent_s
        if ahead_bytes <= BYTE_EPS and payload_bytes <= BYTE_EPS:
            return busy_s
    return None


class JointPolicy(Policy):
    """Prefer quality-qualified feasible direct delivery, then try resource- and quality-safe compression."""

    name = "joint"

    def decide(self, task: TaskSpec, obs: Observation) -> Action:
        # If onboard processing fails quality while direct passes, protect quality.
        if task.direct_quality_passed and not task.proc_quality_passed:
            return Action.DIRECT

        if not can_compress(task, obs):
            return Action.DIRECT

        ready_s = obs.now + obs.compute_backlog_s + task.compute_s
        proc_tx_s = _transmission_time(
            obs, ready_s, task.deadline_s, task.effective_proc_bytes
        )
        proc_feasible = proc_tx_s is not None and within_budget(
            obs, task.compute_s, proc_tx_s, task.compute_energy_j
        )

        # If direct fails quality while onboard processing passes, prefer feasible processing.
        if not task.direct_quality_passed and task.proc_quality_passed:
            return Action.ONBOARD_COMPUTE if proc_feasible else Action.DIRECT

        raw_tx_s = _transmission_time(obs, obs.now, task.deadline_s, task.raw_bytes)
        if raw_tx_s is not None and within_budget(obs, 0.0, raw_tx_s, 0.0):
            return Action.DIRECT

        if proc_feasible:
            return Action.ONBOARD_COMPUTE
        return Action.DIRECT
