"""Core data structures for scenario inputs, simulator state, and accounting ledgers.

All units follow the Group-A integration standard:
- Time / timestamps: ISO-8601 UTC ('...Z') and seconds (s)
- Data volume & rate: bytes (B) and bytes per second (B/s)
- Temperature: degrees Celsius (°C)
- Power & energy: Watts (W) and Joules (J)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import json
from math import isfinite, log
from pathlib import Path
from typing import Any

TIME_EPS = 1e-9
BYTE_EPS = 1e-6


def parse_utc(value: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string into an aware UTC datetime."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("UTC timestamp must be a non-empty string")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 UTC timestamp: {value!r}") from exc
    if dt.tzinfo is None:
        raise ValueError(f"Naive timestamp without UTC designator is not allowed: {value!r}")
    offset = dt.utcoffset()
    if offset != timedelta(0):
        raise ValueError(f"Timestamp must be in UTC (+00:00 or Z), got: {value!r}")
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format an aware datetime as an ISO-8601 UTC string ending with 'Z'."""
    if dt.tzinfo is None:
        raise ValueError("format_utc requires a timezone-aware datetime")
    utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.isoformat().replace("+00:00", "Z")


def utc_to_offset_s(utc_str: str, epoch_utc: str) -> float:
    """Convert an ISO-8601 UTC string to seconds relative to `epoch_utc`."""
    return (parse_utc(utc_str) - parse_utc(epoch_utc)).total_seconds()


def offset_s_to_utc(offset_s: float, epoch_utc: str) -> str:
    """Convert seconds relative to `epoch_utc` into an ISO-8601 UTC string."""
    if not isfinite(offset_s):
        raise ValueError(f"offset_s must be finite, got {offset_s!r}")
    return format_utc(parse_utc(epoch_utc) + timedelta(seconds=float(offset_s)))


class Action(str, Enum):
    """Scheduling decision made when a remote-sensing task arrives."""

    DIRECT = "direct"
    ONBOARD_COMPUTE = "onboard_compute"


@dataclass(frozen=True)
class FirstOrderThermalModel:
    """Continuous-time extension of A1's fitted first-order RC chip temperature model.

    Matches `a1.model.ThermalModel.step`:
        T_eq(P) = (intercept + power_coeff * P + task_coeff * task_fraction) / (1 - retention)
        T(t0 + dt_s) = r**(dt_s / step_s) * T0 + (1 - r**(dt_s / step_s)) * T_eq(P)
    where `P` is total device input power (idle + active compute power, in W).
    """

    retention: float
    power_coeff: float
    intercept: float
    step_s: float = 60.0
    task_coeff: float = 0.0
    device: str | None = None

    def __post_init__(self) -> None:
        if not isfinite(self.retention) or not (0.0 < self.retention < 1.0):
            raise ValueError("FirstOrderThermalModel.retention must be finite and in (0, 1)")
        if not isfinite(self.power_coeff) or self.power_coeff < 0.0:
            raise ValueError("FirstOrderThermalModel.power_coeff must be non-negative and finite")
        if not isfinite(self.intercept) or not isfinite(self.task_coeff):
            raise ValueError("FirstOrderThermalModel intercept and task_coeff must be finite")
        if not isfinite(self.step_s) or self.step_s <= 0.0:
            raise ValueError("FirstOrderThermalModel.step_s must be positive and finite")

    def equilibrium_temp_c(self, power_w: float, task_fraction: float = 0.0) -> float:
        heat = self.intercept + self.power_coeff * power_w + self.task_coeff * task_fraction
        return heat / (1.0 - self.retention)

    def predict_temp_c(
        self, temp_c: float, power_w: float, dt_s: float, task_fraction: float = 0.0
    ) -> float:
        if dt_s < 0.0:
            raise ValueError("dt_s must be non-negative")
        if dt_s == 0.0:
            return temp_c
        retained = self.retention ** (dt_s / self.step_s)
        eq_c = self.equilibrium_temp_c(power_w, task_fraction)
        return retained * temp_c + (1.0 - retained) * eq_c

    def advance(
        self,
        temp_c: float,
        power_w: float,
        dt_s: float,
        t_max_c: float,
        task_fraction: float = 0.0,
    ) -> tuple[float, float, float]:
        """Advance by `dt_s` seconds and return `(next_temp_c, peak_temp_c, over_temp_s)`."""
        if dt_s <= TIME_EPS:
            return temp_c, temp_c, 0.0

        t0 = temp_c
        eq_c = self.equilibrium_temp_c(power_w, task_fraction)
        t1 = self.predict_temp_c(t0, power_w, dt_s, task_fraction)
        peak_c = max(t0, t1)

        if abs(t1 - t0) <= 1e-12 or abs(t0 - eq_c) <= 1e-12:
            over_s = dt_s if t0 > t_max_c else 0.0
        elif t1 > t0:
            # Monotonically heating toward eq_c > t1 > t0.
            if t1 <= t_max_c:
                over_s = 0.0
            elif t0 >= t_max_c:
                over_s = dt_s
            else:
                ratio = (t_max_c - eq_c) / (t0 - eq_c)
                t_cross = self.step_s * log(ratio) / log(self.retention)
                t_cross = min(dt_s, max(0.0, t_cross))
                over_s = dt_s - t_cross
        else:
            # Monotonically cooling toward eq_c < t1 < t0.
            if t0 <= t_max_c:
                over_s = 0.0
            elif t1 >= t_max_c:
                over_s = dt_s
            else:
                ratio = (t_max_c - eq_c) / (t0 - eq_c)
                t_cross = self.step_s * log(ratio) / log(self.retention)
                t_cross = min(dt_s, max(0.0, t_cross))
                over_s = t_cross

        return t1, peak_c, over_s


@dataclass(frozen=True)
class SatelliteConfig:
    """Power and thermal parameters for the satellite payload (W, °C, J, B/s)."""

    p_idle_w: float
    p_compute_w: float
    p_tx_w: float
    t_init_c: float
    t_amb_c: float = 40.0
    t_max_c: float = 70.0
    heat_rate_c_per_s: float = 0.0
    cool_rate_c_per_s: float = 0.0
    initial_energy_j: float | None = None
    reserve_energy_j: float = 0.0
    nominal_tx_rate_bytes_per_s: float = 1_000_000.0
    thermal_model: FirstOrderThermalModel | None = None

    def __post_init__(self) -> None:
        if (
            not isfinite(self.nominal_tx_rate_bytes_per_s)
            or self.nominal_tx_rate_bytes_per_s <= 0
        ):
            raise ValueError("nominal_tx_rate_bytes_per_s must be positive and finite")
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

    def predict_compute_peak_c(self, temp_c: float, compute_s: float) -> float:
        """Predict peak chip temperature if continuous computation runs for `compute_s`."""
        if self.thermal_model is not None:
            active_power_w = self.p_idle_w + self.p_compute_w
            end_c = self.thermal_model.predict_temp_c(
                temp_c, active_power_w, compute_s, task_fraction=1.0
            )
            return max(temp_c, end_c)
        return temp_c + self.heat_rate_c_per_s * compute_s

    def advance_thermal(
        self, temp_c: float, dt_s: float, is_computing: bool
    ) -> tuple[float, float, float]:
        """Advance thermal state over `dt_s` and return `(next_temp_c, peak_temp_c, over_temp_s)`."""
        if self.thermal_model is not None:
            board_power_w = self.p_idle_w + (self.p_compute_w if is_computing else 0.0)
            task_frac = 1.0 if is_computing else 0.0
            return self.thermal_model.advance(
                temp_c, board_power_w, dt_s, self.t_max_c, task_fraction=task_frac
            )

        t0 = temp_c
        over_s = 0.0
        if is_computing:
            rate = self.heat_rate_c_per_s
            t1 = t0 + rate * dt_s
            peak_c = max(t0, t1)
            if rate > 0:
                if t0 >= self.t_max_c:
                    over_s = dt_s
                elif t1 > self.t_max_c:
                    over_s = (t1 - self.t_max_c) / rate
            elif t0 > self.t_max_c:
                over_s = dt_s
            return t1, peak_c, over_s

        rate = self.cool_rate_c_per_s
        t1 = max(self.t_amb_c, t0 - rate * dt_s)
        peak_c = t0
        if rate > 0:
            if t0 > self.t_max_c:
                if t1 >= self.t_max_c:
                    over_s = dt_s
                else:
                    over_s = (t0 - self.t_max_c) / rate
        elif t0 > self.t_max_c:
            over_s = dt_s
        return t1, peak_c, over_s


@dataclass(frozen=True)
class ContactWindow:
    """A single ground-station downlink contact window in seconds and bytes/s."""

    id: str
    start_s: float
    end_s: float
    rate_bytes_per_s: float
    station_id: str | None = None
    capacity_basis: str | None = None

    @property
    def duration_s(self) -> float:
        return max(0.0, self.end_s - self.start_s)

    @property
    def capacity_bytes(self) -> float:
        return self.duration_s * self.rate_bytes_per_s

    def start_utc(self, epoch_utc: str) -> str:
        return offset_s_to_utc(self.start_s, epoch_utc)

    def end_utc(self, epoch_utc: str) -> str:
        return offset_s_to_utc(self.end_s, epoch_utc)

    @classmethod
    def from_dict(cls, data: dict[str, Any], epoch_utc: str) -> ContactWindow:
        if "start_s" in data:
            start_s = float(data["start_s"])
        elif "start_utc" in data:
            start_s = utc_to_offset_s(str(data["start_utc"]), epoch_utc)
        else:
            raise ValueError(f"Window {data.get('id')!r} requires start_s or start_utc")

        if "end_s" in data:
            end_s = float(data["end_s"])
        elif "end_utc" in data:
            end_s = utc_to_offset_s(str(data["end_utc"]), epoch_utc)
        else:
            raise ValueError(f"Window {data.get('id')!r} requires end_s or end_utc")

        if "rate_bytes_per_s" in data:
            rate_bps_bytes = float(data["rate_bytes_per_s"])
        elif "capacity_bytes" in data:
            duration = end_s - start_s
            if duration <= TIME_EPS:
                raise ValueError(
                    f"Window {data.get('id')!r} has non-positive duration with capacity_bytes"
                )
            rate_bps_bytes = float(data["capacity_bytes"]) / duration
        else:
            raise ValueError(
                f"Window {data.get('id')!r} requires rate_bytes_per_s or capacity_bytes"
            )

        return cls(
            id=str(data["id"]),
            start_s=start_s,
            end_s=end_s,
            rate_bytes_per_s=rate_bps_bytes,
            station_id=str(data["station_id"]) if data.get("station_id") is not None else None,
            capacity_basis=(
                str(data["capacity_basis"]) if data.get("capacity_basis") is not None else None
            ),
        )


@dataclass(frozen=True)
class TaskSpec:
    """Immutable specification of an arriving remote-sensing image task."""

    id: str
    arrival_s: float
    deadline_s: float
    raw_bytes: float
    compute_s: float
    proc_bytes: float
    direct_quality_score: float = 1.0
    proc_quality_score: float = 1.0
    direct_quality_passed: bool = True
    proc_quality_passed: bool = True
    proc_transmitted: bool = True
    compute_energy_j: float | None = None
    energy_source_type: str | None = None

    def __post_init__(self) -> None:
        for name in ("arrival_s", "deadline_s", "raw_bytes", "compute_s", "proc_bytes"):
            val = getattr(self, name)
            if not isfinite(val):
                raise ValueError(f"Task {self.id}: {name} must be finite")
        if self.raw_bytes < 0 or self.compute_s < 0 or self.proc_bytes < 0:
            raise ValueError(f"Task {self.id}: bytes and compute_s must be non-negative")
        if not self.proc_transmitted and self.proc_bytes > BYTE_EPS:
            raise ValueError(
                f"Task {self.id}: proc_transmitted=False requires proc_bytes == 0"
            )
        if self.compute_energy_j is not None and (
            not isfinite(self.compute_energy_j) or self.compute_energy_j < 0
        ):
            raise ValueError(f"Task {self.id}: compute_energy_j must be non-negative and finite")

    @property
    def effective_proc_bytes(self) -> float:
        return 0.0 if not self.proc_transmitted else float(self.proc_bytes)

    @classmethod
    def from_dict(cls, data: dict[str, Any], epoch_utc: str) -> TaskSpec:
        if "arrival_s" in data:
            arrival_s = float(data["arrival_s"])
        elif "arrival_utc" in data:
            arrival_s = utc_to_offset_s(str(data["arrival_utc"]), epoch_utc)
        else:
            raise ValueError(f"Task {data.get('id')!r} requires arrival_s or arrival_utc")

        if "deadline_s" in data:
            deadline_s = float(data["deadline_s"])
        elif "deadline_utc" in data:
            deadline_s = utc_to_offset_s(str(data["deadline_utc"]), epoch_utc)
        else:
            raise ValueError(f"Task {data.get('id')!r} requires deadline_s or deadline_utc")

        return cls(
            id=str(data["id"]),
            arrival_s=arrival_s,
            deadline_s=deadline_s,
            raw_bytes=float(data["raw_bytes"]),
            compute_s=float(data["compute_s"]),
            proc_bytes=float(data["proc_bytes"]),
            direct_quality_score=float(data.get("direct_quality_score", 1.0)),
            proc_quality_score=float(data.get("proc_quality_score", 1.0)),
            direct_quality_passed=bool(data.get("direct_quality_passed", True)),
            proc_quality_passed=bool(data.get("proc_quality_passed", True)),
            proc_transmitted=bool(data.get("proc_transmitted", True)),
            compute_energy_j=(
                float(data["compute_energy_j"])
                if data.get("compute_energy_j") is not None
                else None
            ),
            energy_source_type=(
                str(data["energy_source_type"])
                if data.get("energy_source_type") is not None
                else None
            ),
        )


@dataclass(frozen=True)
class Scenario:
    """Complete fixed input scenario for reproducible policy comparisons."""

    scenario_id: str
    epoch_utc: str
    horizon_s: float
    satellite: SatelliteConfig
    windows: tuple[ContactWindow, ...]
    tasks: tuple[TaskSpec, ...]
    provenance: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        parse_utc(self.epoch_utc)
        if not isfinite(self.horizon_s):
            raise ValueError("Scenario horizon_s must be finite")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Scenario:
        epoch_utc = format_utc(parse_utc(str(data.get("epoch_utc", "2026-01-01T00:00:00Z"))))
        if "horizon_s" in data:
            horizon_s = float(data["horizon_s"])
        elif "end_utc" in data:
            horizon_s = utc_to_offset_s(str(data["end_utc"]), epoch_utc)
        else:
            raise ValueError("Scenario requires horizon_s or end_utc")

        sat_raw = dict(data["satellite"])
        if isinstance(sat_raw.get("thermal_model"), dict):
            sat_raw["thermal_model"] = FirstOrderThermalModel(**sat_raw["thermal_model"])
        sat = SatelliteConfig(**sat_raw)
        windows = tuple(
            sorted(
                (ContactWindow.from_dict(w, epoch_utc) for w in data["windows"]),
                key=lambda w: (w.start_s, w.end_s, w.id),
            )
        )
        tasks = tuple(
            sorted(
                (TaskSpec.from_dict(t, epoch_utc) for t in data["tasks"]),
                key=lambda t: (t.arrival_s, t.id),
            )
        )
        provenance = dict(data["provenance"]) if data.get("provenance") is not None else None
        return cls(
            scenario_id=str(data["scenario_id"]),
            epoch_utc=epoch_utc,
            horizon_s=horizon_s,
            satellite=sat,
            windows=windows,
            tasks=tasks,
            provenance=provenance,
        )

    @classmethod
    def from_json(cls, path: str | Path) -> Scenario:
        from .adapters import load_scenario

        return load_scenario(path)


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
    committed_downlink_bytes: float
    horizon_s: float | None = None
    compute_backlog_energy_j: float | None = None


@dataclass(frozen=True)
class TaskRecord:
    """Per-task execution trace exported for Group-A handoff and ledger audit."""

    scenario_id: str
    policy_name: str
    task_id: str
    arrival_utc: str
    deadline_utc: str
    delivery_utc: str | None
    quality_passed: bool
    qualified_on_time: bool
    failure_reason: str | None
    action: str
    status: str
    quality_score: float
    arrival_s: float
    deadline_s: float
    delivery_s: float | None
    raw_bytes: float
    payload_bytes: float
    compressed_bytes: float
    tx_sent_bytes: float
    dropped_unsent_bytes: float
    remaining_bytes: float
    compute_start_s: float | None
    compute_end_s: float | None
    downlink_start_s: float | None
    downlink_end_s: float | None
    finished_s: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ByteLedger:
    """Byte conservation ledger across the full scenario (in bytes)."""

    generated_raw_bytes: float
    compressed_bytes: float
    delivered_bytes: float
    wasted_tx_bytes: float
    dropped_unsent_bytes: float
    remaining_bytes: float

    @property
    def total_transmitted_bytes(self) -> float:
        return self.delivered_bytes + self.wasted_tx_bytes

    @property
    def accounted_bytes(self) -> float:
        return (
            self.compressed_bytes
            + self.delivered_bytes
            + self.wasted_tx_bytes
            + self.dropped_unsent_bytes
            + self.remaining_bytes
        )

    @property
    def balance_error_bytes(self) -> float:
        return self.accounted_bytes - self.generated_raw_bytes


@dataclass(frozen=True)
class TimeLedger:
    """Time accounting across compute and contact windows (in seconds)."""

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
    """Thermal summary across the simulation horizon (in °C and seconds)."""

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
    qualified_delivered_tasks: int
    quality_failed_tasks: int
    failed_tasks: int
    incomplete_tasks: int
    on_time_delivery_rate: float
    qualified_delivery_rate: float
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
            "qualified_delivered_tasks": self.qualified_delivered_tasks,
            "quality_failed_tasks": self.quality_failed_tasks,
            "failed_tasks": self.failed_tasks,
            "incomplete_tasks": self.incomplete_tasks,
            "on_time_delivery_rate": self.on_time_delivery_rate,
            "qualified_delivery_rate": self.qualified_delivery_rate,
            "byte_ledger": {
                **asdict(self.byte_ledger),
                "total_transmitted_bytes": self.byte_ledger.total_transmitted_bytes,
                "balance_error_bytes": self.byte_ledger.balance_error_bytes,
            },
            "time_ledger": asdict(self.time_ledger),
            "energy_ledger": {
                **asdict(self.energy_ledger),
                "total_j": self.energy_ledger.total_j,
                "over_budget_j": self.energy_ledger.over_budget_j,
            },
            "thermal_ledger": asdict(self.thermal_ledger),
        }
