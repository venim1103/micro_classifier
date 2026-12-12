"""Side-by-side closed-loop C11 benchmark: INT8 student vs frozen a3c7e56 rules baseline."""

from __future__ import annotations

import argparse
import ctypes
import json
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from export.harness_export import (
    QuantizedModel,
    quantize_student,
    run_quantized_reference,
)
from interface import native_verify
from interface.native_verify import (
    ROOT,
    SOURCES,
    CAnswer,
    CDecision,
    CNNModelDesc,
    CNNTrunkFn,
    CNNWorkspace,
)
from interface.protocol import (
    RULES_CATALOGUE_VERSION,
    Status,
    decode_decision,
    decode_state,
    encode_state,
)
from sim.rover import Config, RoverEnv, make_scenario, state_from_observation
from sim.rules import RuleSettings, host_action
from sim.rules_stress import (
    PROFILES_BY_NAME,
    SCENES,
    STRESS_PROFILES,
    StressProfile,
    _surface_clearance_m,
    c_host_action,
    run_stress_matrix,
)
from train import load_checkpoint
from train.rover_demo import (
    FEATURE_MODES,
    RoverFlankTracker,
    infer_feature_mode_from_input_count,
    observation_to_features,
    pre_inference_reject_status,
)

BENCHMARK_SCHEMA = "micro-classifier/rover-student-benchmark/1"


def load_quantized_reference(
    checkpoint_path: str | Path,
    calibration_inputs_path: str | Path | None = None,
) -> QuantizedModel:
    """Load folded checkpoint + calibration_inputs.npy to build Python INT8 reference."""
    ckpt = Path(checkpoint_path)
    if not ckpt.is_file():
        raise FileNotFoundError(f"missing checkpoint file: {ckpt}")
    cal_path = (
        ckpt.parent / "calibration_inputs.npy"
        if calibration_inputs_path is None
        else Path(calibration_inputs_path)
    )
    if not cal_path.is_file():
        raise FileNotFoundError(f"missing calibration inputs file: {cal_path}")
    folded_model, _ = load_checkpoint(ckpt, folded=True)
    cal_x = np.asarray(np.load(cal_path), dtype=np.float32)
    return quantize_student(folded_model, cal_x)


def compile_student_library(
    weights_dir: str | Path,
    model_name: str,
    build_dir: str | Path,
    *,
    optimization: str = "-O2",
) -> tuple[Any, CNNModelDesc, Path]:
    """Compile exported `<model>_weights.c` with unmodified firmware C11 sources."""
    if optimization not in ("-O0", "-O2", "-Os"):
        raise ValueError("optimization must be -O0, -O2, or -Os")
    w_dir = Path(weights_dir).resolve()
    b_dir = Path(build_dir).resolve()
    b_dir.mkdir(parents=True, exist_ok=True)
    weights_c = w_dir / f"{model_name}_weights.c"
    if not weights_c.is_file():
        raise FileNotFoundError(f"missing exported C11 weights file: {weights_c}")

    so_path = b_dir / f"lib{model_name}_bench.so"
    cmd = [
        "cc",
        "-std=c11",
        optimization,
        "-Wall",
        "-Wextra",
        "-Werror",
        "-pedantic",
        "-Wshadow",
        "-shared",
        "-fPIC",
        "-I",
        str(ROOT / "firmware/include"),
        "-I",
        str(w_dir),
        *(str(src) for src in SOURCES),
        str(weights_c),
        "-o",
        str(so_path),
        "-lm",
    ]
    native_verify.run_command(cmd)
    lib = native_verify.bind_native(so_path)
    c_desc = CNNModelDesc.in_dll(lib, f"{model_name}_model_desc")
    rc = lib.mc_nn_validate_model(ctypes.byref(c_desc))
    if rc != 0:
        raise RuntimeError(f"mc_nn_validate_model rejected {model_name}_model_desc (rc={rc})")
    if c_desc.catalogue_version != RULES_CATALOGUE_VERSION or c_desc.head_count != 3:
        raise ValueError(
            "rover benchmark requires catalogue_version=1 with exactly 3 typed heads"
        )
    return lib, c_desc, so_path


def _encode_c_decision(lib: Any, c_dec: CDecision) -> bytes:
    buf = (ctypes.c_uint8 * 128)()
    written = ctypes.c_size_t(0)
    rc = lib.mc_v0_encode_decision(ctypes.byref(c_dec), buf, 128, ctypes.byref(written))
    if rc != 0:
        raise RuntimeError(f"mc_v0_encode_decision failed with rc={rc}")
    return bytes(buf[: written.value])


def c_student_decide_frame(
    lib: Any,
    c_desc: CNNModelDesc,
    observation: dict[str, Any],
    state_frame: bytes,
    config: Config,
    settings: RuleSettings,
    *,
    arena: np.ndarray,
    ws: CNNWorkspace,
    feature_mode: str | None = None,
    flank_tracker: RoverFlankTracker | None = None,
) -> tuple[bytes, np.ndarray | None, np.ndarray | None]:
    """Run pre-inference guard + C11 `mc_nn_infer` and emit a 36 B or 100 B CRC32 wire frame."""
    mode = (
        infer_feature_mode_from_input_count(c_desc.input_count)
        if feature_mode is None
        else feature_mode
    )
    state = decode_state(state_frame)
    reject_status = pre_inference_reject_status(observation, state, config, settings)

    c_dec = CDecision()
    c_dec.sequence = state.sequence
    c_dec.timestamp_us = state.timestamp_us
    c_dec.latency_us = 0
    c_dec.model_version = c_desc.model_version
    c_dec.catalogue_version = c_desc.catalogue_version

    if reject_status is not None:
        c_dec.status = reject_status
        c_dec.answer_mask = 0
        return _encode_c_decision(lib, c_dec), None, None

    feat_in = observation_to_features(
        observation,
        config,
        settings=settings,
        feature_mode=mode,
        flank_tracker=flank_tracker,
    )
    answers = (CAnswer * 3)()
    null_trunk = CNNTrunkFn()
    rc = lib.mc_nn_infer(
        ctypes.byref(c_desc),
        null_trunk,
        None,
        feat_in.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        c_desc.input_count,
        ctypes.byref(ws),
        answers,
        3,
    )
    if rc != 0:
        c_dec.status = Status.FAULT
        c_dec.answer_mask = 0
        return _encode_c_decision(lib, c_dec), None, None

    c_dec.status = Status.OK
    c_dec.answer_mask = 7
    for idx in range(3):
        c_dec.answers[idx] = answers[idx]

    half = c_desc.required_arena_bytes // 2
    final_off = half if (c_desc.layer_count & 1) else 0
    trunk_q_len = c_desc.feature_count - (
        c_desc.aux_count if c_desc.spatial_layer_count == c_desc.layer_count else 0
    )
    final_i8 = arena[final_off : final_off + trunk_q_len].copy()
    return _encode_c_decision(lib, c_dec), feat_in, final_i8


def run_student_episode(
    lib: Any,
    c_desc: CNNModelDesc,
    profile: StressProfile,
    scene: str,
    seed: int,
    *,
    qmodel: QuantizedModel | None = None,
    feature_mode: str | None = None,
) -> dict[str, Any]:
    """Run one closed-loop episode driven by C11 `mc_nn_infer` -> wire -> `mc_v0_rules_host_action`."""
    mode = (
        infer_feature_mode_from_input_count(c_desc.input_count)
        if feature_mode is None
        else feature_mode
    )
    config = profile.config
    settings = profile.settings
    env = RoverEnv(config, make_scenario(scene, seed=seed))
    observation, info = env.reset(seed=seed)
    flank_tracker = RoverFlankTracker() if mode in ("flank", "history_flank") else None

    arena = np.zeros((c_desc.required_arena_bytes,), dtype=np.int8)
    features = np.zeros((c_desc.feature_count,), dtype=np.float32)
    ws = CNNWorkspace(
        arena=arena.ctypes.data_as(ctypes.POINTER(ctypes.c_int8)),
        arena_bytes=c_desc.required_arena_bytes,
        features=features.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        feature_cap=c_desc.feature_count,
    )

    statuses = {status.name: 0 for status in Status}
    int8_mismatches = 0
    wire_mismatches = 0
    action_mismatches = 0
    parity_checked_ticks = 0
    max_prob_abs_err = 0.0
    max_action_abs_err = 0.0
    min_clearance_m = _surface_clearance_m(env)
    ticks = 0
    parity_records: list[tuple[np.ndarray, np.ndarray, Any]] = []

    while not env.done:
        state_frame = encode_state(state_from_observation(observation))
        state = decode_state(state_frame)
        module_input = dict(observation)
        module_input["ego"] = np.array(
            [state.velocity_m_s[0], state.angular_velocity_rad_s[2], *state.goal_m[:2]],
            dtype=np.float32,
        )
        module_input["goal_body_m"] = module_input["ego"][2:].copy()

        c_frame, feat_in, final_i8 = c_student_decide_frame(
            lib,
            c_desc,
            module_input,
            state_frame,
            config,
            settings,
            arena=arena,
            ws=ws,
            feature_mode=mode,
            flank_tracker=flank_tracker,
        )
        decoded = decode_decision(c_frame)
        statuses[Status(decoded.status).name] += 1

        if qmodel is not None and feat_in is not None and final_i8 is not None:
            parity_records.append((feat_in, final_i8, decoded))

        py_action = host_action(state_frame, c_frame, config=config, settings=settings)
        c_action, _ = c_host_action(lib, state_frame, c_frame, config, settings)
        act_err = float(np.max(np.abs(c_action - py_action)))
        max_action_abs_err = max(max_action_abs_err, act_err)
        if act_err > 1e-12:
            action_mismatches += 1

        observation, _, _, _, info = env.step(c_action)
        min_clearance_m = min(min_clearance_m, _surface_clearance_m(env))
        ticks += 1

    if qmodel is not None and parity_records:
        batch_feats = np.ascontiguousarray(
            np.vstack([rec[0] for rec in parity_records]), dtype=np.float32
        )
        py_ref = run_quantized_reference(qmodel, batch_feats)
        parity_checked_ticks = len(parity_records)
        for rec_idx, (_, final_i8, decoded) in enumerate(parity_records):
            if not np.array_equal(final_i8, py_ref["final_trunk_i8"][rec_idx]):
                int8_mismatches += 1
            for h_idx, head in enumerate(qmodel.heads):
                ans = decoded.answers[h_idx]
                py_sel = int(py_ref["selected"][head.name][rec_idx])
                py_probs = py_ref["probabilities"][head.name][rec_idx]
                prob_err = float(
                    np.max(
                        np.abs(np.asarray(ans.probabilities, dtype=np.float32) - py_probs)
                    )
                )
                max_prob_abs_err = max(max_prob_abs_err, prob_err)
                if ans.selected != py_sel or prob_err > 1e-6:
                    wire_mismatches += 1

    outcome = (
        "SUCCESS"
        if info["success"]
        else "COLLISION"
        if info["collision"]
        else "TIMEOUT"
        if info["timeout"]
        else "OTHER"
    )
    return {
        "profile": profile.name,
        "scene": scene,
        "seed": seed,
        "ticks": ticks,
        "outcome": outcome,
        "success": bool(info["success"]),
        "collision": bool(info["collision"]),
        "timeout": bool(info["timeout"]),
        "distance_to_goal_m": float(info["distance_to_goal_m"]),
        "min_clearance_m": min_clearance_m,
        "statuses": statuses,
        "parity_checked_ticks": parity_checked_ticks,
        "int8_mismatches": int8_mismatches,
        "wire_mismatches": wire_mismatches,
        "action_mismatches": action_mismatches,
        "max_prob_abs_err": max_prob_abs_err,
        "max_action_abs_err": max_action_abs_err,
    }


def benchmark_student_vs_rules(
    *,
    weights_dir: str | Path,
    model_name: str,
    qmodel: QuantizedModel | None = None,
    feature_mode: str | None = None,
    profiles: Sequence[StressProfile] = STRESS_PROFILES,
    scenes: Sequence[str] = SCENES,
    seeds: Sequence[int] = (20261020,),
    use_memory: bool = True,
    optimization: str = "-O2",
) -> dict[str, Any]:
    """Benchmark compiled C11 INT8 student side-by-side against frozen a3c7e56 C11 rules."""
    prof_tuple = tuple(profiles)
    scene_tuple = tuple(scenes)
    seed_tuple = tuple(seeds)

    with tempfile.TemporaryDirectory(prefix="student_bench_") as tmp_dir:
        lib, c_desc, _ = compile_student_library(
            weights_dir, model_name, tmp_dir, optimization=optimization
        )
        inferred_mode = infer_feature_mode_from_input_count(c_desc.input_count)
        resolved_mode = inferred_mode if feature_mode is None else feature_mode
        if resolved_mode != inferred_mode:
            raise ValueError(
                f"compiled model input_count={c_desc.input_count} implies {inferred_mode!r}, "
                f"got feature_mode={resolved_mode!r}"
            )
        if qmodel is not None and qmodel.input_count != c_desc.input_count:
            raise ValueError(
                f"qmodel input_count={qmodel.input_count} does not match compiled "
                f"model input_count={c_desc.input_count}"
            )

        rules_report = run_stress_matrix(
            profiles=prof_tuple,
            scenes=scene_tuple,
            seeds=seed_tuple,
            check_reference=False,
            use_memory=use_memory,
            codec=lib,
        )

        student_episodes: list[dict[str, Any]] = []
        student_profiles: list[dict[str, Any]] = []
        for profile in prof_tuple:
            prof_eps: list[dict[str, Any]] = []
            for scene in scene_tuple:
                for seed in seed_tuple:
                    ep = run_student_episode(
                        lib,
                        c_desc,
                        profile,
                        scene,
                        seed,
                        qmodel=qmodel,
                        feature_mode=resolved_mode,
                    )
                    student_episodes.append(ep)
                    prof_eps.append(ep)
            student_profiles.append(
                {
                    "profile": profile.name,
                    "episodes": len(prof_eps),
                    "ticks": sum(e["ticks"] for e in prof_eps),
                    "success": sum(int(e["success"]) for e in prof_eps),
                    "collision": sum(int(e["collision"]) for e in prof_eps),
                    "timeout": sum(int(e["timeout"]) for e in prof_eps),
                    "ok_ticks": sum(e["statuses"]["OK"] for e in prof_eps),
                    "stale_ticks": sum(
                        e["statuses"]["REJECT_STALE_INPUT"] for e in prof_eps
                    ),
                    "ood_ticks": sum(
                        e["statuses"]["REJECT_OUT_OF_DOMAIN"] for e in prof_eps
                    ),
                    "min_clearance_m": min(e["min_clearance_m"] for e in prof_eps),
                    "parity_checked_ticks": sum(
                        e["parity_checked_ticks"] for e in prof_eps
                    ),
                    "int8_mismatches": sum(e["int8_mismatches"] for e in prof_eps),
                    "wire_mismatches": sum(e["wire_mismatches"] for e in prof_eps),
                    "action_mismatches": sum(e["action_mismatches"] for e in prof_eps),
                    "max_prob_abs_err": max(e["max_prob_abs_err"] for e in prof_eps),
                    "max_action_abs_err": max(e["max_action_abs_err"] for e in prof_eps),
                    "non_success_cases": [
                        f"{e['scene']}:{e['seed']}({e['outcome']})"
                        for e in prof_eps
                        if not e["success"]
                    ],
                }
            )

        manifest_path = Path(weights_dir) / f"{model_name}_manifest.json"
        weight_bytes: int | None = None
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            weight_bytes = manifest["memory"]["weight_bytes"]

        model_info = {
            "model_name": model_name,
            "feature_mode": resolved_mode,
            "model_version": c_desc.model_version,
            "catalogue_version": c_desc.catalogue_version,
            "input_count": c_desc.input_count,
            "feature_count": c_desc.feature_count,
            "layer_count": c_desc.layer_count,
            "required_arena_bytes": c_desc.required_arena_bytes,
            "weight_bytes": weight_bytes,
        }

    rules_by_prof = {row["profile"]: row for row in rules_report["profiles"]}
    comparison_rows: list[dict[str, Any]] = []
    for s_row in student_profiles:
        r_row = rules_by_prof[s_row["profile"]]
        comparison_rows.append(
            {
                "profile": s_row["profile"],
                "episodes": s_row["episodes"],
                "rules_success": r_row["success"],
                "rules_collision": r_row["collision"],
                "rules_timeout": r_row["timeout"],
                "student_success": s_row["success"],
                "student_collision": s_row["collision"],
                "student_timeout": s_row["timeout"],
                "delta_success": s_row["success"] - r_row["success"],
                "student_min_clearance_m": s_row["min_clearance_m"],
                "rules_min_clearance_m": r_row["min_clearance_m"],
                "student_int8_mismatches": s_row["int8_mismatches"],
                "student_wire_mismatches": s_row["wire_mismatches"],
                "student_action_mismatches": s_row["action_mismatches"],
                "student_non_success_cases": s_row["non_success_cases"],
            }
        )

    student_totals = {
        "episodes": len(student_episodes),
        "ticks": sum(e["ticks"] for e in student_episodes),
        "success": sum(int(e["success"]) for e in student_episodes),
        "collision": sum(int(e["collision"]) for e in student_episodes),
        "timeout": sum(int(e["timeout"]) for e in student_episodes),
        "parity_checked": qmodel is not None,
        "parity_checked_ticks": sum(
            e["parity_checked_ticks"] for e in student_episodes
        ),
        "int8_mismatches": sum(e["int8_mismatches"] for e in student_episodes),
        "wire_mismatches": sum(e["wire_mismatches"] for e in student_episodes),
        "action_mismatches": sum(e["action_mismatches"] for e in student_episodes),
        "max_prob_abs_err": max(
            (e["max_prob_abs_err"] for e in student_episodes), default=0.0
        ),
        "max_action_abs_err": max(
            (e["max_action_abs_err"] for e in student_episodes), default=0.0
        ),
    }

    return {
        "schema": BENCHMARK_SCHEMA,
        "created_at": datetime.now(UTC).isoformat(),
        "model": model_info,
        "seeds": list(seed_tuple),
        "scenes": list(scene_tuple),
        "comparison": comparison_rows,
        "rules_totals": rules_report["totals"],
        "student_totals": student_totals,
        "student_episodes": student_episodes,
        "qualification_flags": {
            "synthetic_only": True,
            "training_approved": False,
            "real_input_qualified": False,
            "safety_qualified": False,
            "command_admission_qualified": False,
        },
    }


def format_comparison_markdown(report: dict[str, Any]) -> str:
    """Render side-by-side rules vs INT8 student Markdown benchmark table."""
    m = report["model"]
    r_tot = report["rules_totals"]
    s_tot = report["student_totals"]
    w_str = f"{m['weight_bytes']} B" if m["weight_bytes"] is not None else "n/a"
    mode_str = m.get("feature_mode", "stateless")
    parity_str = (
        f"verified ({s_tot.get('parity_checked_ticks', 0)} ticks, "
        f"max_prob_err={s_tot.get('max_prob_abs_err', 0.0):.2e})"
        if s_tot.get("parity_checked", False)
        else "unchecked"
    )
    lines = [
        f"### Demo Task #1: C11 INT8 Student (`{m['model_name']}`) vs Frozen Rules (`a3c7e56`)",
        "",
        (
            f"_Synthetic closed-loop benchmark only (`mode={mode_str}`, "
            f"`inputs={m['input_count']}`, `weights={w_str}`, "
            f"`arena={m['required_arena_bytes']} B`, `seeds={report['seeds']}`, "
            f"`parity={parity_str}`); "
            "not physical VL53L8CX or NUCLEO-N657X0-Q / STM32N6 qualification._"
        ),
        "",
        "| Profile | Rules OK | Rules Coll | Student OK | Student Coll | Student T/O | INT8 Diff | Wire Diff | Student Exposed |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for row in report["comparison"]:
        exposed = ", ".join(row["student_non_success_cases"]) or "none"
        lines.append(
            f"| `{row['profile']}` | {row['rules_success']}/{row['episodes']} "
            f"| {row['rules_collision']} | {row['student_success']}/{row['episodes']} "
            f"| {row['student_collision']} | {row['student_timeout']} "
            f"| {row['student_int8_mismatches']} | {row['student_wire_mismatches']} "
            f"| {exposed} |"
        )
    lines.extend(
        [
            "",
            (
                f"**Totals ({s_tot['episodes']} episodes):** "
                f"rules={r_tot['success']}/{r_tot['episodes']} (coll={r_tot['collision']}), "
                f"student={s_tot['success']}/{s_tot['episodes']} "
                f"(coll={s_tot['collision']}, timeout={s_tot['timeout']}), "
                f"int8_diff={s_tot['int8_mismatches']}, "
                f"wire_diff={s_tot['wire_mismatches']}, "
                f"action_diff={s_tot['action_mismatches']}"
            ),
        ]
    )
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark exported C11 INT8 rover student vs frozen rules baseline."
    )
    parser.add_argument("--weights-dir", type=Path, required=True)
    parser.add_argument("--model-name", type=str, default="rover_demo_v1")
    parser.add_argument(
        "--checkpoint",
        type=Path,
        default=None,
        help="Optional calibrated checkpoint.pt to actively verify 0-LSB INT8 trunk and wire parity per tick",
    )
    parser.add_argument(
        "--calibration-inputs",
        type=Path,
        default=None,
        help="Optional calibration_inputs.npy path (defaults to <checkpoint_dir>/calibration_inputs.npy)",
    )
    parser.add_argument(
        "--feature-mode",
        type=str,
        default="auto",
        choices=("auto", *FEATURE_MODES),
        help="Input feature mode (default: auto-detected from compiled model_desc.input_count)",
    )
    parser.add_argument(
        "--profiles",
        type=str,
        default="baseline,noise_elevated,dropout_elevated",
        help="Comma-separated StressProfile names or 'all'",
    )
    parser.add_argument("--seeds", type=str, default="20261020")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.calibration_inputs is not None and args.checkpoint is None:
        parser.error("--calibration-inputs requires --checkpoint")

    qmodel = (
        load_quantized_reference(args.checkpoint, args.calibration_inputs)
        if args.checkpoint is not None
        else None
    )

    profiles = (
        STRESS_PROFILES
        if args.profiles == "all"
        else tuple(PROFILES_BY_NAME[p.strip()] for p in args.profiles.split(",") if p.strip())
    )
    seeds = tuple(int(s.strip()) for s in args.seeds.split(",") if s.strip())
    report = benchmark_student_vs_rules(
        weights_dir=args.weights_dir,
        model_name=args.model_name,
        qmodel=qmodel,
        feature_mode=None if args.feature_mode == "auto" else args.feature_mode,
        profiles=profiles,
        seeds=seeds,
    )
    print(format_comparison_markdown(report))
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    if qmodel is not None:
        s_tot = report["student_totals"]
        if (
            s_tot["parity_checked_ticks"] <= 0
            or s_tot["int8_mismatches"] > 0
            or s_tot["wire_mismatches"] > 0
            or s_tot["action_mismatches"] > 0
        ):
            print(
                "ERROR: closed-loop C11 vs Python quantized parity check failed: "
                f"checked_ticks={s_tot['parity_checked_ticks']}, "
                f"int8_diff={s_tot['int8_mismatches']}, "
                f"wire_diff={s_tot['wire_mismatches']}, "
                f"action_diff={s_tot['action_mismatches']}",
                file=sys.stderr,
            )
            return 1
    return 0


__all__ = [
    "BENCHMARK_SCHEMA",
    "benchmark_student_vs_rules",
    "c_student_decide_frame",
    "compile_student_library",
    "format_comparison_markdown",
    "load_quantized_reference",
    "run_student_episode",
]


if __name__ == "__main__":
    raise SystemExit(main())
