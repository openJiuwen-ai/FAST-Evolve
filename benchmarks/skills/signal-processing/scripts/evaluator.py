#!/usr/bin/env python
# Copyright 2026 Google LLC
#
# This file is a modified version of Google's evaluator, originally released
# as open source under the Apache License 2.0:
# https://github.com/GoogleCloudPlatform/scientific-computing-examples/blob/main/alphaevolve-hpc/user_examples/signal_processing/evaluator.py
"""Signal Processing Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

import math
import time

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

TARGET_VALUE = 1.0
PER_SIGNAL_TIMEOUT_SECONDS = 15.0
WINDOW_SIZE = 20


def safe_float(value) -> float:
    try:
        numeric = float(value)
        return numeric if math.isfinite(numeric) else 0.0
    except Exception:
        return 0.0


def calculate_slope_changes(signal_data) -> int:
    import numpy as np

    if len(signal_data) < 3:
        return 0
    diffs = np.diff(signal_data)
    sign_changes = 0
    for i in range(1, len(diffs)):
        if np.sign(diffs[i]) != np.sign(diffs[i - 1]) and diffs[i - 1] != 0:
            sign_changes += 1
    return sign_changes


def calculate_lag_error(filtered_signal, original_signal, window_size: int) -> float:
    if len(filtered_signal) == 0:
        return 1.0
    delay = window_size - 1
    if len(original_signal) <= delay:
        return 1.0
    recent_filtered = filtered_signal[-1]
    recent_original = original_signal[delay + len(filtered_signal) - 1]
    return float(abs(recent_filtered - recent_original))


def calculate_average_tracking_error(filtered_signal, original_signal, window_size: int) -> float:
    import numpy as np

    if len(filtered_signal) == 0:
        return 1.0
    delay = window_size - 1
    if len(original_signal) <= delay:
        return 1.0
    aligned_original = original_signal[delay : delay + len(filtered_signal)]
    min_length = min(len(filtered_signal), len(aligned_original))
    if min_length == 0:
        return 1.0
    return float(np.mean(np.abs(filtered_signal[:min_length] - aligned_original[:min_length])))


def validate_signal(result) -> bool:
    import numpy as np

    if not isinstance(result, dict) or "filtered_signal" not in result:
        return False
    filtered_signal = result["filtered_signal"]
    if len(filtered_signal) == 0:
        return False
    arr = np.asarray(filtered_signal, dtype=float)
    return bool(np.isfinite(arr).all())


def calculate_false_reversal_penalty(filtered_signal, clean_signal, window_size: int) -> float:
    import numpy as np

    if len(filtered_signal) < 3 or len(clean_signal) < 3:
        return 0
    delay = window_size - 1
    if len(clean_signal) <= delay:
        return 1.0
    aligned_clean = clean_signal[delay : delay + len(filtered_signal)]
    min_length = min(len(filtered_signal), len(aligned_clean))
    if min_length < 3:
        return 0
    filtered_diffs = np.diff(filtered_signal[:min_length])
    clean_diffs = np.diff(aligned_clean[:min_length])
    false_reversals = 0
    for i in range(1, len(filtered_diffs)):
        filtered_change = np.sign(filtered_diffs[i]) != np.sign(filtered_diffs[i - 1]) and filtered_diffs[i - 1] != 0
        clean_change = np.sign(clean_diffs[i]) != np.sign(clean_diffs[i - 1]) and clean_diffs[i - 1] != 0
        if filtered_change and not clean_change:
            false_reversals += 1
    return false_reversals


def calculate_composite_score(S: float, L_recent: float, L_avg: float, R: float, alpha=(0.3, 0.2, 0.2, 0.3)) -> float:
    S_norm = min(S / 50.0, 2.0)
    L_recent_norm = min(L_recent, 2.0)
    L_avg_norm = min(L_avg, 2.0)
    R_norm = min(R / 25.0, 2.0)
    penalty = alpha[0] * S_norm + alpha[1] * L_recent_norm + alpha[2] * L_avg_norm + alpha[3] * R_norm
    return float(1.0 / (1.0 + penalty))


def generate_test_signals(num_signals: int = 5):
    import numpy as np

    test_signals = []
    for i in range(num_signals):
        np.random.seed(42 + i)
        length = 500 + i * 100
        noise_level = 0.2 + i * 0.1
        t = np.linspace(0, 10, length)
        if i == 0:
            clean = 2 * np.sin(2 * np.pi * 0.5 * t) + 0.1 * t
        elif i == 1:
            clean = np.sin(2 * np.pi * 0.5 * t) + 0.5 * np.sin(2 * np.pi * 2 * t) + 0.2 * np.sin(2 * np.pi * 5 * t)
        elif i == 2:
            clean = np.sin(2 * np.pi * (0.5 + 0.2 * t) * t)
        elif i == 3:
            clean = np.concatenate(
                [np.ones(length // 3), 2 * np.ones(length // 3), 0.5 * np.ones(length - 2 * (length // 3))]
            )
        else:
            clean = np.cumsum(np.random.randn(length) * 0.1) + 0.05 * t
        noise = np.random.normal(0, noise_level, length)
        noisy = clean + noise
        test_signals.append((noisy, clean))
    return test_signals


class SignalProcessingEvaluator(BaseEvaluator):
    description = "Signal Processing Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        import numpy as np
        from scipy.stats import pearsonr

        test_signals = generate_test_signals(5)
        all_scores: list[float] = []
        all_metrics: list[dict[str, float]] = []
        successful_runs = 0
        last_error = ""

        for noisy_signal, clean_signal in test_signals:
            try:
                exec_start = time.perf_counter()
                result = run_python_candidate(
                    artifact_ref,
                    entrypoint="run_signal_processing",
                    kwargs={"noisy_signal": noisy_signal, "window_size": WINDOW_SIZE},
                    timeout=PER_SIGNAL_TIMEOUT_SECONDS,
                )
                execution_time = time.perf_counter() - exec_start

                if not validate_signal(result):
                    last_error = "Invalid filtered_signal returned by run_signal_processing"
                    continue

                filtered_signal = np.asarray(result["filtered_signal"], dtype=float)
                S = calculate_slope_changes(filtered_signal)
                L_recent = calculate_lag_error(filtered_signal, noisy_signal, WINDOW_SIZE)
                L_avg = calculate_average_tracking_error(filtered_signal, noisy_signal, WINDOW_SIZE)
                R = calculate_false_reversal_penalty(filtered_signal, clean_signal, WINDOW_SIZE)
                composite_score = calculate_composite_score(S, L_recent, L_avg, R)

                correlation = 0.0
                noise_reduction = 0.0
                try:
                    delay = WINDOW_SIZE - 1
                    aligned_clean = clean_signal[delay : delay + len(filtered_signal)]
                    min_length = min(len(filtered_signal), len(aligned_clean))
                    if min_length > 1:
                        corr_result = pearsonr(filtered_signal[:min_length], aligned_clean[:min_length])
                        correlation = float(corr_result[0]) if not np.isnan(corr_result[0]) else 0.0
                    aligned_noisy = noisy_signal[delay : delay + len(filtered_signal)][:min_length]
                    aligned_clean = aligned_clean[:min_length]
                    if min_length > 0:
                        noise_before = float(np.var(aligned_noisy - aligned_clean))
                        noise_after = float(np.var(filtered_signal[:min_length] - aligned_clean))
                        noise_reduction = (noise_before - noise_after) / noise_before if noise_before > 0 else 0.0
                        noise_reduction = max(0.0, noise_reduction)
                except Exception:
                    pass

                all_scores.append(composite_score)
                all_metrics.append(
                    {
                        "slope_changes": safe_float(S),
                        "lag_error": safe_float(L_recent),
                        "avg_error": safe_float(L_avg),
                        "false_reversals": safe_float(R),
                        "composite_score": safe_float(composite_score),
                        "correlation": safe_float(correlation),
                        "noise_reduction": safe_float(noise_reduction),
                        "execution_time": safe_float(execution_time),
                    }
                )
                successful_runs += 1
            except Exception as exc:
                last_error = str(exc)
                continue

        if successful_runs == 0:
            return EvalResult.fail(
                last_error or "All test signals failed",
                metrics={"composite_score": 0.0, "overall_score": 0.0, "target_ratio": 0.0},
            )

        avg_composite_score = float(np.mean(all_scores))
        avg_slope_changes = float(np.mean([m["slope_changes"] for m in all_metrics]))
        avg_lag_error = float(np.mean([m["lag_error"] for m in all_metrics]))
        avg_avg_error = float(np.mean([m["avg_error"] for m in all_metrics]))
        avg_false_reversals = float(np.mean([m["false_reversals"] for m in all_metrics]))
        avg_correlation = float(np.mean([m["correlation"] for m in all_metrics]))
        avg_noise_reduction = float(np.mean([m["noise_reduction"] for m in all_metrics]))
        success_rate = successful_runs / len(test_signals)

        smoothness_score = 1.0 / (1.0 + avg_slope_changes / 20.0)
        accuracy_score = max(0.0, avg_correlation)

        overall_score = (
            0.4 * avg_composite_score
            + 0.2 * smoothness_score
            + 0.2 * accuracy_score
            + 0.1 * avg_noise_reduction
            + 0.1 * success_rate
        )
        if accuracy_score < 0.1:
            overall_score = 0.0

        target_ratio = float(overall_score / TARGET_VALUE)
        return EvalResult.ok(
            fitness=safe_float(target_ratio),
            metrics={
                "target_ratio": safe_float(target_ratio),
                "composite_score": safe_float(avg_composite_score),
                "overall_score": safe_float(overall_score),
                "slope_changes": safe_float(avg_slope_changes),
                "lag_error": safe_float(avg_lag_error),
                "avg_error": safe_float(avg_avg_error),
                "false_reversals": safe_float(avg_false_reversals),
                "correlation": safe_float(avg_correlation),
                "noise_reduction": safe_float(avg_noise_reduction),
                "smoothness_score": safe_float(smoothness_score),
                "accuracy_score": safe_float(accuracy_score),
                "success_rate": safe_float(success_rate),
            },
        )


if __name__ == "__main__":
    SignalProcessingEvaluator().run()
