"""Core data structures for scenario inputs, simulator state, and accounting ledgers."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
import json
from math import isfinite
from pathlib import Path
from typing import Any


class Action(str, Enum):
    """Scheduling decision made when a remote-sensing task arrives."""

    DIRECT = "direct"
    ONBOARD_COMPUTE = "onboard_compute"


@dataclass(frozen=True)
class SatelliteConfig:
    """Power and simplified thermal parameters for the satellite payload."""

    p_idle_w: float
    p_compute_w: float
    p_tx_w: float
    t_init_c: float
    t_amb_c: float
    t_max_c: float
    heat_rate_c_per_s: float
    cool_rate_c_per_s: float
    initial_energy_j: float | None = None
    reserve_energy_j: float = 0.0
    nominal_tx_rate_mb_per_s: float = 1.0

    def __post_init__(self) -> None:
        if not isfinite(self.nominal_tx_rate_mb_per_s) or self.nominal_tx_rate_mb_per_s <= 0:
            raise ValueError("nominal_tx_rate_mb_per_s must be positive and finite")
        if not isfinite(self.reserve_energy_j) or self.reserve_energy_j < 0:
            raise ValueError("reserve_energy_j must be non-negative and finite")
        if self.initial_energy_j is None:
            if self.reserve_energy_j:
                raise ValueError("reserve_energy_j requires initial_energy_j")
        elif not isfinite(self.initial_energy_j) or self.initial_energy_j < self.reserve_energy_j:
            raise ValueError("initial_energy_j must be finite and at least reserve_energy_j")

    @property
    def energy_budget_j(self) -> float | None:
        if self.initial_energy_j is None:
            return None
        return self.initial_energy_j - self.reserve_energy_j


@dataclass(frozen=True)
class ContactWindow:
    """A single ground-station downlink contact window."""

    id: str
    start_s: float
    end_s: float
    rate_mb_per_s: float

    @property
    def duration_s(self) -> float:
        return max(0.0, self.end_s - self.start_s)

    @property
    def capacity_mb(self) -> float:
        return self.duration_s * self.rate_mb_per_s


@dataclass(frozen=True)
class TaskSpec:
    """Immutable specification of an arriving remote-sensing image task."""

    id: str
    arrival_s: float
    deadline_s: float
    raw_mb: float
    compute_s: float
    proc_mb: float


@dataclass(frozen=True)
class Scenario:
    """Complete fixed input scenario for reproducible policy comparisons."""

    scenario_id: str
    epoch_utc: str
    horizon_s: float
    satellite: SatelliteConfig
    windows: tuple[ContactWindow, ...]
    tasks: tuple[TaskSpec, ...]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Scenario:
        sat = SatelliteConfig(**data["satellite"])
        windows = tuple(
            sorted(
                (ContactWindow(**w) for w in data["windows"]),
                key=lambda w: (w.start_s, w.end_s, w.id),
            )
        )
        tasks = tuple(
            sorted(
                (TaskSpec(**t) for t in data["tasks"]),
                key=lambda t: (t.arrival_s, t.id),
            )
        )
        return cls(
            scenario_id=str(data["scenario_id"]),
            epoch_utc=str(data.get("epoch_utc", "2026-01-01T00:00:00Z")),
            horizon_s=float(data["horizon_s"]),
            satellite=sat,
            windows=windows,
            tasks=tasks,
        )

    @classmethod
    def from_json(cls, path: str | Path) -> Scenario:
        with Path(path).open("r", encoding="utf-8") as fh:
            return cls.from_dict(json.load(fh))


@dataclass(frozen=True)
class Observation:
    """Read-only snapshot exposed to online scheduling policies at task arrival."""

    now: float
    temp_c: float
    t_max_c: float
    energy_consumed_j: float
    satellite: SatelliteConfig
    windows: tuple[ContactWindow, ...]
    compute_backlog_s: float
    committed_downlink_mb: float
    horizon_s: float | None = None


@dataclass(frozen=True)
class TaskRecord:
    """Per-task execution trace exported for auditability and failure attribution."""

    task_id: str
    arrival_s: float
    deadline_s: float
    action: str
    status: str
    failure_reason: str | None
    raw_mb: float
    payload_mb: float
    compressed_mb: float
    tx_sent_mb: float
    dropped_unsent_mb: float
    remaining_mb: float
    compute_start_s: float | None
    compute_end_s: float | None
    downlink_start_s: float | None
    downlink_end_s: float | None
    finished_s: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ByteLedger:
    """Byte conservation ledger across the full scenario."""

    generated_raw_mb: float
    compressed_mb: float
    delivered_mb: float
    wasted_tx_mb: float
    dropped_unsent_mb: float
    remaining_mb: float

    @property
    def total_transmitted_mb(self) -> float:
        return self.delivered_mb + self.wasted_tx_mb

    @property
    def accounted_mb(self) -> float:
        return (
            self.compressed_mb
            + self.delivered_mb
            + self.wasted_tx_mb
            + self.dropped_unsent_mb
            + self.remaining_mb
        )

    @property
    def balance_error_mb(self) -> float:
        return self.accounted_mb - self.generated_raw_mb


@dataclass(frozen=True)
class TimeLedger:
    """Time accounting across compute and contact windows."""

    horizon_s: float
    compute_active_s: float
    tx_active_s: float
    window_total_s: float
    window_idle_s: float


@dataclass(frozen=True)
class EnergyLedger:
    """Energy consumption breakdown in Joules."""

    idle_j: float
    compute_j: float
    tx_j: float
    budget_j: float | None = None

    @property
    def total_j(self) -> float:
        return self.idle_j + self.compute_j + self.tx_j

    @property
    def over_budget_j(self) -> float:
        if self.budget_j is None:
            return 0.0
        return max(0.0, self.total_j - self.budget_j)


@dataclass(frozen=True)
class ThermalLedger:
    """Thermal summary across the simulation horizon."""

    peak_temp_c: float
    final_temp_c: float
    over_temp_s: float


@dataclass(frozen=True)
class SimulationResult:
    """Full output of replaying one scenario with one scheduling policy."""

    scenario_id: str
    policy_name: str
    total_tasks: int
    delivered_tasks: int
    failed_tasks: int
    incomplete_tasks: int
    on_time_delivery_rate: float
    byte_ledger: ByteLedger
    time_ledger: TimeLedger
    energy_ledger: EnergyLedger
    thermal_ledger: ThermalLedger
    task_records: tuple[TaskRecord, ...]

    def summary_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "policy_name": self.policy_name,
            "total_tasks": self.total_tasks,
            "delivered_tasks": self.delivered_tasks,
            "failed_tasks": self.failed_tasks,
            "incomplete_tasks": self.incomplete_tasks,
            "on_time_delivery_rate": self.on_time_delivery_rate,
            "byte_ledger": {
                **asdict(self.byte_ledger),
                "total_transmitted_mb": self.byte_ledger.total_transmitted_mb,
                "balance_error_mb": self.byte_ledger.balance_error_mb,
            },
            "time_ledger": asdict(self.time_ledger),
            "energy_ledger": {
                **asdict(self.energy_ledger),
                "total_j": self.energy_ledger.total_j,
                "over_budget_j": self.energy_ledger.over_budget_j,
            },
            "thermal_ledger": asdict(self.thermal_ledger),
        }
