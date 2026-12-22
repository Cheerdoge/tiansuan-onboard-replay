"""Verify full unscaled ingestion of upstream A2 and A3 delivery tables and A1 reserved interface."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from tiansuan_replay.adapters import (  # noqa: E402
    instantiate_tasks_from_a3,
    load_a1_satellite_config,
    load_a2_windows,
    load_a3_task_profiles,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify full unscaled A4 ingestion of A2 windows, A3 task_costs, and A1 placeholder."
    )
    parser.add_argument(
        "--a2-windows",
        type=Path,
        default=ROOT_DIR / "data" / "upstream" / "a2_iss_bj_3d" / "windows.csv",
        help="Path to A2 windows.csv.",
    )
    parser.add_argument(
        "--a3-costs",
        type=Path,
        default=ROOT_DIR / "data" / "upstream" / "a3_run_a3" / "task_costs.csv",
        help="Path to A3 task_costs.csv.",
    )
    parser.add_argument(
        "--a1-config",
        type=Path,
        default=ROOT_DIR / "data" / "week2" / "a1_synthetic_thermal.json",
        help="Path to A1 thermal config JSON.",
    )
    parser.add_argument(
        "--a1-telemetry",
        type=Path,
        default=ROOT_DIR / "data" / "week2" / "a1_telemetry_placeholder.csv",
        help="Path to A1 telemetry CSV.",
    )
    parser.add_argument(
        "--quality-threshold",
        type=float,
        default=0.6,
        help="Task quality F1 threshold for qualification check.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT_DIR / "outputs" / "upstream_verification" / "verification_report.json",
        help="Output JSON report path.",
    )
    args = parser.parse_args()

    sat, a1_prov = load_a1_satellite_config(
        args.a1_config, telemetry_csv_path=args.a1_telemetry
    )
    windows, epoch_utc, a2_prov = load_a2_windows(args.a2_windows)
    profiles, a3_prov = load_a3_task_profiles(
        args.a3_costs, quality_threshold=args.quality_threshold
    )

    # Check all three energy_policy branches across all 20 frozen A3 tasks.
    dummy_schedule = [
        {"task_id": tid, "arrival_s": idx * 10.0, "deadline_s": 3600.0}
        for idx, tid in enumerate(profiles.keys())
    ]
    energy_branches = {}
    for branch in ("measured_only", "use_all", "satellite_model"):
        specs, sched_meta = instantiate_tasks_from_a3(
            profiles, dummy_schedule, epoch_utc=epoch_utc, energy_policy=branch
        )
        energy_branches[branch] = {
            **sched_meta,
            "total_task_compute_energy_j_if_present": sum(
                t.compute_energy_j for t in specs if t.compute_energy_j is not None
            ),
        }

    degraded_tasks = [
        {
            "task_id": p.task_id,
            "direct_f1": p.direct_quality_score,
            "proc_f1": p.proc_quality_score,
            "direct_passed": p.direct_quality_passed,
            "proc_passed": p.proc_quality_passed,
        }
        for p in profiles.values()
        if p.direct_quality_passed and not p.proc_quality_passed
    ]

    report = {
        "epoch_utc": epoch_utc,
        "a1_check": {
            "t_init_c": sat.t_init_c,
            "energy_budget_j": sat.energy_budget_j,
            "provenance": a1_prov,
        },
        "a2_check": a2_prov,
        "a3_check": {
            **a3_prov,
            "quality_degraded_under_compression": degraded_tasks,
            "energy_policy_branches": energy_branches,
        },
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False)

    print(f"A1 loaded: device={a1_prov['device_id']} source={a1_prov['data_source']} t_init_c={sat.t_init_c} C")
    print(
        f"A2 loaded: {a2_prov['active_windows_loaded']}/{a2_prov['total_rows_read']} windows, "
        f"stations={a2_prov['stations']}, total_capacity={a2_prov['total_capacity_bytes']:.0f} B"
    )
    print(
        f"A3 loaded: {a3_prov['paired_task_count']} paired tasks "
        f"({a3_prov['direct_mode']} vs {a3_prov['proc_mode']}), "
        f"raw={a3_prov['total_raw_bytes']:.0f} B -> proc={a3_prov['total_proc_bytes']:.0f} B, "
        f"qualified(F1>={args.quality_threshold:g}): direct={a3_prov['direct_qualified_count']} "
        f"proc={a3_prov['proc_qualified_count']}"
    )
    print(f"Saved verification report to: {args.out}")


if __name__ == "__main__":
    main()
