"""Upstream Group-A data adapters (A1 thermal/telemetry, A2 contact windows, A3 task costs)
and declarative bundle manifest loader.

All adapters operate strictly offline using only the Python standard library.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
import json
from math import isfinite
from pathlib import Path
from statistics import median
from typing import Any, Sequence

from .models import (
    BYTE_EPS,
    TIME_EPS,
    ContactWindow,
    FirstOrderThermalModel,
    SatelliteConfig,
    Scenario,
    TaskSpec,
    format_utc,
    parse_utc,
    utc_to_offset_s,
)

VALID_ENERGY_SOURCES = frozenset(
    {"measured_external", "measured_onboard", "estimated", "synthetic"}
)
VALID_ENERGY_POLICIES = frozenset({"measured_only", "use_all", "satellite_model"})


def _parse_bool(raw: str | bool) -> bool:
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise ValueError(f"Invalid boolean token: {raw!r}")


def _resolve_path(base_dir: Path, raw_path: str | Path) -> Path:
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return candidate
    return (base_dir / candidate).resolve()


def _pick_column(fieldnames: Sequence[str], candidates: Sequence[str], label: str) -> str:
    for name in candidates:
        if name in fieldnames:
            return name
    raise ValueError(f"Missing required {label} column; expected one of {list(candidates)}")


# ---------------------------------------------------------------------------
# A1: Telemetry CSV inspector & thermal/power model loader (reserved interface)
# ---------------------------------------------------------------------------


def inspect_a1_telemetry_csv(csv_path: str | Path) -> dict[str, Any]:
    """Read and validate an A1 telemetry time-series CSV.

    Supports both A1's 19-column BUPT-1 cleaned telemetry (`a4_sample.csv` / `telemetry.csv`)
    and Group-A minimum 6-column handoff tables.
    """
    path = Path(csv_path)
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValueError(f"{path}: empty CSV header")
        fields = reader.fieldnames
        dev_col = _pick_column(fields, ("device_id", "device"), "A1 device")
        ts_col = _pick_column(
            fields, ("timestamp_utc", "utc_time", "time_utc"), "A1 UTC timestamp"
        )
        temp_col = _pick_column(
            fields, ("chip_temp_c", "temp_c", "temperature_c"), "A1 temperature"
        )
        pwr_col = _pick_column(
            fields,
            ("estimated_power_w", "estimated_input_power_w", "power_w", "power"),
            "A1 power",
        )
        src_col = _pick_column(fields, ("source", "data_source"), "A1 data source")
        miss_col = _pick_column(
            fields, ("telemetry_missing", "is_missing", "missing"), "A1 missing flag"
        )

        chip_miss_col = "chip_temp_missing" if "chip_temp_missing" in fields else None
        cur_miss_col = "input_current_missing" if "input_current_missing" in fields else None
        surf_col = "surface_temp_c" if "surface_temp_c" in fields else None
        surf_miss_col = "surface_temp_missing" if "surface_temp_missing" in fields else None
        task_act_col = "task_active" if "task_active" in fields else None
        pwr_src_col = "power_source" if "power_source" in fields else None
        exp_col = "experiment_id" if "experiment_id" in fields else None
        wkl_col = "workload" if "workload" in fields else None

        total_rows = 0
        missing_rows = 0
        missing_chip_temp_rows = 0
        missing_power_rows = 0
        missing_surface_temp_rows = 0
        task_active_rows = 0
        devices: set[str] = set()
        sources: set[str] = set()
        power_sources: set[str] = set()
        experiments: set[str] = set()
        workloads: set[str] = set()
        epochs: list[float] = []
        temps: list[float] = []
        powers: list[float] = []
        first_valid_temp_c: float | None = None
        start_utc: str | None = None
        end_utc: str | None = None

        prev_epoch: float | None = None
        for line_no, row in enumerate(reader, start=2):
            total_rows += 1
            dev = row[dev_col].strip()
            if not dev:
                raise ValueError(f"{path}:{line_no}: empty device identifier")
            devices.add(dev)

            ts_norm = format_utc(parse_utc(row[ts_col]))
            cur_epoch = parse_utc(ts_norm).timestamp()
            if prev_epoch is not None and cur_epoch < prev_epoch - TIME_EPS:
                raise ValueError(
                    f"{path}:{line_no}: timestamps must be sorted in non-decreasing UTC order"
                )
            prev_epoch = cur_epoch
            epochs.append(cur_epoch)
            if start_utc is None:
                start_utc = ts_norm
            end_utc = ts_norm

            src = row[src_col].strip()
            if src:
                sources.add(src)
            if pwr_src_col and row[pwr_src_col].strip():
                power_sources.add(row[pwr_src_col].strip())
            if exp_col and row[exp_col].strip():
                experiments.add(row[exp_col].strip())
            if wkl_col and row[wkl_col].strip():
                workloads.add(row[wkl_col].strip())

            row_missing = _parse_bool(row[miss_col])
            temp_raw = row[temp_col].strip()
            pwr_raw = row[pwr_col].strip()

            chip_missing = (
                row_missing
                or (
                    _parse_bool(row[chip_miss_col])
                    if (chip_miss_col and row[chip_miss_col].strip())
                    else False
                )
                or not temp_raw
            )
            pwr_missing = (
                row_missing
                or (
                    _parse_bool(row[cur_miss_col])
                    if (cur_miss_col and row[cur_miss_col].strip())
                    else False
                )
                or not pwr_raw
            )

            if row_missing or chip_missing or pwr_missing:
                missing_rows += 1
            if chip_missing:
                missing_chip_temp_rows += 1
            if pwr_missing:
                missing_power_rows += 1

            if surf_col is not None:
                surf_raw = row[surf_col].strip()
                surf_flag = (
                    _parse_bool(row[surf_miss_col])
                    if (surf_miss_col and row[surf_miss_col].strip())
                    else False
                )
                if row_missing or surf_flag or not surf_raw:
                    missing_surface_temp_rows += 1

            if task_act_col and row[task_act_col].strip():
                if _parse_bool(row[task_act_col]):
                    task_active_rows += 1

            if temp_raw and not chip_missing:
                val_t = float(temp_raw)
                if not isfinite(val_t):
                    raise ValueError(f"{path}:{line_no}: non-finite temperature {temp_raw!r}")
                temps.append(val_t)
                if first_valid_temp_c is None:
                    first_valid_temp_c = val_t
            if pwr_raw and not pwr_missing:
                val_p = float(pwr_raw)
                if not isfinite(val_p) or val_p < 0:
                    raise ValueError(f"{path}:{line_no}: invalid power {pwr_raw!r}")
                powers.append(val_p)

    deltas = [b - a for a, b in zip(epochs, epochs[1:]) if b - a > TIME_EPS]
    granularity_s = median(deltas) if deltas else None

    result: dict[str, Any] = {
        "telemetry_csv": path.name,
        "devices": sorted(devices),
        "data_sources": sorted(sources),
        "total_rows": total_rows,
        "missing_rows": missing_rows,
        "missing_chip_temp_rows": missing_chip_temp_rows,
        "missing_power_rows": missing_power_rows,
        "valid_temp_rows": len(temps),
        "valid_power_rows": len(powers),
        "start_utc": start_utc,
        "end_utc": end_utc,
        "median_step_s": granularity_s,
        "initial_valid_temp_c": first_valid_temp_c,
        "temp_range_c": [min(temps), max(temps)] if temps else None,
        "power_range_w": [min(powers), max(powers)] if powers else None,
        "mean_valid_power_w": round(sum(powers) / len(powers), 6) if powers else None,
    }
    if surf_col is not None:
        result["missing_surface_temp_rows"] = missing_surface_temp_rows
    if task_act_col is not None:
        result["task_active_rows"] = task_active_rows
    if power_sources:
        result["power_sources"] = sorted(power_sources)
    if experiments:
        result["experiments"] = sorted(experiments)
    if workloads:
        result["workloads"] = sorted(workloads)
    return result


def _is_rc_model_entry(obj: Any) -> bool:
    return (
        isinstance(obj, dict)
        and "retention" in obj
        and "power_coeff" in obj
        and "intercept" in obj
    )


def load_a1_satellite_config(
    config_path: str | Path,
    *,
    telemetry_csv_path: str | Path | None = None,
    device: str | None = None,
    overrides: dict[str, Any] | None = None,
) -> tuple[SatelliteConfig, dict[str, Any]]:
    """Load satellite power & thermal parameters from an A1 model JSON.

    Auto-detects three schemas:
    1. A1 Week-2 single-device handoff JSON (`outputs/week2/model.json`)
    2. A1 dual-device BUPT-1 fitted model dictionary (`outputs/model/models.json`)
    3. Synthetic/legacy satellite config JSON (`data/week2/a1_synthetic_thermal.json`)
    """
    path = Path(config_path)
    with path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)

    telemetry_summary: dict[str, Any] | None = None
    if telemetry_csv_path is not None:
        telemetry_summary = inspect_a1_telemetry_csv(telemetry_csv_path)

    ovr = dict(overrides) if overrides else {}
    warnings_list: list[str] = []

    # Branch A: Real A1 fitted first-order RC model (single-device or multi-device map).
    rc_entry: dict[str, Any] | None = None
    dev_id: str | None = None
    if _is_rc_model_entry(raw):
        dev_id = str(raw.get("device", device or "unknown"))
        if device is not None and dev_id != device:
            raise ValueError(
                f"{path}: requested device={device!r}, but single-device model is for {dev_id!r}"
            )
        rc_entry = raw
    elif isinstance(raw, dict) and "satellite" not in raw and raw and all(
        _is_rc_model_entry(v) for v in raw.values()
    ):
        if device is not None:
            if device not in raw:
                raise ValueError(
                    f"{path}: device={device!r} not found; available devices: {sorted(raw.keys())}"
                )
            dev_id = device
        elif (
            telemetry_summary is not None
            and len(telemetry_summary["devices"]) == 1
            and telemetry_summary["devices"][0] in raw
        ):
            dev_id = telemetry_summary["devices"][0]
        elif len(raw) == 1:
            dev_id = next(iter(raw.keys()))
        else:
            raise ValueError(
                f"{path}: multi-device A1 models.json requires `device` parameter; "
                f"available: {sorted(raw.keys())}"
            )
        rc_entry = dict(raw[dev_id])

    if rc_entry is not None:
        assert dev_id is not None
        if telemetry_summary is not None and dev_id not in telemetry_summary["devices"]:
            raise ValueError(
                f"{path}: model device {dev_id!r} does not match telemetry devices "
                f"{telemetry_summary['devices']}"
            )

        if "step_s" in rc_entry and rc_entry["step_s"] is not None:
            step_s = float(rc_entry["step_s"])
        else:
            step_s = float(rc_entry.get("step_minutes", 1.0)) * 60.0

        rc_model = FirstOrderThermalModel(
            retention=float(rc_entry["retention"]),
            power_coeff=float(rc_entry["power_coeff"]),
            intercept=float(rc_entry["intercept"]),
            step_s=step_s,
            task_coeff=float(rc_entry.get("task_coeff", 0.0)),
            device=dev_id,
        )

        # Resolve device idle, active compute, and satellite radio power parameters.
        if "p_idle_w" in ovr and ovr["p_idle_w"] is not None:
            p_idle_w = float(ovr["p_idle_w"])
        elif rc_entry.get("training_power_min_w") is not None:
            p_idle_w = float(rc_entry["training_power_min_w"])
        else:
            p_idle_w = 3.5
            warnings_list.append(
                f"p_idle_w not in A1 {path.name}; defaulted to {p_idle_w} W"
            )

        if "p_compute_w" in ovr and ovr["p_compute_w"] is not None:
            p_compute_w = float(ovr["p_compute_w"])
        elif (
            telemetry_summary is not None
            and telemetry_summary.get("mean_valid_power_w") is not None
        ):
            p_compute_w = max(0.0, float(telemetry_summary["mean_valid_power_w"]) - p_idle_w)
        elif rc_entry.get("training_power_p95_w") is not None:
            p_compute_w = max(0.0, float(rc_entry["training_power_p95_w"]) - p_idle_w)
        else:
            p_compute_w = 4.5

        p_tx_w = float(ovr.get("p_tx_w", 4.0))

        # Resolve initial chip temperature.
        if ovr.get("t_init_c") is not None:
            t_init_c = float(ovr["t_init_c"])
        elif (
            telemetry_summary is not None
            and telemetry_summary["initial_valid_temp_c"] is not None
        ):
            t_init_c = float(telemetry_summary["initial_valid_temp_c"])
        else:
            t_init_c = rc_model.equilibrium_temp_c(p_idle_w)
            warnings_list.append(
                f"t_init_c omitted and no telemetry CSV provided; initialized to idle equilibrium {t_init_c:.2f} C"
            )

        # Resolve chip overheat threshold t_max_c.
        a1_thresh = rc_entry.get("chip_threshold_c")
        if ovr.get("t_max_c") is not None:
            t_max_c = float(ovr["t_max_c"])
            if a1_thresh is None:
                warnings_list.append(
                    f"A1 chip_threshold_c is null for {dev_id} (no public chip threshold); "
                    f"using scenario-configured t_max_c={t_max_c:g} C"
                )
        elif a1_thresh is not None:
            t_max_c = float(a1_thresh)
        else:
            raise ValueError(
                f"{path}: A1 model for {dev_id!r} has chip_threshold_c=null; "
                "specify `t_max_c` in scenario overrides"
            )

        # Check configured board powers against A1 validated training power range.
        p_min = rc_entry.get("training_power_min_w")
        p_max = rc_entry.get("training_power_max_w")
        if p_min is not None and p_max is not None:
            p_min_f, p_max_f = float(p_min), float(p_max)
            active_board_w = p_idle_w + p_compute_w
            if p_idle_w < p_min_f - 1e-9 or p_idle_w > p_max_f + 1e-9:
                warnings_list.append(
                    f"Configured idle power {p_idle_w:g} W is outside A1 {dev_id} "
                    f"training range [{p_min_f:.2f}, {p_max_f:.2f}] W"
                )
            if active_board_w < p_min_f - 1e-9 or active_board_w > p_max_f + 1e-9:
                warnings_list.append(
                    f"Configured active board power (p_idle_w + p_compute_w = {active_board_w:g} W) "
                    f"is outside A1 {dev_id} training range [{p_min_f:.2f}, {p_max_f:.2f}] W"
                )

        sat = SatelliteConfig(
            p_idle_w=p_idle_w,
            p_compute_w=p_compute_w,
            p_tx_w=p_tx_w,
            t_init_c=t_init_c,
            t_amb_c=float(ovr.get("t_amb_c", rc_model.equilibrium_temp_c(p_idle_w))),
            t_max_c=t_max_c,
            heat_rate_c_per_s=0.0,
            cool_rate_c_per_s=0.0,
            initial_energy_j=(
                float(ovr["initial_energy_j"])
                if ovr.get("initial_energy_j") is not None
                else None
            ),
            reserve_energy_j=float(ovr.get("reserve_energy_j", 0.0)),
            nominal_tx_rate_bytes_per_s=float(
                ovr.get("nominal_tx_rate_bytes_per_s", 1_000_000.0)
            ),
            thermal_model=rc_model,
        )

        gap_notes: list[str] = []
        if a1_thresh is None:
            gap_notes.append(
                f"A1 {dev_id} has no public chip overheat threshold (paper 30 C applies to surface sensor)."
            )
        gap_notes.append(
            "A1 telemetry records total board input power (idle + compute) at 1 Hz and does not include satellite RF transmitter power p_tx_w or battery capacity."
        )

        provenance: dict[str, Any] = {
            "config_file": path.name,
            "device_id": dev_id,
            "model_type": "a1_first_order_rc",
            "prediction_step_s": step_s,
            "thermal_parameters": {
                "retention": rc_model.retention,
                "power_coeff": rc_model.power_coeff,
                "intercept": rc_model.intercept,
                "task_coeff": rc_model.task_coeff,
                "idle_equilibrium_c": round(rc_model.equilibrium_temp_c(p_idle_w), 4),
                "active_equilibrium_c": round(
                    rc_model.equilibrium_temp_c(p_idle_w + p_compute_w, task_fraction=1.0), 4
                ),
            },
            "data_source": "bupt1_on_orbit_fitted",
            "experiment": rc_entry.get("experiment"),
            "training_experiments": rc_entry.get("training_experiments"),
            "training_workloads": rc_entry.get("training_workloads"),
            "training_power_range_w": (
                [float(p_min), float(p_max)]
                if (p_min is not None and p_max is not None)
                else None
            ),
            "a1_chip_threshold_c": a1_thresh,
            "upstream_revision": rc_entry.get("revision"),
            "gap_notes": gap_notes,
            "warnings": warnings_list,
        }
        if ovr:
            provenance["scenario_overrides"] = ovr
        if telemetry_summary is not None:
            provenance["telemetry_inspection"] = telemetry_summary
        return sat, provenance

    # Branch B: Legacy / synthetic placeholder satellite config JSON.
    sat_block = dict(raw.get("satellite", raw))
    meta_keys = {
        "schema_version",
        "device_id",
        "prediction_step_s",
        "model_type",
        "data_source",
        "source_note",
        "gap_notes",
        "applicable_devices",
    }
    sat_params = {k: v for k, v in sat_block.items() if k not in meta_keys}
    if isinstance(sat_params.get("thermal_model"), dict):
        sat_params["thermal_model"] = FirstOrderThermalModel(**sat_params["thermal_model"])

    if (
        sat_params.get("t_init_c") is None
        and telemetry_summary is not None
        and telemetry_summary["initial_valid_temp_c"] is not None
    ):
        sat_params["t_init_c"] = float(telemetry_summary["initial_valid_temp_c"])

    applied_overrides: dict[str, Any] = {}
    if ovr:
        for key, val in ovr.items():
            sat_params[key] = val
            applied_overrides[key] = val

    sat = SatelliteConfig(**sat_params)
    provenance = {
        "config_file": path.name,
        "device_id": raw.get("device_id", "unknown"),
        "model_type": raw.get("model_type", "piecewise_linear_rc"),
        "prediction_step_s": raw.get("prediction_step_s"),
        "data_source": raw.get("data_source", "unspecified"),
        "source_note": raw.get("source_note"),
        "gap_notes": raw.get("gap_notes", []),
        "warnings": warnings_list,
    }
    if applied_overrides:
        provenance["scenario_overrides"] = applied_overrides
    if telemetry_summary is not None:
        provenance["telemetry_inspection"] = telemetry_summary
    return sat, provenance


# ---------------------------------------------------------------------------
# A2: Ground-station contact window CSV & metadata adapter
# ---------------------------------------------------------------------------


def load_a2_windows(
    csv_path: str | Path,
    *,
    epoch_utc: str | None = None,
    metadata_path: str | Path | None = None,
    station_id: str | None = None,
    window_ids: Sequence[str] | None = None,
    time_shift_s: float = 0.0,
    capacity_override_bytes: dict[str, float] | float | None = None,
    rate_override_bytes_per_s: float | None = None,
    use_effective_tx_interval: bool = True,
) -> tuple[tuple[ContactWindow, ...], str, dict[str, Any]]:
    """Load A2 contact windows from either the 19-column `windows.csv` or minimal handoff CSV."""
    if capacity_override_bytes is not None and rate_override_bytes_per_s is not None:
        raise ValueError("Specify at most one of capacity_override_bytes or rate_override_bytes_per_s")
    if not isfinite(time_shift_s):
        raise ValueError("time_shift_s must be finite")

    path = Path(csv_path)
    meta_file: Path | None
    if metadata_path is not None:
        meta_file = Path(metadata_path)
    else:
        default_meta = path.parent / "metadata.json"
        meta_file = default_meta if default_meta.is_file() else None

    metadata: dict[str, Any] = {}
    profiles: dict[str, Any] = {}
    if meta_file is not None:
        with meta_file.open("r", encoding="utf-8") as mfh:
            metadata = json.load(mfh)
        profiles = (
            metadata.get("capacity_assumptions_snapshot", {}).get("profiles", {}) or {}
        )

    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValueError(f"{path}: empty CSV header")
        fields = reader.fieldnames
        id_col = "window_id" if "window_id" in fields else None
        st_col = _pick_column(fields, ("station_id", "station", "site"), "A2 station")
        aos_col = _pick_column(fields, ("aos_utc", "start_utc"), "A2 UTC start")
        los_col = _pick_column(fields, ("los_utc", "end_utc"), "A2 UTC end")
        cap_col = _pick_column(fields, ("capacity_bytes", "printable_bytes"), "A2 capacity_bytes")
        prof_col = "link_profile" if "link_profile" in fields else None
        basis_col = "capacity_basis" if "capacity_basis" in fields else None

        raw_rows = list(reader)

    total_rows_read = len(raw_rows)
    filtered_rows: list[tuple[str, dict[str, str]]] = []
    for idx, row in enumerate(raw_rows, start=1):
        win_id = row[id_col].strip() if id_col and row[id_col].strip() else f"W{idx:04d}"
        row_station = row[st_col].strip()
        if station_id is not None and row_station != station_id:
            continue
        filtered_rows.append((win_id, row))

    if window_ids is not None:
        wanted = set(window_ids)
        present = {wid for wid, _ in filtered_rows}
        missing = sorted(wanted - present)
        if missing:
            raise ValueError(f"{path}: requested window_ids not found: {missing}")
        filtered_rows = [(wid, row) for wid, row in filtered_rows if wid in wanted]

    if not filtered_rows:
        raise ValueError(f"{path}: no contact windows matched filter criteria")

    if epoch_utc is None:
        sim_start = metadata.get("simulation_window", {}).get("start_utc")
        if sim_start and window_ids is None and abs(time_shift_s) <= TIME_EPS:
            epoch_norm = format_utc(parse_utc(str(sim_start)))
        else:
            earliest_aos = min(parse_utc(row[aos_col]) for _, row in filtered_rows)
            epoch_norm = format_utc(earliest_aos)
    else:
        epoch_norm = format_utc(parse_utc(epoch_utc))

    windows_list: list[ContactWindow] = []
    skipped_zero_cap = 0
    stations_used: set[str] = set()

    for win_id, row in filtered_rows:
        row_station = row[st_col].strip()
        stations_used.add(row_station)
        aos_s = utc_to_offset_s(row[aos_col], epoch_norm)
        los_s = utc_to_offset_s(row[los_col], epoch_norm)
        if los_s <= aos_s + TIME_EPS:
            raise ValueError(f"{path}: window {win_id} has los_utc <= aos_utc")

        prof_name = row[prof_col].strip() if prof_col and row[prof_col].strip() else None
        prof_cfg = profiles.get(prof_name, {}) if prof_name else {}

        if use_effective_tx_interval and prof_cfg:
            setup_s = float(prof_cfg.get("setup_overhead_s", 0.0))
            teardown_s = float(prof_cfg.get("teardown_overhead_s", 0.0))
            start_s = aos_s + setup_s
            end_s = los_s - teardown_s
        else:
            start_s = aos_s
            end_s = los_s

        start_s += time_shift_s
        end_s += time_shift_s

        raw_cap = float(row[cap_col])
        if not isfinite(raw_cap) or raw_cap < 0:
            raise ValueError(f"{path}: window {win_id} has invalid capacity_bytes={row[cap_col]!r}")

        dur_s = end_s - start_s
        has_override = (
            (isinstance(capacity_override_bytes, dict) and win_id in capacity_override_bytes)
            or isinstance(capacity_override_bytes, (int, float))
            or rate_override_bytes_per_s is not None
        )
        if dur_s <= TIME_EPS or (raw_cap <= BYTE_EPS and not has_override):
            skipped_zero_cap += 1
            continue

        if basis_col and row[basis_col].strip():
            base_basis = row[basis_col].strip()
        elif prof_name:
            model_name = prof_cfg.get("model", "link_profile")
            base_basis = f"A2:{prof_name}({model_name})"
        else:
            base_basis = "A2:csv_capacity_bytes"

        if isinstance(capacity_override_bytes, dict) and win_id in capacity_override_bytes:
            cap_bytes = float(capacity_override_bytes[win_id])
            if cap_bytes <= 0:
                raise ValueError(f"capacity_override_bytes[{win_id!r}] must be positive")
            rate_bps_bytes = cap_bytes / dur_s
            basis = f"{base_basis}; subchannel_quota_override={cap_bytes:g}B"
        elif isinstance(capacity_override_bytes, (int, float)):
            cap_bytes = float(capacity_override_bytes)
            if cap_bytes <= 0:
                raise ValueError("capacity_override_bytes must be positive")
            rate_bps_bytes = cap_bytes / dur_s
            basis = f"{base_basis}; subchannel_quota_override={cap_bytes:g}B"
        elif rate_override_bytes_per_s is not None:
            rate_bps_bytes = float(rate_override_bytes_per_s)
            if rate_bps_bytes <= 0:
                raise ValueError("rate_override_bytes_per_s must be positive")
            cap_bytes = rate_bps_bytes * dur_s
            basis = f"{base_basis}; subchannel_rate_override={rate_bps_bytes:g}B/s"
        else:
            cap_bytes = raw_cap
            rate_bps_bytes = cap_bytes / dur_s
            basis = base_basis

        if abs(time_shift_s) > TIME_EPS:
            basis = f"{basis}; time_shift_s={time_shift_s:+g}s"

        windows_list.append(
            ContactWindow(
                id=win_id,
                start_s=start_s,
                end_s=end_s,
                rate_bytes_per_s=rate_bps_bytes,
                station_id=row_station,
                capacity_basis=basis,
            )
        )

    windows_sorted = tuple(sorted(windows_list, key=lambda w: (w.start_s, w.end_s, w.id)))
    for prev_w, cur_w in zip(windows_sorted, windows_sorted[1:]):
        if cur_w.start_s < prev_w.end_s - TIME_EPS:
            raise ValueError(
                f"{path}: overlapping windows {prev_w.id} and {cur_w.id} "
                f"(filter by station_id for single-transceiver replay)"
            )

    provenance: dict[str, Any] = {
        "windows_csv": path.name,
        "metadata_file": meta_file.name if meta_file is not None else None,
        "total_rows_read": total_rows_read,
        "active_windows_loaded": len(windows_sorted),
        "skipped_zero_capacity_windows": skipped_zero_cap,
        "stations": sorted(stations_used),
        "window_ids": [w.id for w in windows_sorted],
        "time_shift_s": time_shift_s,
        "total_capacity_bytes": round(sum(w.capacity_bytes for w in windows_sorted), 6),
    }
    if metadata:
        provenance["geometry_source"] = metadata.get("geometry_source")
        provenance["orbit_input"] = metadata.get("orbit_input")
        provenance["upstream_git_commit"] = metadata.get("git_commit")
    return windows_sorted, epoch_norm, provenance


# ---------------------------------------------------------------------------
# A3: Remote-sensing task cost CSV & metadata adapter
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class A3PairedTaskProfile:
    """Validated pair of (direct downlink, onboard processing) measurements for one A3 sample."""

    task_id: str
    run_id: str | None
    direct_mode: str
    proc_mode: str
    raw_bytes: float
    proc_bytes: float
    proc_transmitted: bool
    direct_latency_s: float
    compute_s: float
    direct_quality_score: float
    proc_quality_score: float
    direct_quality_passed: bool
    proc_quality_passed: bool
    direct_energy_j: float | None
    proc_energy_j: float | None
    energy_source_type: str | None
    gt_target_count: int | None = None


def load_a3_task_profiles(
    csv_path: str | Path,
    *,
    metadata_path: str | Path | None = None,
    direct_mode: str | None = None,
    proc_mode: str | None = None,
    quality_threshold: float = 0.5,
) -> tuple[dict[str, A3PairedTaskProfile], dict[str, Any]]:
    """Load and pair A3 task costs from `task_costs.csv` (or minimal Group-A task CSV)."""
    if not isfinite(quality_threshold) or not (0.0 <= quality_threshold <= 1.0):
        raise ValueError("quality_threshold must be within [0.0, 1.0]")

    path = Path(csv_path)
    meta_file: Path | None
    if metadata_path is not None:
        meta_file = Path(metadata_path)
    else:
        default_meta = path.parent / "device_and_run_metadata.json"
        meta_file = default_meta if default_meta.is_file() else None

    metadata: dict[str, Any] = {}
    if meta_file is not None:
        with meta_file.open("r", encoding="utf-8") as mfh:
            metadata = json.load(mfh)

    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValueError(f"{path}: empty CSV header")
        fields = reader.fieldnames
        tid_col = _pick_column(fields, ("task_id", "sample_id"), "A3 task_id")
        mode_col = _pick_column(fields, ("processing_mode", "path_id", "mode"), "A3 mode")
        in_col = _pick_column(fields, ("input_bytes", "raw_bytes"), "A3 input_bytes")
        out_col = _pick_column(fields, ("output_bytes", "payload_bytes"), "A3 output_bytes")
        lat_col = _pick_column(fields, ("latency_s", "compute_s"), "A3 latency_s")
        q_score_col = (
            "quality_f1"
            if "quality_f1" in fields
            else ("quality_score" if "quality_score" in fields else None)
        )
        q_pass_col = "quality_passed" if "quality_passed" in fields else None
        if q_score_col is None and q_pass_col is None:
            raise ValueError(f"{path}: requires quality_f1, quality_score, or quality_passed column")

        tx_col = "transmitted" if "transmitted" in fields else None
        run_col = "run_id" if "run_id" in fields else None
        gt_col = "gt_target_count" if "gt_target_count" in fields else None
        energy_col = "energy_j" if "energy_j" in fields else None
        esrc_col = "energy_source_type" if "energy_source_type" in fields else None

        raw_rows = list(reader)

    if not raw_rows:
        raise ValueError(f"{path}: CSV contains no task rows")

    observed_modes = sorted({row[mode_col].strip() for row in raw_rows if row[mode_col].strip()})
    if direct_mode is None or proc_mode is None:
        pipelines = metadata.get("protocol", {}).get("pipelines", [])
        if isinstance(pipelines, list) and len(pipelines) == 2:
            d_candidates = [
                p["path_id"] for p in pipelines if p.get("type") == "direct_downlink"
            ]
            p_candidates = [
                p["path_id"]
                for p in pipelines
                if p.get("type") in ("onboard_compress", "onboard_filter")
            ]
            if direct_mode is None and len(d_candidates) == 1:
                direct_mode = str(d_candidates[0])
            if proc_mode is None and len(p_candidates) == 1:
                proc_mode = str(p_candidates[0])

        if direct_mode is None or proc_mode is None:
            if len(observed_modes) == 2:
                d_guess = [m for m in observed_modes if m.lower().startswith("direct")]
                if len(d_guess) == 1:
                    direct_mode = direct_mode or d_guess[0]
                    proc_mode = proc_mode or [m for m in observed_modes if m != direct_mode][0]

        if direct_mode is None or proc_mode is None:
            raise ValueError(
                f"{path}: could not auto-infer (direct_mode, proc_mode) from modes {observed_modes}; "
                "please specify them explicitly"
            )

    grouped: dict[str, dict[str, dict[str, str]]] = {}
    task_order: list[str] = []
    for line_no, row in enumerate(raw_rows, start=2):
        tid = row[tid_col].strip()
        mode = row[mode_col].strip()
        if not tid or not mode:
            raise ValueError(f"{path}:{line_no}: empty task_id or processing_mode")
        if mode not in (direct_mode, proc_mode):
            continue
        if tid not in grouped:
            grouped[tid] = {}
            task_order.append(tid)
        if mode in grouped[tid]:
            raise ValueError(f"{path}:{line_no}: duplicate row for ({tid!r}, {mode!r})")
        grouped[tid][mode] = row

    if not grouped:
        raise ValueError(
            f"{path}: no rows matched direct_mode={direct_mode!r}, proc_mode={proc_mode!r}"
        )

    profiles: dict[str, A3PairedTaskProfile] = {}
    energy_sources: set[str] = set()
    run_ids: set[str] = set()

    def _eval_quality(row: dict[str, str]) -> tuple[float, bool]:
        if q_score_col is not None and row[q_score_col].strip():
            score = float(row[q_score_col])
            if not isfinite(score):
                raise ValueError(f"Non-finite quality score: {row[q_score_col]!r}")
            passed = (
                _parse_bool(row[q_pass_col])
                if (q_pass_col is not None and row[q_pass_col].strip())
                else (score >= quality_threshold - 1e-12)
            )
            return score, passed
        assert q_pass_col is not None
        passed = _parse_bool(row[q_pass_col])
        return (1.0 if passed else 0.0), passed

    def _parse_energy(row: dict[str, str]) -> tuple[float | None, str | None]:
        e_val: float | None = None
        if energy_col is not None and row[energy_col].strip():
            e_val = float(row[energy_col])
            if not isfinite(e_val) or e_val < 0:
                raise ValueError(f"Invalid energy_j: {row[energy_col]!r}")
        e_src: str | None = None
        if esrc_col is not None and row[esrc_col].strip():
            e_src = row[esrc_col].strip()
            if e_src not in VALID_ENERGY_SOURCES:
                raise ValueError(
                    f"Unsupported energy_source_type={e_src!r}; expected one of {sorted(VALID_ENERGY_SOURCES)}"
                )
            energy_sources.add(e_src)
        return e_val, e_src

    for tid in task_order:
        pair = grouped[tid]
        if set(pair.keys()) != {direct_mode, proc_mode}:
            missing = {direct_mode, proc_mode} - set(pair.keys())
            raise ValueError(f"{path}: task {tid!r} is missing mode(s) {sorted(missing)}")

        d_row = pair[direct_mode]
        p_row = pair[proc_mode]

        d_in = float(d_row[in_col])
        d_out = float(d_row[out_col])
        p_in = float(p_row[in_col])
        p_out = float(p_row[out_col])
        if abs(d_in - p_in) > BYTE_EPS:
            raise ValueError(f"{path}: task {tid!r} input_bytes mismatch ({d_in} vs {p_in})")
        if abs(d_out - d_in) > BYTE_EPS:
            raise ValueError(
                f"{path}: task {tid!r} direct output_bytes ({d_out}) != input_bytes ({d_in})"
            )

        d_tx = _parse_bool(d_row[tx_col]) if (tx_col and d_row[tx_col].strip()) else True
        if not d_tx:
            raise ValueError(f"{path}: task {tid!r} direct mode must have transmitted=True")
        p_tx = _parse_bool(p_row[tx_col]) if (tx_col and p_row[tx_col].strip()) else True
        if not p_tx and p_out > BYTE_EPS:
            raise ValueError(
                f"{path}: task {tid!r} has transmitted=False with non-zero output_bytes={p_out}"
            )

        d_lat = float(d_row[lat_col])
        p_lat = float(p_row[lat_col])
        if not (isfinite(d_lat) and isfinite(p_lat)) or d_lat < 0 or p_lat < 0:
            raise ValueError(f"{path}: task {tid!r} has negative or non-finite latency_s")

        d_qscore, d_qpass = _eval_quality(d_row)
        p_qscore, p_qpass = _eval_quality(p_row)

        d_ej, d_esrc = _parse_energy(d_row)
        p_ej, p_esrc = _parse_energy(p_row)
        if d_esrc and p_esrc and d_esrc != p_esrc:
            raise ValueError(
                f"{path}: task {tid!r} has conflicting energy_source_type ({d_esrc} vs {p_esrc})"
            )

        gt_count: int | None = None
        if gt_col and d_row[gt_col].strip():
            gt_count = int(d_row[gt_col])
            if p_row[gt_col].strip() and int(p_row[gt_col]) != gt_count:
                raise ValueError(f"{path}: task {tid!r} gt_target_count mismatch between modes")

        run_id = d_row[run_col].strip() if (run_col and d_row[run_col].strip()) else None
        if run_id:
            run_ids.add(run_id)

        profiles[tid] = A3PairedTaskProfile(
            task_id=tid,
            run_id=run_id,
            direct_mode=direct_mode,
            proc_mode=proc_mode,
            raw_bytes=d_in,
            proc_bytes=p_out,
            proc_transmitted=p_tx,
            direct_latency_s=d_lat,
            compute_s=p_lat,
            direct_quality_score=d_qscore,
            proc_quality_score=p_qscore,
            direct_quality_passed=d_qpass,
            proc_quality_passed=p_qpass,
            direct_energy_j=d_ej,
            proc_energy_j=p_ej,
            energy_source_type=p_esrc or d_esrc,
            gt_target_count=gt_count,
        )

    provenance: dict[str, Any] = {
        "task_costs_csv": path.name,
        "metadata_file": meta_file.name if meta_file is not None else None,
        "run_ids": sorted(run_ids),
        "direct_mode": direct_mode,
        "proc_mode": proc_mode,
        "paired_task_count": len(profiles),
        "quality_threshold": quality_threshold,
        "direct_qualified_count": sum(1 for p in profiles.values() if p.direct_quality_passed),
        "proc_qualified_count": sum(1 for p in profiles.values() if p.proc_quality_passed),
        "energy_source_types": sorted(energy_sources) if energy_sources else ["none"],
        "total_raw_bytes": sum(p.raw_bytes for p in profiles.values()),
        "total_proc_bytes": sum(p.proc_bytes for p in profiles.values()),
    }
    if metadata:
        provenance["dataset_snapshot"] = metadata.get("dataset_snapshot")
        provenance["evaluator_snapshot"] = {
            k: metadata["evaluator_snapshot"].get(k)
            for k in ("task_type", "backend", "model_path", "conf_threshold", "iou_threshold")
            if "evaluator_snapshot" in metadata
        }
        provenance["device_hardware"] = metadata.get("device", {}).get("hardware_model")
        provenance["upstream_git_commit"] = metadata.get("git_commit")
    return profiles, provenance


def instantiate_tasks_from_a3(
    profiles: dict[str, A3PairedTaskProfile],
    task_schedule: Sequence[dict[str, Any]],
    *,
    epoch_utc: str,
    energy_policy: str = "measured_only",
) -> tuple[tuple[TaskSpec, ...], dict[str, Any]]:
    """Bind static A3 paired task profiles onto a scenario timeline (`arrival`, `deadline`)."""
    if energy_policy not in VALID_ENERGY_POLICIES:
        raise ValueError(
            f"Unsupported energy_policy={energy_policy!r}; expected one of {sorted(VALID_ENERGY_POLICIES)}"
        )

    specs: list[TaskSpec] = []
    used_a3_energy_count = 0
    fallback_sat_power_count = 0

    for entry in task_schedule:
        src_id = str(entry.get("source_task_id") or entry["task_id"])
        if src_id not in profiles:
            raise ValueError(f"Scheduled source_task_id={src_id!r} not found in A3 profiles")
        prof = profiles[src_id]
        task_id = str(entry.get("id") or src_id)

        if "arrival_s" in entry:
            arrival_s = float(entry["arrival_s"])
        elif "arrival_utc" in entry:
            arrival_s = utc_to_offset_s(str(entry["arrival_utc"]), epoch_utc)
        else:
            raise ValueError(f"Schedule entry for {task_id!r} requires arrival_s or arrival_utc")

        if "deadline_s" in entry:
            deadline_s = float(entry["deadline_s"])
        elif "deadline_utc" in entry:
            deadline_s = utc_to_offset_s(str(entry["deadline_utc"]), epoch_utc)
        else:
            raise ValueError(f"Schedule entry for {task_id!r} requires deadline_s or deadline_utc")

        comp_energy_j: float | None = None
        if energy_policy == "use_all" and prof.proc_energy_j is not None:
            comp_energy_j = prof.proc_energy_j
            used_a3_energy_count += 1
        elif (
            energy_policy == "measured_only"
            and prof.proc_energy_j is not None
            and prof.energy_source_type in ("measured_external", "measured_onboard")
        ):
            comp_energy_j = prof.proc_energy_j
            used_a3_energy_count += 1
        else:
            fallback_sat_power_count += 1

        specs.append(
            TaskSpec(
                id=task_id,
                arrival_s=arrival_s,
                deadline_s=deadline_s,
                raw_bytes=prof.raw_bytes,
                compute_s=prof.compute_s,
                proc_bytes=prof.proc_bytes,
                direct_quality_score=prof.direct_quality_score,
                proc_quality_score=prof.proc_quality_score,
                direct_quality_passed=prof.direct_quality_passed,
                proc_quality_passed=prof.proc_quality_passed,
                proc_transmitted=prof.proc_transmitted,
                compute_energy_j=comp_energy_j,
                energy_source_type=prof.energy_source_type,
            )
        )

    tasks_sorted = tuple(sorted(specs, key=lambda t: (t.arrival_s, t.id)))
    schedule_meta = {
        "scheduled_task_count": len(tasks_sorted),
        "energy_policy": energy_policy,
        "tasks_using_a3_energy_j": used_a3_energy_count,
        "tasks_using_satellite_power_model": fallback_sat_power_count,
        "schedule_source": "scenario_configured_timeline",
    }
    return tasks_sorted, schedule_meta


# ---------------------------------------------------------------------------
# Unified Scenario / Bundle Manifest Loader
# ---------------------------------------------------------------------------


def load_scenario(path: str | Path) -> Scenario:
    """Load either an inline Scenario JSON or a Group-A upstream bundle manifest JSON."""
    file_path = Path(path).resolve()
    with file_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)

    if data.get("manifest_type") != "group_a_bundle" and "upstream" not in data:
        return Scenario.from_dict(data)

    base_dir = file_path.parent
    upstream = data["upstream"]

    # 1. Load A1 thermal & power configuration (or reserved synthetic placeholder).
    a1_cfg = upstream["a1"]
    a1_telem_path = (
        _resolve_path(base_dir, a1_cfg["telemetry_csv"])
        if a1_cfg.get("telemetry_csv")
        else None
    )
    satellite, a1_prov = load_a1_satellite_config(
        _resolve_path(base_dir, a1_cfg["config_file"]),
        telemetry_csv_path=a1_telem_path,
        device=a1_cfg.get("device"),
        overrides=a1_cfg.get("overrides"),
    )

    # 2. Load A2 contact windows.
    a2_cfg = upstream["a2"]
    a2_meta_path = (
        _resolve_path(base_dir, a2_cfg["metadata_file"])
        if a2_cfg.get("metadata_file")
        else None
    )
    explicit_epoch = str(data["epoch_utc"]) if data.get("epoch_utc") else None
    windows, epoch_utc, a2_prov = load_a2_windows(
        _resolve_path(base_dir, a2_cfg["windows_csv"]),
        epoch_utc=explicit_epoch,
        metadata_path=a2_meta_path,
        station_id=a2_cfg.get("station_id"),
        window_ids=a2_cfg.get("window_ids"),
        time_shift_s=float(a2_cfg.get("time_shift_s", 0.0)),
        capacity_override_bytes=a2_cfg.get("capacity_override_bytes"),
        rate_override_bytes_per_s=a2_cfg.get("rate_override_bytes_per_s"),
        use_effective_tx_interval=bool(a2_cfg.get("use_effective_tx_interval", True)),
    )

    if "horizon_s" in data:
        horizon_s = float(data["horizon_s"])
    elif "end_utc" in data:
        horizon_s = utc_to_offset_s(str(data["end_utc"]), epoch_utc)
    else:
        raise ValueError(f"{file_path}: bundle manifest requires horizon_s or end_utc")

    # 3. Load A3 task cost profiles and bind onto scenario timeline.
    a3_cfg = upstream["a3"]
    a3_meta_path = (
        _resolve_path(base_dir, a3_cfg["metadata_file"])
        if a3_cfg.get("metadata_file")
        else None
    )
    profiles, a3_prov = load_a3_task_profiles(
        _resolve_path(base_dir, a3_cfg["task_costs_csv"]),
        metadata_path=a3_meta_path,
        direct_mode=a3_cfg.get("direct_mode"),
        proc_mode=a3_cfg.get("proc_mode"),
        quality_threshold=float(a3_cfg.get("quality_threshold", 0.5)),
    )
    tasks, sched_prov = instantiate_tasks_from_a3(
        profiles,
        data["task_schedule"],
        epoch_utc=epoch_utc,
        energy_policy=str(a3_cfg.get("energy_policy", "measured_only")),
    )

    provenance = {
        "manifest_file": file_path.name,
        "description": data.get("description"),
        "a1_thermal_and_power": a1_prov,
        "a2_contact_windows": a2_prov,
        "a3_task_measurements": {**a3_prov, **sched_prov},
    }
    if data.get("notes"):
        provenance["notes"] = data["notes"]

    return Scenario(
        scenario_id=str(data["scenario_id"]),
        epoch_utc=epoch_utc,
        horizon_s=horizon_s,
        satellite=satellite,
        windows=windows,
        tasks=tasks,
        provenance=provenance,
    )
