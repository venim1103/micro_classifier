"""Quarantined synthetic stress-test matrix for Python and C11 rover rules."""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import tempfile
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from interface.native_verify import (
    CDecision,
    CHostAction,
    CRulesConfig,
    CRulesInput,
    CRulesMemory,
    CRulesSettings,
    build_native,
    native_frame,
)
from interface.protocol import (
    RULES_QUESTIONS,
    Status,
    decode_decision,
    decode_state,
    encode_decision,
    encode_state,
)
from sim.rover import Config, RoverEnv, make_scenario, state_from_observation
from sim.rules import RuleMemory, RuleSettings, decide, host_action

SCENES = ("clear", "obstacle", "corridor", "slalom")


@dataclass(frozen=True)
class StressProfile:
    name: str
    description: str
    config: Config
    settings: RuleSettings = field(default_factory=RuleSettings)


STRESS_PROFILES: tuple[StressProfile, ...] = (
    StressProfile(
        name="baseline",
        description="Default synthetic rover profile",
        config=Config(),
    ),
    StressProfile(
        name="noise_elevated",
        description="2.5x ToF range noise (std=0.05 m)",
        config=Config(noise_std=0.05),
    ),
    StressProfile(
        name="noise_extreme",
        description="4.0x ToF range noise (std=0.08 m)",
        config=Config(noise_std=0.08),
    ),
    StressProfile(
        name="dropout_elevated",
        description="7.5x ToF cell dropout (p=0.15)",
        config=Config(dropout=0.15),
    ),
    StressProfile(
        name="dropout_heavy",
        description="15x ToF cell dropout (p=0.30)",
        config=Config(dropout=0.30),
    ),
    StressProfile(
        name="latency_elevated",
        description="2.0x ToF latency (4 ticks, 0.20-0.25 s)",
        config=Config(latency_ticks=4),
    ),
    StressProfile(
        name="latency_extreme",
        description="3.0x ToF latency (6 ticks, 0.30-0.35 s)",
        config=Config(latency_ticks=6),
    ),
    StressProfile(
        name="odom_pos_error",
        description="Goal position error (0.20 m radius)",
        config=Config(odometry_position_error=0.20),
    ),
    StressProfile(
        name="odom_heading_error",
        description="Heading error (+/-0.15 rad)",
        config=Config(odometry_heading_error=0.15),
    ),
    StressProfile(
        name="odom_delayed",
        description="Delayed odometry (2 ticks lag, blind-spot off)",
        config=Config(odometry_latency_ticks=2),
    ),
    StressProfile(
        name="combined_moderate",
        description="Combined moderate degradation (noise+dropout+latency+odom)",
        config=Config(
            noise_std=0.04,
            dropout=0.10,
            latency_ticks=3,
            odometry_position_error=0.10,
            odometry_heading_error=0.10,
            odometry_latency_ticks=1,
        ),
    ),
    StressProfile(
        name="combined_harsh",
        description="Combined harsh degradation (noise+dropout+latency+odom)",
        config=Config(
            noise_std=0.06,
            dropout=0.20,
            latency_ticks=4,
            odometry_position_error=0.20,
            odometry_heading_error=0.15,
            odometry_latency_ticks=2,
        ),
    ),
)

PROFILES_BY_NAME = {profile.name: profile for profile in STRESS_PROFILES}


def c_rules_config(config: Config) -> CRulesConfig:
    c_cfg = CRulesConfig()
    c_cfg.dt = config.dt
    c_cfg.radius = config.radius
    c_cfg.max_speed = config.max_speed
    c_cfg.acceleration = config.acceleration
    c_cfg.max_turn_rate = config.max_turn_rate
    c_cfg.field_of_view = config.field_of_view
    c_cfg.max_range = config.max_range
    c_cfg.noise_std = config.noise_std
    c_cfg.tof_mount_height = (
        0.0 if config.tof_mount_height is None else config.tof_mount_height
    )
    c_cfg.tof_mount_pitch = config.tof_mount_pitch
    c_cfg.latency_ticks = config.latency_ticks
    c_cfg.odometry_latency_ticks = config.odometry_latency_ticks
    c_cfg.history_ticks = config.history_ticks
    c_cfg.has_tof_mount_height = 0 if config.tof_mount_height is None else 1
    return c_cfg


def c_rules_settings(settings: RuleSettings) -> CRulesSettings:
    c_set = CRulesSettings()
    c_set.floor_band_m = settings.floor_band_m
    c_set.max_age_s = 0.0 if settings.max_age_s is None else settings.max_age_s
    c_set.has_max_age_s = 0 if settings.max_age_s is None else 1
    c_set.register_motion = 1 if settings.register_motion else 0
    return c_set


def c_rules_input(observation: dict) -> CRulesInput:
    c_in = CRulesInput()
    c_in.tick = int(observation["tick"])
    c_in.time_s = float(observation["time_s"])
    sample_tick = observation["tof_sample_tick"]
    c_in.has_tof_sample_tick = 0 if sample_tick is None else 1
    c_in.tof_sample_tick = 0 if sample_tick is None else int(sample_tick)
    c_in.tof_age_s = float(observation["tof_age_s"])
    c_in.ego_sample_tick = int(observation.get("ego_sample_tick", observation["tick"]))
    c_in.ego_age_s = float(observation.get("ego_age_s", 0.0))

    ego = np.asarray(observation["ego"], dtype=np.float32)
    for k in range(4):
        c_in.ego[k] = float(ego[k])
    goal = np.asarray(observation["goal_body_m"], dtype=np.float32)
    for k in range(2):
        c_in.goal_body_m[k] = float(goal[k])

    tof_m = np.asarray(observation["tof_m"], dtype=np.float32).reshape(64)
    tof_v = np.asarray(observation["tof_valid"], dtype=np.uint8).reshape(64)
    for cell in range(64):
        c_in.tof_m[cell] = float(tof_m[cell])
        c_in.tof_valid[cell] = int(tof_v[cell])

    if all(
        key in observation
        for key in (
            "history_ego",
            "history_tof_m",
            "history_tof_valid",
            "history_valid",
        )
    ):
        h_ego = np.asarray(observation["history_ego"], dtype=np.float32)
        h_tof = np.asarray(observation["history_tof_m"], dtype=np.float32)
        h_tof_v = np.asarray(observation["history_tof_valid"], dtype=np.uint8)
        h_valid = np.asarray(observation["history_valid"], dtype=np.uint8)
        count = len(h_valid)
        c_in.has_history = 1
        c_in.history_count = count
        for slot in range(min(count, 8)):
            c_in.history_valid[slot] = int(h_valid[slot])
            for k in range(4):
                c_in.history_ego[slot][k] = float(h_ego[slot, k])
            flat_m = h_tof[slot].reshape(64)
            flat_v = h_tof_v[slot].reshape(64)
            for cell in range(64):
                c_in.history_tof_m[slot][cell] = float(flat_m[cell])
                c_in.history_tof_valid[slot][cell] = int(flat_v[cell])
    return c_in


def c_decide_frame(
    codec,
    observation: dict,
    config: Config,
    settings: RuleSettings,
    *,
    memory: CRulesMemory | None = None,
) -> bytes:
    c_in = c_rules_input(observation)
    c_cfg = c_rules_config(config)
    c_set = c_rules_settings(settings)
    c_dec = CDecision()
    if memory is None:
        rc = codec.mc_v0_rules_decide(
            ctypes.byref(c_in),
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            ctypes.byref(c_dec),
        )
    else:
        rc = codec.mc_v0_rules_decide_with_memory(
            ctypes.byref(c_in),
            ctypes.byref(c_cfg),
            ctypes.byref(c_set),
            ctypes.byref(memory),
            ctypes.byref(c_dec),
        )
    if rc != 0:
        raise RuntimeError(f"mc_v0_rules_decide returned error code {rc}")
    return native_frame(codec, c_dec)


def c_host_action(
    codec,
    state_frame: bytes | None,
    decision_frame: bytes | None,
    config: Config,
    settings: RuleSettings,
) -> tuple[np.ndarray, int]:
    c_cfg = c_rules_config(config)
    c_set = c_rules_settings(settings)
    c_act = CHostAction()
    if state_frame is None:
        s_buf = None
        s_len = 0
    else:
        s_buf = (ctypes.c_uint8 * max(1, len(state_frame)))(*state_frame)
        s_len = len(state_frame)
    if decision_frame is None:
        d_buf = None
        d_len = 0
    else:
        d_buf = (ctypes.c_uint8 * max(1, len(decision_frame)))(*decision_frame)
        d_len = len(decision_frame)
    rc = codec.mc_v0_rules_host_action(
        s_buf,
        s_len,
        d_buf,
        d_len,
        ctypes.byref(c_cfg),
        ctypes.byref(c_set),
        ctypes.byref(c_act),
    )
    if rc != 0:
        raise RuntimeError(f"mc_v0_rules_host_action returned error code {rc}")
    return np.array([c_act.speed_m_s, c_act.turn_rate_rad_s], dtype=np.float64), int(
        c_act.admitted
    )


def _surface_clearance_m(env: RoverEnv) -> float:
    px, py = float(env.position[0]), float(env.position[1])
    width, height = env.scenario.bounds
    clearance = min(px, width - px, py, height - py) - env.config.radius
    for ox, oy, orad in env.scenario.obstacles:
        obs_clr = math.hypot(px - ox, py - oy) - orad - env.config.radius
        clearance = min(clearance, obs_clr)
    return float(clearance)


def run_stress_episode(
    codec,
    profile: StressProfile,
    scene: str,
    seed: int,
    *,
    check_reference: bool = False,
    use_memory: bool = False,
) -> dict:
    """Run one closed-loop episode checking Python vs C11 parity on every tick."""
    evaluate_synthetic = None
    if check_reference:
        from sim.navigation import evaluate_synthetic as _eval_synth

        evaluate_synthetic = _eval_synth

    config = profile.config
    settings = profile.settings
    env = RoverEnv(config, make_scenario(scene, seed=seed))
    observation, info = env.reset(seed=seed)

    py_memory = RuleMemory() if use_memory else None
    c_memory = CRulesMemory() if use_memory else None
    if c_memory is not None:
        codec.mc_v0_rules_memory_reset(ctypes.byref(c_memory))

    statuses = {status.name: 0 for status in Status}
    wire_mismatches = 0
    action_mismatches = 0
    max_action_abs_err = 0.0
    first_mismatch = None
    false_clear = 0
    min_clearance_m = _surface_clearance_m(env)
    ticks = 0

    while not env.done:
        state_frame = encode_state(state_from_observation(observation))
        state = decode_state(state_frame)
        module_input = dict(observation)
        module_input["ego"] = np.array(
            [state.velocity_m_s[0], state.angular_velocity_rad_s[2], *state.goal_m[:2]],
            dtype=np.float32,
        )
        module_input["goal_body_m"] = module_input["ego"][2:].copy()

        py_dec = decide(
            module_input, config=config, settings=settings, memory=py_memory
        )
        py_frame = encode_decision(py_dec)
        c_frame = c_decide_frame(
            codec, module_input, config, settings, memory=c_memory
        )

        if c_frame != py_frame:
            wire_mismatches += 1
            if first_mismatch is None:
                c_dec = decode_decision(c_frame)
                first_mismatch = {
                    "tick": ticks,
                    "kind": "wire_frame",
                    "py_status": Status(py_dec.status).name,
                    "c_status": Status(c_dec.status).name,
                    "py_selected": [ans.selected for ans in py_dec.answers],
                    "c_selected": [ans.selected for ans in c_dec.answers],
                }

        py_action = host_action(state_frame, py_frame, config=config, settings=settings)
        c_action, _ = c_host_action(
            codec, state_frame, c_frame, config, settings
        )
        action_err = float(np.max(np.abs(c_action - py_action)))
        max_action_abs_err = max(max_action_abs_err, action_err)
        if action_err > 1e-12:
            action_mismatches += 1
            if first_mismatch is None:
                first_mismatch = {
                    "tick": ticks,
                    "kind": "host_action",
                    "py_action": py_action.tolist(),
                    "c_action": c_action.tolist(),
                    "max_abs_err": action_err,
                }

        statuses[Status(py_dec.status).name] += 1
        if evaluate_synthetic is not None and py_dec.status == Status.OK:
            scenario = replace(
                env.scenario, start=(*env.position.tolist(), float(env.yaw))
            )
            reference = evaluate_synthetic(
                scenario,
                speed=env.speed,
                turn_rate=env.turn_rate,
                tof_age_s=observation["tof_age_s"],
                config=config,
                synthetic_test_only=True,
            )["answers"]
            predicted = RULES_QUESTIONS[py_dec.answers[0].question_id][1][
                py_dec.answers[0].selected
            ]
            if predicted == "false" and reference["path_blocked"] == "true":
                false_clear += 1

        observation, _, _, _, info = env.step(c_action)
        clearance = _surface_clearance_m(env)
        min_clearance_m = min(min_clearance_m, clearance)
        ticks += 1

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
        "wire_mismatches": wire_mismatches,
        "action_mismatches": action_mismatches,
        "max_action_abs_err": max_action_abs_err,
        "first_mismatch": first_mismatch,
        "heuristic_false_clear_vs_reference": false_clear if check_reference else None,
    }


def run_stress_matrix(
    *,
    profiles: tuple[StressProfile, ...] = STRESS_PROFILES,
    scenes: tuple[str, ...] = SCENES,
    seeds: tuple[int, ...] = (20261020,),
    check_reference: bool = False,
    use_memory: bool = False,
    codec=None,
) -> dict:
    """Execute the Python-vs-C11 stress matrix and aggregate per-profile summaries."""
    temp_ctx = None
    if codec is None:
        temp_ctx = tempfile.TemporaryDirectory(prefix="rules_stress_native_")
        codec, _ = build_native(Path(temp_ctx.name), optimization="-O2")

    try:
        episodes = []
        profile_summaries = []
        for profile in profiles:
            prof_eps = []
            for scene in scenes:
                for seed in seeds:
                    ep = run_stress_episode(
                        codec,
                        profile,
                        scene,
                        seed,
                        check_reference=check_reference,
                        use_memory=use_memory,
                    )
                    episodes.append(ep)
                    prof_eps.append(ep)
            profile_summaries.append(
                {
                    "profile": profile.name,
                    "description": profile.description,
                    "config": asdict(profile.config),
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
                    "wire_mismatches": sum(e["wire_mismatches"] for e in prof_eps),
                    "action_mismatches": sum(e["action_mismatches"] for e in prof_eps),
                    "max_action_abs_err": max(
                        e["max_action_abs_err"] for e in prof_eps
                    ),
                    "heuristic_false_clear_vs_reference": (
                        sum(e["heuristic_false_clear_vs_reference"] for e in prof_eps)
                        if check_reference
                        else None
                    ),
                    "non_success_cases": [
                        f"{e['scene']}:{e['seed']}({e['outcome']})"
                        for e in prof_eps
                        if not e["success"]
                    ],
                }
            )
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()

    totals = {
        "profiles": len(profiles),
        "episodes": len(episodes),
        "ticks": sum(e["ticks"] for e in episodes),
        "success": sum(int(e["success"]) for e in episodes),
        "collision": sum(int(e["collision"]) for e in episodes),
        "timeout": sum(int(e["timeout"]) for e in episodes),
        "wire_mismatches": sum(e["wire_mismatches"] for e in episodes),
        "action_mismatches": sum(e["action_mismatches"] for e in episodes),
        "max_action_abs_err": max(
            (e["max_action_abs_err"] for e in episodes), default=0.0
        ),
        "heuristic_false_clear_vs_reference": (
            sum(e["heuristic_false_clear_vs_reference"] for e in episodes)
            if check_reference
            else None
        ),
    }

    return {
        "schema": "micro-classifier/rules-stress-matrix/1",
        "created_at": datetime.now(UTC).isoformat(),
        "scope": {
            "synthetic_only": True,
            "c11_parity_checked": True,
            "reference_checked": bool(check_reference),
            "use_memory": bool(use_memory),
            "training_approved": False,
            "real_input_qualified": False,
            "safety_qualified": False,
            "command_admission_qualified": False,
        },
        "seeds": list(seeds),
        "scenes": list(scenes),
        "profiles": profile_summaries,
        "episodes": episodes,
        "totals": totals,
    }


def format_markdown_table(report: dict) -> str:
    check_ref = report["scope"]["reference_checked"]
    use_mem = report["scope"].get("use_memory", False)
    ref_hdr = " | False Clear" if check_ref else ""
    ref_sep = " | ---: " if check_ref else ""
    mem_tag = ", flank_memory=on" if use_mem else ""
    lines = [
        f"### Python & C11 Rules Stress-Test Matrix (seeds={report['seeds']}{mem_tag})",
        "",
        "_Quarantined synthetic simulation stress diagnostics only — not physical VL53L8CX evidence or Q0-Q4 qualification._",
        "",
        f"| Profile | Success | Coll | T/O | OK | Stale | OOD | Min Clr (m) | Wire Diff | Act Diff{ref_hdr} | Exposed Cases |",
        f"| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---{ref_sep} | --- |",
    ]
    for row in report["profiles"]:
        ref_col = (
            f" | {row['heuristic_false_clear_vs_reference']}" if check_ref else ""
        )
        exposed = ", ".join(row["non_success_cases"]) or "none"
        lines.append(
            f"| `{row['profile']}` | {row['success']}/{row['episodes']} "
            f"| {row['collision']} | {row['timeout']} "
            f"| {row['ok_ticks']} | {row['stale_ticks']} | {row['ood_ticks']} "
            f"| {row['min_clearance_m']:.3f} "
            f"| {row['wire_mismatches']} | {row['action_mismatches']}{ref_col} "
            f"| {exposed} |"
        )
    t = report["totals"]
    ref_tail = (
        f", false_clear={t['heuristic_false_clear_vs_reference']}" if check_ref else ""
    )
    lines.extend(
        [
            "",
            (
                f"**Totals ({t['episodes']} episodes, {t['ticks']} ticks):** "
                f"success={t['success']}/{t['episodes']}, collision={t['collision']}, "
                f"timeout={t['timeout']}, wire_mismatches={t['wire_mismatches']}, "
                f"action_mismatches={t['action_mismatches']}, "
                f"max_action_abs_err={t['max_action_abs_err']:.2e}{ref_tail}"
            ),
        ]
    )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--seeds",
        default="20261020,20261021",
        help="Comma-separated nonnegative integer seeds",
    )
    parser.add_argument(
        "--profiles",
        default="",
        help="Optional comma-separated subset of profile names",
    )
    parser.add_argument(
        "--reference-check",
        action="store_true",
        help="Compare OK ticks against synthetic geometric reference (slower)",
    )
    parser.add_argument(
        "--use-memory",
        action="store_true",
        help="Enable caller-owned RuleMemory / mc_v0_rules_memory flank tracking",
    )
    parser.add_argument("--output", type=Path, help="Optional JSON report output path")
    parser.add_argument("--markdown", type=Path, help="Optional Markdown summary path")
    args = parser.parse_args(argv)

    seeds = tuple(int(tok.strip()) for tok in args.seeds.split(",") if tok.strip())
    if not seeds or any(s < 0 for s in seeds):
        parser.error("--seeds must contain nonnegative integers")
    if args.profiles.strip():
        names = [tok.strip() for tok in args.profiles.split(",") if tok.strip()]
        unknown = [name for name in names if name not in PROFILES_BY_NAME]
        if unknown:
            parser.error(f"unknown stress profile(s): {', '.join(unknown)}")
        selected = tuple(PROFILES_BY_NAME[name] for name in names)
    else:
        selected = STRESS_PROFILES

    report = run_stress_matrix(
        profiles=selected,
        seeds=seeds,
        check_reference=args.reference_check,
        use_memory=args.use_memory,
    )
    markdown = format_markdown_table(report)
    print(markdown)

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n"
        )
    if args.markdown is not None:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(markdown)

    if (
        report["totals"]["wire_mismatches"] != 0
        or report["totals"]["action_mismatches"] != 0
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
