"""Resource checks shared by the two resource-aware online policies."""

from __future__ import annotations

from ..models import Action, Observation, TaskSpec
from .base import Policy

EPS = 1e-9


def can_compress(task: TaskSpec, obs: Observation) -> bool:
    """Assume queued computations run back to back without cooling."""
    compute_s = obs.compute_backlog_s + task.compute_s
    peak_c = obs.temp_c + obs.satellite.heat_rate_c_per_s * compute_s
    return task.proc_mb < task.raw_mb and peak_c <= obs.t_max_c + EPS


def within_budget(obs: Observation, extra_compute_s: float, tx_s: float) -> bool:
    sat = obs.satellite
    budget_j = sat.energy_budget_j
    if budget_j is None:
        return True
    remaining_s = obs.horizon_s - obs.now if obs.horizon_s is not None else 0.0
    projected_j = (
        obs.energy_consumed_j
        + sat.p_idle_w * remaining_s
        + sat.p_compute_w * (obs.compute_backlog_s + extra_compute_s)
        + sat.p_tx_w * tx_s
    )
    return projected_j <= budget_j + EPS


class ThermalBatteryOnlyPolicy(Policy):
    """Compress whenever resources permit, without consulting contact windows."""

    name = "thermal_battery_only"

    def decide(self, task: TaskSpec, obs: Observation) -> Action:
        tx_s = (obs.committed_downlink_mb + task.proc_mb) / obs.satellite.nominal_tx_rate_mb_per_s
        if can_compress(task, obs) and within_budget(obs, task.compute_s, tx_s):
            return Action.ONBOARD_COMPUTE
        return Action.DIRECT
