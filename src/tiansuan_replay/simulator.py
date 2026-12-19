"""Discrete-event replay simulator with exact byte, time, energy, and thermal accounting."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from .models import (
    Action,
    ByteLedger,
    ContactWindow,
    EnergyLedger,
    Observation,
    Scenario,
    SimulationResult,
    TaskRecord,
    TaskSpec,
    ThermalLedger,
    TimeLedger,
)
from .policies.base import OfflinePolicy, Policy

EPS = 1e-9


@dataclass
class _TaskState:
    spec: TaskSpec
    action: Action
    compute_rem_s: float = 0.0
    compute_done: bool = False
    payload_mb: float = 0.0
    compressed_mb: float = 0.0
    tx_sent_mb: float = 0.0
    tx_rem_mb: float = 0.0
    compute_start_s: float | None = None
    compute_end_s: float | None = None
    downlink_start_s: float | None = None
    downlink_end_s: float | None = None
    status: str = "in_flight"
    failure_reason: str | None = None
    finished_s: float = 0.0
    dropped_unsent_mb: float = 0.0
    remaining_mb: float = 0.0

    def to_record(self) -> TaskRecord:
        return TaskRecord(
            task_id=self.spec.id,
            arrival_s=self.spec.arrival_s,
            deadline_s=self.spec.deadline_s,
            action=self.action.value,
            status=self.status,
            failure_reason=self.failure_reason,
            raw_mb=self.spec.raw_mb,
            payload_mb=self.payload_mb,
            compressed_mb=self.compressed_mb,
            tx_sent_mb=self.tx_sent_mb,
            dropped_unsent_mb=self.dropped_unsent_mb,
            remaining_mb=self.remaining_mb,
            compute_start_s=self.compute_start_s,
            compute_end_s=self.compute_end_s,
            downlink_start_s=self.downlink_start_s,
            downlink_end_s=self.downlink_end_s,
            finished_s=self.finished_s,
        )


def _validate_windows(windows: tuple[ContactWindow, ...], horizon_s: float) -> list[ContactWindow]:
    clipped: list[ContactWindow] = []
    prev_end = -1.0
    for w in windows:
        if w.end_s < w.start_s:
            raise ValueError(f"Window {w.id} has end_s < start_s")
        if w.rate_mb_per_s <= 0:
            raise ValueError(f"Window {w.id} must have positive downlink rate")
        start = max(0.0, w.start_s)
        end = min(horizon_s, w.end_s)
        if end <= start + EPS:
            continue
        if start < prev_end - EPS:
            raise ValueError(f"Overlapping contact windows detected near {w.id}")
        clipped.append(
            ContactWindow(
                id=w.id,
                start_s=start,
                end_s=end,
                rate_mb_per_s=w.rate_mb_per_s,
            )
        )
        prev_end = end
    return clipped


class ReplaySimulator:
    """Event-driven simulator for satellite onboard compute and ground-station downlink."""

    def __init__(self, scenario: Scenario) -> None:
        if scenario.horizon_s < 0:
            raise ValueError("Scenario horizon_s must be non-negative")
        self.scenario = scenario

    @property
    def replay_tasks(self) -> tuple[TaskSpec, ...]:
        return tuple(t for t in self.scenario.tasks if t.arrival_s <= self.scenario.horizon_s + EPS)

    def run(self, policy: Policy | OfflinePolicy) -> SimulationResult:
        if isinstance(policy, OfflinePolicy):
            return policy.solve(self)

        sat = self.scenario.satellite
        horizon_s = self.scenario.horizon_s
        windows = _validate_windows(self.scenario.windows, horizon_s)
        tasks = self.replay_tasks
        for t in tasks:
            if t.arrival_s < 0:
                raise ValueError(f"Task {t.id} has negative arrival_s")
            if t.deadline_s < t.arrival_s:
                raise ValueError(f"Task {t.id} has deadline_s < arrival_s")

        now = 0.0
        temp_c = sat.t_init_c
        peak_temp_c = sat.t_init_c
        over_temp_s = 0.0

        energy_idle_j = 0.0
        energy_compute_j = 0.0
        energy_tx_j = 0.0
        compute_active_s = 0.0
        tx_active_s = 0.0

        window_idx = 0
        active_window: ContactWindow | None = None
        task_idx = 0

        compute_queue: deque[_TaskState] = deque()
        active_compute: _TaskState | None = None
        downlink_queue: deque[_TaskState] = deque()
        active_tx: _TaskState | None = None
        all_states: list[_TaskState] = []

        def _advance_thermal(dt: float, is_computing: bool) -> None:
            nonlocal temp_c, peak_temp_c, over_temp_s
            t0 = temp_c
            if is_computing:
                rate = sat.heat_rate_c_per_s
                t1 = t0 + rate * dt
                peak_temp_c = max(peak_temp_c, t1)
                if rate > 0:
                    if t0 >= sat.t_max_c:
                        over_temp_s += dt
                    elif t1 > sat.t_max_c:
                        over_temp_s += (t1 - sat.t_max_c) / rate
                elif t0 > sat.t_max_c:
                    over_temp_s += dt
                temp_c = t1
            else:
                rate = sat.cool_rate_c_per_s
                t1 = max(sat.t_amb_c, t0 - rate * dt)
                if rate > 0:
                    if t0 > sat.t_max_c:
                        if t1 >= sat.t_max_c:
                            over_temp_s += dt
                        else:
                            over_temp_s += (t0 - sat.t_max_c) / rate
                elif t0 > sat.t_max_c:
                    over_temp_s += dt
                temp_c = t1

        def _advance_to(target_t: float) -> None:
            nonlocal now, energy_idle_j, energy_compute_j, energy_tx_j
            nonlocal compute_active_s, tx_active_s
            dt = target_t - now
            if dt <= EPS:
                now = max(now, target_t)
                return

            is_computing = active_compute is not None
            is_transmitting = active_tx is not None and active_window is not None

            energy_idle_j += sat.p_idle_w * dt
            if is_computing and active_compute is not None:
                energy_compute_j += sat.p_compute_w * dt
                compute_active_s += dt
                active_compute.compute_rem_s = max(0.0, active_compute.compute_rem_s - dt)

            if is_transmitting and active_tx is not None and active_window is not None:
                sent_mb = min(active_tx.tx_rem_mb, active_window.rate_mb_per_s * dt)
                active_tx.tx_sent_mb += sent_mb
                active_tx.tx_rem_mb = max(0.0, active_tx.tx_rem_mb - sent_mb)
                energy_tx_j += sat.p_tx_w * dt
                tx_active_s += dt

            _advance_thermal(dt, is_computing)
            now = target_t

        def _build_observation() -> Observation:
            remaining_windows = tuple(w for w in windows if w.end_s > now + EPS)
            compute_backlog_s = (active_compute.compute_rem_s if active_compute else 0.0) + sum(
                st.compute_rem_s for st in compute_queue
            )
            committed_dl = (
                (active_tx.tx_rem_mb if active_tx else 0.0)
                + sum(st.tx_rem_mb for st in downlink_queue)
                + (active_compute.spec.proc_mb if active_compute else 0.0)
                + sum(st.spec.proc_mb for st in compute_queue)
            )
            return Observation(
                now=now,
                temp_c=temp_c,
                t_max_c=sat.t_max_c,
                energy_consumed_j=energy_idle_j + energy_compute_j + energy_tx_j,
                satellite=sat,
                windows=remaining_windows,
                compute_backlog_s=compute_backlog_s,
                committed_downlink_mb=committed_dl,
                horizon_s=horizon_s,
            )

        def _expire_task(st: _TaskState) -> None:
            st.status = "failed"
            st.failure_reason = "deadline_missed"
            st.finished_s = now
            if st.action is Action.ONBOARD_COMPUTE and not st.compute_done:
                st.dropped_unsent_mb = st.spec.raw_mb
            else:
                st.dropped_unsent_mb = st.tx_rem_mb
                st.tx_rem_mb = 0.0
                if st.downlink_start_s is not None and st.downlink_end_s is None:
                    st.downlink_end_s = now

        def _process_events_at_now() -> None:
            nonlocal window_idx, active_window, task_idx, active_compute, active_tx

            while True:
                changed = False

                # (a) Complete finished downlink BEFORE deadline/window checks.
                if active_tx is not None and active_tx.tx_rem_mb <= EPS:
                    active_tx.tx_rem_mb = 0.0
                    active_tx.status = "delivered"
                    active_tx.downlink_end_s = now
                    active_tx.finished_s = now
                    active_tx = None
                    changed = True

                # (b) Complete finished compute BEFORE arrivals/deadlines at same timestamp.
                if active_compute is not None and active_compute.compute_rem_s <= EPS:
                    active_compute.compute_rem_s = 0.0
                    active_compute.compute_done = True
                    active_compute.compute_end_s = now
                    active_compute.payload_mb = active_compute.spec.proc_mb
                    active_compute.compressed_mb = (
                        active_compute.spec.raw_mb - active_compute.spec.proc_mb
                    )
                    active_compute.tx_rem_mb = active_compute.spec.proc_mb
                    downlink_queue.append(active_compute)
                    active_compute = None
                    changed = True

                # (c) Expire any in-flight tasks whose deadline has been reached.
                if active_tx is not None and active_tx.spec.deadline_s <= now + EPS:
                    _expire_task(active_tx)
                    active_tx = None
                    changed = True

                if downlink_queue:
                    kept_dl: deque[_TaskState] = deque()
                    while downlink_queue:
                        st = downlink_queue.popleft()
                        if st.spec.deadline_s <= now + EPS:
                            _expire_task(st)
                            changed = True
                        else:
                            kept_dl.append(st)
                    downlink_queue.extend(kept_dl)

                if active_compute is not None and active_compute.spec.deadline_s <= now + EPS:
                    active_compute.compute_end_s = now
                    _expire_task(active_compute)
                    active_compute = None
                    changed = True

                if compute_queue:
                    kept_comp: deque[_TaskState] = deque()
                    while compute_queue:
                        st = compute_queue.popleft()
                        if st.spec.deadline_s <= now + EPS:
                            _expire_task(st)
                            changed = True
                        else:
                            kept_comp.append(st)
                    compute_queue.extend(kept_comp)

                # (d) Close ended contact window; pause unfinished active_tx at queue head.
                if active_window is not None and active_window.end_s <= now + EPS:
                    if active_tx is not None:
                        downlink_queue.appendleft(active_tx)
                        active_tx = None
                    active_window = None
                    changed = True

                # (e) Open starting contact window.
                if (
                    active_window is None
                    and window_idx < len(windows)
                    and windows[window_idx].start_s <= now + EPS
                ):
                    active_window = windows[window_idx]
                    window_idx += 1
                    changed = True

                # (f) Admit arriving tasks.
                while task_idx < len(tasks) and tasks[task_idx].arrival_s <= now + EPS:
                    spec = tasks[task_idx]
                    task_idx += 1
                    obs = _build_observation()
                    action = policy.decide(spec, obs)
                    st = _TaskState(spec=spec, action=action)
                    all_states.append(st)
                    if action is Action.DIRECT:
                        st.payload_mb = spec.raw_mb
                        st.tx_rem_mb = spec.raw_mb
                        downlink_queue.append(st)
                    elif action is Action.ONBOARD_COMPUTE:
                        st.compute_rem_s = spec.compute_s
                        compute_queue.append(st)
                    else:
                        raise ValueError(f"Unsupported policy action: {action!r}")
                    changed = True

                # (g) Dispatch idle compute and downlink servers.
                if active_compute is None and compute_queue:
                    active_compute = compute_queue.popleft()
                    if active_compute.compute_start_s is None:
                        active_compute.compute_start_s = now
                    changed = True

                if active_window is not None and active_tx is None and downlink_queue:
                    active_tx = downlink_queue.popleft()
                    if active_tx.downlink_start_s is None:
                        active_tx.downlink_start_s = now
                    changed = True

                if not changed:
                    break

        def _next_event_time() -> float:
            candidates = [horizon_s]
            if task_idx < len(tasks):
                candidates.append(tasks[task_idx].arrival_s)
            if active_window is not None:
                candidates.append(active_window.end_s)
            elif window_idx < len(windows):
                candidates.append(windows[window_idx].start_s)
            if active_compute is not None:
                candidates.append(now + active_compute.compute_rem_s)
            if active_tx is not None and active_window is not None:
                candidates.append(now + active_tx.tx_rem_mb / active_window.rate_mb_per_s)
            for st in (
                *(st for st in (active_tx, active_compute) if st is not None),
                *downlink_queue,
                *compute_queue,
            ):
                candidates.append(st.spec.deadline_s)
            return min(candidates)

        # Main discrete-event loop.
        _process_events_at_now()
        while now < horizon_s - EPS:
            next_t = _next_event_time()
            _advance_to(next_t)
            _process_events_at_now()

        # Finalize any tasks still in flight when horizon_s is reached.
        for st in (
            *(s for s in (active_tx, active_compute) if s is not None),
            *downlink_queue,
            *compute_queue,
        ):
            st.status = "incomplete"
            st.failure_reason = "horizon_reached"
            st.finished_s = horizon_s
            if st.action is Action.ONBOARD_COMPUTE and not st.compute_done:
                st.remaining_mb = st.spec.raw_mb
            else:
                st.remaining_mb = st.tx_rem_mb
                st.tx_rem_mb = 0.0

        # Build exact ledgers from finalized task records and continuous integrators.
        records = tuple(st.to_record() for st in all_states)
        delivered = sum(1 for r in records if r.status == "delivered")
        failed = sum(1 for r in records if r.status == "failed")
        incomplete = sum(1 for r in records if r.status == "incomplete")
        total = len(records)

        byte_ledger = ByteLedger(
            generated_raw_mb=sum(r.raw_mb for r in records),
            compressed_mb=sum(r.compressed_mb for r in records),
            delivered_mb=sum(r.tx_sent_mb for r in records if r.status == "delivered"),
            wasted_tx_mb=sum(r.tx_sent_mb for r in records if r.status != "delivered"),
            dropped_unsent_mb=sum(r.dropped_unsent_mb for r in records),
            remaining_mb=sum(r.remaining_mb for r in records),
        )
        window_total_s = sum(w.duration_s for w in windows)
        time_ledger = TimeLedger(
            horizon_s=horizon_s,
            compute_active_s=compute_active_s,
            tx_active_s=tx_active_s,
            window_total_s=window_total_s,
            window_idle_s=max(0.0, window_total_s - tx_active_s),
        )
        energy_ledger = EnergyLedger(
            idle_j=energy_idle_j,
            compute_j=energy_compute_j,
            tx_j=energy_tx_j,
            budget_j=sat.energy_budget_j,
        )
        thermal_ledger = ThermalLedger(
            peak_temp_c=peak_temp_c,
            final_temp_c=temp_c,
            over_temp_s=over_temp_s,
        )

        return SimulationResult(
            scenario_id=self.scenario.scenario_id,
            policy_name=policy.name,
            total_tasks=total,
            delivered_tasks=delivered,
            failed_tasks=failed,
            incomplete_tasks=incomplete,
            on_time_delivery_rate=(delivered / total) if total > 0 else 0.0,
            byte_ledger=byte_ledger,
            time_ledger=time_ledger,
            energy_ledger=energy_ledger,
            thermal_ledger=thermal_ledger,
            task_records=records,
        )
