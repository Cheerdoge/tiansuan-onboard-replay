"""Resource checks shared by the two resource-aware online policies."""

from __future__ import annotations

from ..models import BYTE_EPS, TIME_EPS, Action, Observation, TaskSpec
from .base import Policy


def can_compress(task: TaskSpec, obs: Observation) -> bool:
    """Assume queued computations run back to back without cooling."""
    compute_s = obs.compute_backlog_s + task.compute_s
    peak_c = obs.satellite.predict_compute_peak_c(obs.temp_c, compute_s)
    return (
        task.effective_proc_bytes < task.raw_bytes - BYTE_EPS
        and peak_c <= obs.t_max_c + TIME_EPS
    )


def within_budget(
    obs: Observation,
    extra_compute_s: float,
    tx_s: float,
    extra_compute_j: float | None = None,
) -> bool:
    sat = obs.satellite
    budget_j = sat.energy_budget_j
    if budget_j is None:
        return True
    remaining_s = obs.horizon_s - obs.now if obs.horizon_s is not None else 0.0
    backlog_compute_j = (
        obs.compute_backlog_energy_j
        if obs.compute_backlog_energy_j is not None
        else sat.p_compute_w * obs.compute_backlog_s
    )
    task_compute_j = (
        extra_compute_j if extra_compute_j is not None else sat.p_compute_w * extra_compute_s
    )
    projected_j = (
        obs.energy_consumed_j
        + sat.p_idle_w * remaining_s
        + backlog_compute_j
        + task_compute_j
        + sat.p_tx_w * tx_s
    )
    return projected_j <= budget_j + TIME_EPS


class ThermalBatteryOnlyPolicy(Policy):
    """Compress whenever resources permit, without consulting contact windows or quality."""

    name = "thermal_battery_only"

    def decide(self, task: TaskSpec, obs: Observation) -> Action:
        tx_s = (
            obs.committed_downlink_bytes + task.effective_proc_bytes
        ) / obs.satellite.nominal_tx_rate_bytes_per_s
        if can_compress(task, obs) and within_budget(
            obs, task.compute_s, tx_s, task.compute_energy_j
        ):
            return Action.ONBOARD_COMPUTE
        return Action.DIRECT
