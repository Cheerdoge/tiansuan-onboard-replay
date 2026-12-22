"""Replay one or more scenarios and export Group-A handoff tables and policy comparisons."""

from __future__ import annotations

import argparse
import csv
from dataclasses import fields
import json
from pathlib import Path
import sys
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from tiansuan_replay import ReplaySimulator, Scenario, SimulationResult, TaskRecord  # noqa: E402
from tiansuan_replay.policies import (  # noqa: E402
    DirectDownlinkPolicy,
    JointPolicy,
    OfflineOraclePolicy,
    ProcessThenDownlinkPolicy,
    ThermalBatteryOnlyPolicy,
    WindowOnlyPolicy,
)

COMPARISON_COLUMNS = (
    "scenario_id",
    "policy_name",
    "total_tasks",
    "qualified_delivered_tasks",
    "qualified_delivery_rate",
    "delivered_tasks",
    "on_time_delivery_rate",
    "quality_failed_tasks",
    "deadline_missed_tasks",
    "incomplete_tasks",
    "generated_raw_bytes",
    "delivered_bytes",
    "compressed_bytes",
    "wasted_tx_bytes",
    "dropped_unsent_bytes",
    "remaining_bytes",
    "balance_error_bytes",
    "compute_active_s",
    "tx_active_s",
    "window_total_s",
    "energy_idle_j",
    "energy_compute_j",
    "energy_tx_j",
    "energy_total_j",
    "energy_budget_j",
    "energy_over_budget_j",
    "peak_temp_c",
    "over_temp_s",
)


def _fmt_interval(start: float | None, end: float | None) -> str:
    if start is None or end is None:
        return "-"
    return f"[{start:g}, {end:g}]"


def _write_task_csv(path: Path, records: list[TaskRecord] | tuple[TaskRecord, ...]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=[field.name for field in fields(TaskRecord)])
        writer.writeheader()
        writer.writerows(r.to_dict() for r in records)


def _comparison_row(res: SimulationResult) -> dict[str, Any]:
    return {
        "scenario_id": res.scenario_id,
        "policy_name": res.policy_name,
        "total_tasks": res.total_tasks,
        "qualified_delivered_tasks": res.qualified_delivered_tasks,
        "qualified_delivery_rate": round(res.qualified_delivery_rate, 6),
        "delivered_tasks": res.delivered_tasks,
        "on_time_delivery_rate": round(res.on_time_delivery_rate, 6),
        "quality_failed_tasks": res.quality_failed_tasks,
        "deadline_missed_tasks": res.failed_tasks,
        "incomplete_tasks": res.incomplete_tasks,
        "generated_raw_bytes": round(res.byte_ledger.generated_raw_bytes, 3),
        "delivered_bytes": round(res.byte_ledger.delivered_bytes, 3),
        "compressed_bytes": round(res.byte_ledger.compressed_bytes, 3),
        "wasted_tx_bytes": round(res.byte_ledger.wasted_tx_bytes, 3),
        "dropped_unsent_bytes": round(res.byte_ledger.dropped_unsent_bytes, 3),
        "remaining_bytes": round(res.byte_ledger.remaining_bytes, 3),
        "balance_error_bytes": round(res.byte_ledger.balance_error_bytes, 9),
        "compute_active_s": round(res.time_ledger.compute_active_s, 6),
        "tx_active_s": round(res.time_ledger.tx_active_s, 6),
        "window_total_s": round(res.time_ledger.window_total_s, 6),
        "energy_idle_j": round(res.energy_ledger.idle_j, 4),
        "energy_compute_j": round(res.energy_ledger.compute_j, 4),
        "energy_tx_j": round(res.energy_ledger.tx_j, 4),
        "energy_total_j": round(res.energy_ledger.total_j, 4),
        "energy_budget_j": res.energy_ledger.budget_j,
        "energy_over_budget_j": round(res.energy_ledger.over_budget_j, 4),
        "peak_temp_c": round(res.thermal_ledger.peak_temp_c, 4),
        "over_temp_s": round(res.thermal_ledger.over_temp_s, 4),
    }


def _write_comparison_csv(path: Path, results: list[SimulationResult]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(COMPARISON_COLUMNS))
        writer.writeheader()
        writer.writerows(_comparison_row(r) for r in results)


def _print_comparison(scenario: Scenario, results: list[SimulationResult], *, show_trace: bool) -> None:
    win_cap = sum(w.capacity_bytes for w in scenario.windows)
    print(
        f"Scenario: {scenario.scenario_id}  (epoch={scenario.epoch_utc}, "
        f"horizon={scenario.horizon_s:g}s, windows={len(scenario.windows)}, "
        f"total_window_capacity={win_cap:.0f} B)"
    )
    col_w = 23
    header = f"{'Metric':<32}" + "".join(f"{r.policy_name:>{col_w}}" for r in results)
    print("=" * len(header))
    print(header)
    print("-" * len(header))

    rows = [
        (
            "Qualified & on-time",
            [
                f"{r.qualified_delivered_tasks}/{r.total_tasks} ({r.qualified_delivery_rate * 100:.1f}%)"
                for r in results
            ],
        ),
        (
            "On-time delivered (all)",
            [
                f"{r.delivered_tasks}/{r.total_tasks} ({r.on_time_delivery_rate * 100:.1f}%)"
                for r in results
            ],
        ),
        (
            "Fail: quality / ddl / horizon",
            [
                f"{r.quality_failed_tasks} / {r.failed_tasks} / {r.incomplete_tasks}"
                for r in results
            ],
        ),
        (
            "Generated raw (B)",
            [f"{r.byte_ledger.generated_raw_bytes:.0f}" for r in results],
        ),
        (
            "Delivered (B)",
            [f"{r.byte_ledger.delivered_bytes:.0f}" for r in results],
        ),
        (
            "Compressed away (B)",
            [f"{r.byte_ledger.compressed_bytes:.0f}" for r in results],
        ),
        (
            "Wasted tx (B)",
            [f"{r.byte_ledger.wasted_tx_bytes:.0f}" for r in results],
        ),
        (
            "Dropped unsent (B)",
            [f"{r.byte_ledger.dropped_unsent_bytes:.0f}" for r in results],
        ),
        (
            "Remaining (B)",
            [f"{r.byte_ledger.remaining_bytes:.0f}" for r in results],
        ),
        (
            "Byte balance error (B)",
            [f"{r.byte_ledger.balance_error_bytes:.6f}" for r in results],
        ),
        (
            "Compute active (s)",
            [f"{r.time_ledger.compute_active_s:.3f}" for r in results],
        ),
        (
            "Downlink active (s)",
            [
                f"{r.time_ledger.tx_active_s:.1f} / {r.time_ledger.window_total_s:.1f}"
                for r in results
            ],
        ),
        (
            "Energy idle / comp / tx (J)",
            [
                f"{r.energy_ledger.idle_j:.0f}/{r.energy_ledger.compute_j:.1f}/{r.energy_ledger.tx_j:.0f}"
                for r in results
            ],
        ),
        (
            "Total battery consumed (J)",
            [f"{r.energy_ledger.total_j:.2f}" for r in results],
        ),
        (
            "Energy budget (J)",
            [
                f"{r.energy_ledger.budget_j:g}" if r.energy_ledger.budget_j is not None else "-"
                for r in results
            ],
        ),
        (
            "Over budget (J)",
            [f"{r.energy_ledger.over_budget_j:.2f}" for r in results],
        ),
        (
            "Peak temp (C)",
            [f"{r.thermal_ledger.peak_temp_c:.2f}" for r in results],
        ),
        (
            "Over-temp duration (s)",
            [f"{r.thermal_ledger.over_temp_s:.2f}" for r in results],
        ),
    ]
    for label, vals in rows:
        print(f"{label:<32}" + "".join(f"{v:>{col_w}}" for v in vals))

    if not show_trace:
        return

    for res in results:
        print()
        print(f"Per-task trace [{res.scenario_id} :: {res.policy_name}]")
        print("-" * 102)
        print(
            f"{'Task':<10}{'Arr(s)':>8}{'DDL(s)':>8}{'Action':>17}{'Compute':>14}"
            f"{'Downlink':>16}{'Sent(B)':>10}{'Qual':>7}  {'Outcome'}"
        )
        for rec in res.task_records:
            outcome = (
                "qualified"
                if rec.qualified_on_time
                else f"{rec.status} ({rec.failure_reason})"
            )
            q_flag = "pass" if rec.quality_passed else "FAIL"
            print(
                f"{rec.task_id:<10}{rec.arrival_s:>8g}{rec.deadline_s:>8g}{rec.action:>17}"
                f"{_fmt_interval(rec.compute_start_s, rec.compute_end_s):>14}"
                f"{_fmt_interval(rec.downlink_start_s, rec.downlink_end_s):>16}"
                f"{rec.tx_sent_bytes:>10.0f}{q_flag:>7}  {outcome}"
            )


def _run_single_scenario(scenario_path: Path) -> tuple[Scenario, list[SimulationResult]]:
    scenario = Scenario.from_json(scenario_path)
    sim = ReplaySimulator(scenario)
    policies = [
        DirectDownlinkPolicy(),
        ProcessThenDownlinkPolicy(),
        WindowOnlyPolicy(),
        ThermalBatteryOnlyPolicy(),
        JointPolicy(),
    ]
    results = [sim.run(policy) for policy in policies]
    oracle = OfflineOraclePolicy()
    task_count = len(sim.replay_tasks)
    if task_count <= oracle.max_tasks:
        results.append(sim.run(oracle))
    else:
        print(
            f"Skipping {oracle.name} on {scenario.scenario_id}: "
            f"{task_count} tasks exceed limit {oracle.max_tasks}.",
            file=sys.stderr,
        )
    return scenario, results


def _export_scenario_dir(
    out_dir: Path,
    scenario_path: Path,
    scenario: Scenario,
    results: list[SimulationResult],
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_payload: dict[str, Any] = {
        "scenario_path": str(scenario_path),
        "scenario_id": scenario.scenario_id,
        "epoch_utc": scenario.epoch_utc,
        "horizon_s": scenario.horizon_s,
        "total_window_capacity_bytes": round(sum(w.capacity_bytes for w in scenario.windows), 6),
        "provenance": scenario.provenance,
        "results": [r.summary_dict() for r in results],
    }
    with (out_dir / "summary.json").open("w", encoding="utf-8") as fh:
        json.dump(summary_payload, fh, indent=2, ensure_ascii=False)

    _write_comparison_csv(out_dir / "comparison_table.csv", results)
    all_records = [rec for res in results for rec in res.task_records]
    _write_task_csv(out_dir / "handoff_tasks.csv", all_records)
    for res in results:
        _write_task_csv(out_dir / f"tasks_{res.policy_name}.csv", res.task_records)


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare A4 onboard replay policies.")
    parser.add_argument(
        "--scenario",
        type=Path,
        nargs="+",
        default=[ROOT_DIR / "data" / "synthetic" / "two_window_demo.json"],
        help="One or more scenario JSON or Group-A bundle manifest files.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=ROOT_DIR / "outputs" / "week1_demo",
        help="Directory to export summary JSON, comparison CSV, and Group-A task handoff CSVs.",
    )
    parser.add_argument(
        "--no-trace",
        action="store_true",
        help="Print only the scenario comparison table without per-task traces.",
    )
    args = parser.parse_args()

    multi = len(args.scenario) > 1
    combined_results: list[SimulationResult] = []
    combined_summaries: list[dict[str, Any]] = []

    for idx, sc_path in enumerate(args.scenario):
        if idx > 0:
            print("\n" + "#" * 96 + "\n")
        scenario, results = _run_single_scenario(sc_path)
        _print_comparison(scenario, results, show_trace=not args.no_trace)

        target_dir = (args.out_dir / scenario.scenario_id) if multi else args.out_dir
        _export_scenario_dir(target_dir, sc_path, scenario, results)
        combined_results.extend(results)
        combined_summaries.append(
            {
                "scenario_path": str(sc_path),
                "scenario_id": scenario.scenario_id,
                "epoch_utc": scenario.epoch_utc,
                "horizon_s": scenario.horizon_s,
                "total_window_capacity_bytes": round(
                    sum(w.capacity_bytes for w in scenario.windows), 6
                ),
                "provenance": scenario.provenance,
                "results": [r.summary_dict() for r in results],
            }
        )

    if multi:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        _write_comparison_csv(args.out_dir / "comparison_table.csv", combined_results)
        all_records = [rec for res in combined_results for rec in res.task_records]
        _write_task_csv(args.out_dir / "handoff_tasks.csv", all_records)
        with (args.out_dir / "summary.json").open("w", encoding="utf-8") as fh:
            json.dump({"scenarios": combined_summaries}, fh, indent=2, ensure_ascii=False)

    print()
    print(f"Exported logs to: {args.out_dir}")


if __name__ == "__main__":
    main()
