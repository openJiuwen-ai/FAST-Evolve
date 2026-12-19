#!/usr/bin/env python
"""Cloudcast Multi-Cloud Broadcast Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

import hashlib
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

BENCHMARK_DIR = Path(__file__).resolve().parents[1]
PRIVATE_EVAL_DIR = Path(__file__).resolve().parent / "_eval"
PER_CONFIG_TIMEOUT_SECONDS = 120.0
NUM_VMS = 2


def _load_eval_helpers():
    eval_dir_str = str(PRIVATE_EVAL_DIR)
    if eval_dir_str not in sys.path:
        sys.path.insert(0, eval_dir_str)
    from simulator import BCSimulator
    from utils import make_nx_graph

    return BCSimulator, make_nx_graph


def _simulation_metrics(simulator, total_cost: float, max_transfer_time: float) -> dict[str, Any]:
    """Return diagnostic cost and topology metrics without changing scoring."""
    egress_cost = 0.0
    unique_edge_cost = 0.0
    partition_edge_count = 0
    topology_edges = []

    for source, destination, edge_data in simulator.g.edges(data=True):
        partitions = sorted(str(partition) for partition in edge_data["partitions"])
        edge_cost = float(edge_data["cost"])
        partition_count = len(partitions)
        egress_cost += partition_count * simulator.partition_data_vol * edge_cost
        unique_edge_cost += edge_cost
        partition_edge_count += partition_count
        topology_edges.append(
            {
                "source": str(source),
                "destination": str(destination),
                "partitions": partitions,
            }
        )

    topology_edges.sort(key=lambda edge: (edge["source"], edge["destination"], edge["partitions"]))
    topology_hash = hashlib.sha256(
        json.dumps(topology_edges, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    instance_cost = float(total_cost) - egress_cost
    if abs(instance_cost) < 1e-12:
        instance_cost = 0.0

    return {
        "total_cost": float(total_cost),
        "egress_cost": egress_cost,
        "instance_cost": instance_cost,
        "max_transfer_time": float(max_transfer_time),
        "node_count": simulator.g.number_of_nodes(),
        "edge_count": simulator.g.number_of_edges(),
        "partition_edge_count": partition_edge_count,
        "unique_edge_cost": unique_edge_cost,
        "topology_hash": topology_hash,
    }


def _combined_topology_hash(per_config: dict[str, dict[str, Any]]) -> str:
    topology_hashes = {config_name: metrics["topology_hash"] for config_name, metrics in sorted(per_config.items())}
    return hashlib.sha256(
        json.dumps(topology_hashes, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def validate_broadcast_topology(bc_t, source_node, terminal_nodes, num_partitions, G):
    """Validate that the broadcast topology is complete and correct."""
    if set(bc_t.dsts) != set(terminal_nodes):
        missing_dsts = set(terminal_nodes) - set(bc_t.dsts)
        extra_dsts = set(bc_t.dsts) - set(terminal_nodes)
        return False, f"Destination mismatch: missing={missing_dsts}, extra={extra_dsts}"

    if bc_t.src != source_node:
        return False, f"Source mismatch: expected={source_node}, got={bc_t.src}"

    missing_partitions = []
    empty_partitions = []
    invalid_paths = []

    for dst in terminal_nodes:
        if dst not in bc_t.paths:
            return False, f"Missing destination '{dst}' in paths"

        for partition_id in range(num_partitions):
            partition_key = str(partition_id)
            if partition_key not in bc_t.paths[dst]:
                missing_partitions.append((dst, partition_id))
                continue

            partition_paths = bc_t.paths[dst][partition_key]
            if partition_paths is None or len(partition_paths) == 0:
                empty_partitions.append((dst, partition_id))
                continue

            path_nodes = [source_node]
            path_valid = True
            for edge in partition_paths:
                if len(edge) < 3:
                    invalid_paths.append((dst, partition_id, "edge format invalid"))
                    path_valid = False
                    break
                edge_src, edge_dst = edge[0], edge[1]
                if not G.has_edge(edge_src, edge_dst):
                    invalid_paths.append((dst, partition_id, f"edge {edge_src}->{edge_dst} not in graph"))
                    path_valid = False
                    break
                if path_nodes[-1] != edge_src:
                    invalid_paths.append(
                        (dst, partition_id, f"path discontinuity: expected {path_nodes[-1]}, got {edge_src}")
                    )
                    path_valid = False
                    break
                path_nodes.append(edge_dst)

            if path_valid and path_nodes[-1] != dst:
                invalid_paths.append(
                    (dst, partition_id, f"path does not reach destination: ends at {path_nodes[-1]}, expected {dst}")
                )

    errors = []
    if missing_partitions:
        errors.append(f"Missing partitions: {missing_partitions}")
    if empty_partitions:
        errors.append(f"Empty partitions: {empty_partitions}")
    if invalid_paths:
        errors.append(f"Invalid paths: {invalid_paths}")
    if errors:
        return False, "Validation failed: " + "; ".join(errors)

    expected_total_partitions = len(terminal_nodes) * num_partitions
    actual_partitions = sum(
        1
        for dst in terminal_nodes
        for partition_id in range(num_partitions)
        if str(partition_id) in bc_t.paths[dst]
        and bc_t.paths[dst][str(partition_id)] is not None
        and len(bc_t.paths[dst][str(partition_id)]) > 0
    )
    if actual_partitions != expected_total_partitions:
        return False, f"Data loss detected: expected {expected_total_partitions} partitions, got {actual_partitions}"

    return True, None


class CloudcastEvaluator(BaseEvaluator):
    description = "Cloudcast Multi-Cloud Broadcast Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        BCSimulator, make_nx_graph = _load_eval_helpers()

        config_files = [
            BENCHMARK_DIR / "examples" / "config" / "intra_aws.json",
            BENCHMARK_DIR / "examples" / "config" / "intra_azure.json",
            BENCHMARK_DIR / "examples" / "config" / "intra_gcp.json",
            BENCHMARK_DIR / "examples" / "config" / "inter_agz.json",
            BENCHMARK_DIR / "examples" / "config" / "inter_gaz2.json",
        ]
        existing_configs = [p for p in config_files if p.exists()]
        if not existing_configs:
            return EvalResult.fail(
                f"No configuration files found. Checked: {[str(p) for p in config_files]}",
                metrics={"runs_successfully": 0.0},
            )

        total_cost = 0.0
        total_egress_cost = 0.0
        total_instance_cost = 0.0
        per_config: dict[str, dict[str, Any]] = {}
        successful_configs = 0

        with TemporaryDirectory(prefix="cloudcast-eval-") as work_dir_str:
            work_dir = Path(work_dir_str)
            for jsonfile in existing_configs:
                config_name = jsonfile.stem
                config = json.loads(jsonfile.read_text(encoding="utf-8"))
                G = make_nx_graph(num_vms=NUM_VMS)
                source_node = config["source_node"]
                terminal_nodes = config["dest_nodes"]
                num_partitions = config["num_partitions"]

                bc_t = run_python_candidate(
                    artifact_ref,
                    entrypoint="search_algorithm",
                    args=(source_node, terminal_nodes, G, num_partitions),
                    timeout=PER_CONFIG_TIMEOUT_SECONDS,
                    extra_sys_paths=[PRIVATE_EVAL_DIR],
                )
                bc_t.set_num_partitions(num_partitions)

                is_valid, validation_error = validate_broadcast_topology(
                    bc_t, source_node, terminal_nodes, num_partitions, G
                )
                if not is_valid:
                    return EvalResult.fail(
                        f"Invalid broadcast topology ({config_name}): {validation_error}",
                        metrics={"runs_successfully": 0.0},
                    )

                directory = work_dir / "paths" / config_name
                directory.mkdir(parents=True, exist_ok=True)
                outf = directory / "search_algorithm.json"
                outf.write_text(
                    json.dumps(
                        {
                            "algo": "search_algorithm",
                            "source_node": bc_t.src,
                            "terminal_nodes": bc_t.dsts,
                            "num_partitions": bc_t.num_partitions,
                            "generated_path": bc_t.paths,
                        }
                    ),
                    encoding="utf-8",
                )

                output_dir = work_dir / "evals" / config_name
                output_dir.mkdir(parents=True, exist_ok=True)
                simulator = BCSimulator(NUM_VMS, str(output_dir))
                with redirect_stdout(io.StringIO()):
                    max_transfer_time, cost = simulator.evaluate_path(str(outf), config)

                config_metrics = _simulation_metrics(
                    simulator,
                    total_cost=cost,
                    max_transfer_time=max_transfer_time,
                )
                total_cost += cost
                total_egress_cost += config_metrics["egress_cost"]
                total_instance_cost += config_metrics["instance_cost"]
                per_config[config_name] = config_metrics
                successful_configs += 1

        avg_cost = total_cost / successful_configs
        cost_score = 1.0 / (1.0 + total_cost)
        return EvalResult.ok(
            fitness=float(cost_score),
            metrics={
                "runs_successfully": 1.0,
                "total_cost": float(total_cost),
                "avg_cost": float(avg_cost),
                "successful_configs": successful_configs,
                "failed_configs": 0,
                "cost_score": float(cost_score),
                "success_rate": 1.0,
                "egress_cost": float(total_egress_cost),
                "instance_cost": float(total_instance_cost),
                "per_config": per_config,
                "topology_hash": _combined_topology_hash(per_config),
            },
        )


if __name__ == "__main__":
    CloudcastEvaluator().run()
