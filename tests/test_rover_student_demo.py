"""Slice 4b end-to-end tests: Demo Task #1 <32 KiB INT8 rover student vs frozen rules."""

import json
import shutil

import numpy as np
import pytest

from export.harness_export import quantize_student
from interface.protocol import Status, decode_decision
from sim.rover import Config, RoverEnv, make_scenario, state_from_observation
from sim.rules import RuleSettings
from sim.rules_stress import PROFILES_BY_NAME, SCENES
from sim.student_benchmark import (
    benchmark_student_vs_rules,
    format_comparison_markdown,
    load_quantized_reference,
    main,
)
from train import TrainConfig, load_checkpoint, resolve_architecture
from train.rover_demo import (
    FEATURE_MODES,
    ROVER_WEIGHT_BUDGET_BYTES,
    RoverFlankTracker,
    collect_rover_oracle_dataset,
    infer_feature_mode_from_input_count,
    observation_to_features,
    pre_inference_reject_status,
    rover_student_spec,
    rover_task_spec,
    select_calibration_inputs,
    train_and_export_rover_demo,
)


def test_rover_spec_feature_packing_and_pre_inference_guards():
    task = rover_task_spec()
    student = rover_student_spec(model_version=1)
    resolved = resolve_architecture(task, student)
    assert task.catalogue_version == 1
    assert task.input_count == 132
    assert resolved.feature_count == 32
    assert resolved.required_arena_bytes <= 2048

    cfg = Config()
    settings = RuleSettings()
    env = RoverEnv(cfg, make_scenario("clear", seed=1))
    obs, _ = env.reset(seed=1)
    state = state_from_observation(obs)

    # Fresh reset has tof_sample_tick=None -> must fail closed as REJECT_STALE_INPUT
    assert pre_inference_reject_status(obs, state, cfg, settings) == Status.REJECT_STALE_INPUT

    # Advance until ToF is available and verify feature packing + OOD dropout guard
    for _ in range(cfg.latency_ticks + 2):
        obs, _, _, _, _ = env.step(np.zeros(2))
    state = state_from_observation(obs)
    assert pre_inference_reject_status(obs, state, cfg, settings) is None

    feat = observation_to_features(obs, cfg)
    assert feat.shape == (132,)
    assert feat.dtype == np.float32
    assert np.isfinite(feat).all()
    assert float(feat[:64].min()) >= 0.0 and float(feat[:64].max()) <= 1.0
    assert set(np.unique(feat[64:128]).tolist()).issubset({0.0, 1.0})

    # Full-column dropout -> REJECT_OUT_OF_DOMAIN
    ood_obs = dict(obs)
    ood_valid = np.asarray(obs["tof_valid"], dtype=bool).copy()
    ood_valid[:, 3] = False
    ood_obs["tof_valid"] = ood_valid
    assert (
        pre_inference_reject_status(ood_obs, state, cfg, settings)
        == Status.REJECT_OUT_OF_DOMAIN
    )


def test_rover_demo_end_to_end_train_export_c11_benchmark(tmp_path):
    if shutil.which("cc") is None:
        pytest.skip("host C compiler unavailable")

    train_profiles = tuple(
        PROFILES_BY_NAME[name]
        for name in ("baseline", "noise_elevated", "dropout_elevated")
    )
    dataset = collect_rover_oracle_dataset(
        profiles=train_profiles,
        scenes=SCENES,
        seeds=(20261201, 20261202, 20261203),
        use_memory=True,
        jitter_prob=0.10,
        jitter_seed=20261212,
    )
    assert dataset.episode_count == 36
    assert dataset.inputs.shape[1] == 132
    assert dataset.inputs.shape[0] >= 500

    out_dir = tmp_path / "rover_demo"
    summary = train_and_export_rover_demo(
        out_dir,
        dataset=dataset,
        model_name="rover_demo_v1",
        model_version=1,
        train_config=TrainConfig(epochs=35, batch_size=64, lr=1e-2, seed=20261212),
        split_seed=20261212,
    )

    # Verify compact STM32 budget (<32 KiB INT8 weights, small arena)
    mem = summary["export_manifest"]["memory"]
    assert mem["weight_bytes"] < ROVER_WEIGHT_BUDGET_BYTES
    assert mem["weight_bytes"] < 16 * 1024
    assert mem["required_arena_bytes"] <= 2048

    # Verify ONNX static opset-13 QDQ trunk + 100-byte catalogue-1 student wire goldens
    int8_graph = summary["export_manifest"]["onnx"]["int8_graph"]
    assert int8_graph["opsets"] == {"": 13}
    assert int8_graph["shapes"]["input"] == [1, 132]
    assert int8_graph["shapes"]["output"] == [1, 32]

    golden = json.loads(
        (out_dir / "export" / "rover_demo_v1_golden.json").read_text(encoding="utf-8")
    )
    assert len(golden["samples"]) >= 8
    for sample in golden["samples"]:
        wire = bytes.fromhex(sample["wire_frame_hex"])
        assert len(wire) == 100
        dec = decode_decision(wire)
        assert dec.catalogue_version == 1
        assert dec.model_version == 1
        assert len(dec.answers) == 3

    # Verify training metrics are well above chance and qualification flags stay False
    val_metrics = summary["train_metrics"]["val_post_calibration"]
    test_metrics = summary["train_metrics"]["test_post_calibration"]
    assert val_metrics["mean_accuracy"] >= 0.78
    assert test_metrics["mean_accuracy"] >= 0.75
    assert test_metrics["heads"]["path_blocked"]["accuracy"] >= 0.80
    assert all(v is False for v in summary["qualification_flags"].values())

    # Load calibrated folded checkpoint to build Python QuantizedModel for 0-LSB C11 parity
    folded_model, _ = load_checkpoint(out_dir / "train" / "checkpoint.pt", folded=True)
    split_manifest = json.loads(
        (out_dir / "train" / "split_manifest.json").read_text(encoding="utf-8")
    )
    train_idx = split_manifest["splits"]["train"]["indices"]
    cal_x = select_calibration_inputs(dataset.inputs[train_idx], max_samples=256)
    qmodel = quantize_student(folded_model, cal_x)

    # Closed-loop side-by-side C11 benchmark on held-out seed 20261020
    bench_profiles = tuple(
        PROFILES_BY_NAME[name]
        for name in ("baseline", "noise_elevated", "dropout_elevated")
    )
    report = benchmark_student_vs_rules(
        weights_dir=out_dir / "export",
        model_name="rover_demo_v1",
        qmodel=qmodel,
        profiles=bench_profiles,
        scenes=SCENES,
        seeds=(20261020,),
        use_memory=True,
    )

    assert report["schema"] == "micro-classifier/rover-student-benchmark/1"
    assert report["qualification_flags"]["training_approved"] is False
    assert report["qualification_flags"]["command_admission_qualified"] is False
    # Exact 0-LSB INT8 trunk parity, 0 wire mismatches, 0 host-action mismatches in closed loop
    assert report["student_totals"]["int8_mismatches"] == 0
    assert report["student_totals"]["wire_mismatches"] == 0
    assert report["student_totals"]["action_mismatches"] == 0
    assert report["rules_totals"]["success"] == 12
    assert report["rules_totals"]["collision"] == 0
    # Student must succeed on clear + obstacle baseline episodes at minimum
    baseline_eps = {
        (e["profile"], e["scene"]): e for e in report["student_episodes"]
    }
    assert baseline_eps[("baseline", "clear")]["success"] is True
    assert report["student_totals"]["success"] >= 6

    md = format_comparison_markdown(report)
    assert "Demo Task #1: C11 INT8 Student (`rover_demo_v1`) vs Frozen Rules" in md
    assert "int8_diff=0" in md
    print("\n" + md)


@pytest.mark.parametrize(
    ("mode", "expected_inputs"),
    [("stateless", 132), ("history", 261), ("flank", 141), ("history_flank", 269)],
)
def test_rover_feature_modes_shapes_and_flank_tracker(mode, expected_inputs):
    assert mode in FEATURE_MODES
    task = rover_task_spec(feature_mode=mode)
    student = rover_student_spec(model_version=1, feature_mode=mode)
    resolved = resolve_architecture(task, student)
    assert task.input_count == expected_inputs
    assert infer_feature_mode_from_input_count(expected_inputs) == mode
    assert resolved.feature_count == 32
    assert resolved.required_arena_bytes <= 2048

    cfg = Config()
    settings = RuleSettings()
    env = RoverEnv(cfg, make_scenario("obstacle", seed=20261020))
    obs, _ = env.reset(seed=20261020)
    tracker = RoverFlankTracker()
    for _ in range(cfg.latency_ticks + 4):
        obs, _, _, _, _ = env.step(np.array([0.4, 0.2]))
    feat = observation_to_features(
        obs, cfg, settings=settings, feature_mode=mode, flank_tracker=tracker
    )
    assert feat.shape == (expected_inputs,)
    assert feat.dtype == np.float32
    assert np.isfinite(feat).all()
    if mode in ("flank", "history_flank"):
        flank_bins = feat[-8:]
        assert float(flank_bins.min()) >= 0.0 and float(flank_bins.max()) <= 1.0


def test_rover_history_flank_with_train_only_dagger_c11_parity(tmp_path):
    if shutil.which("cc") is None:
        pytest.skip("host C compiler unavailable")

    dataset = collect_rover_oracle_dataset(
        profiles=(PROFILES_BY_NAME["baseline"],),
        scenes=("clear", "obstacle", "slalom"),
        seeds=(20261201, 20261202),
        use_memory=True,
        jitter_prob=0.10,
        jitter_seed=20261212,
        feature_mode="history_flank",
    )
    assert dataset.feature_mode == "history_flank"
    assert dataset.inputs.shape[1] == 269

    out_dir = tmp_path / "rover_hf"
    summary = train_and_export_rover_demo(
        out_dir,
        dataset=dataset,
        model_name="rover_hf_v1",
        model_version=2,
        feature_mode="history_flank",
        dagger_rounds=1,
        train_config=TrainConfig(epochs=12, batch_size=64, lr=1e-2, seed=20261212),
        split_seed=20261212,
    )
    assert summary["feature_mode"] == "history_flank"
    assert summary["dagger_rounds"] == 1
    assert summary["dagger_samples_added"] > 0
    mem = summary["export_manifest"]["memory"]
    assert mem["weight_bytes"] < ROVER_WEIGHT_BUDGET_BYTES
    assert mem["weight_bytes"] < 16 * 1024
    assert mem["required_arena_bytes"] <= 2048

    folded_model, _ = load_checkpoint(out_dir / "train" / "checkpoint.pt", folded=True)
    cal_x = np.load(out_dir / "train" / "calibration_inputs.npy")
    qmodel = quantize_student(folded_model, cal_x)

    report = benchmark_student_vs_rules(
        weights_dir=out_dir / "export",
        model_name="rover_hf_v1",
        qmodel=qmodel,
        profiles=(PROFILES_BY_NAME["baseline"],),
        scenes=("clear", "obstacle"),
        seeds=(20261020,),
        use_memory=True,
    )
    assert report["model"]["feature_mode"] == "history_flank"
    assert report["student_totals"]["parity_checked"] is True
    assert report["student_totals"]["parity_checked_ticks"] > 0
    assert report["student_totals"]["int8_mismatches"] == 0
    assert report["student_totals"]["wire_mismatches"] == 0
    assert report["student_totals"]["action_mismatches"] == 0

    # Verify CLI --checkpoint wiring actively checks per-tick 0-LSB INT8 & wire parity
    cli_json = tmp_path / "cli_benchmark.json"
    rc = main(
        [
            "--weights-dir",
            str(out_dir / "export"),
            "--checkpoint",
            str(out_dir / "train" / "checkpoint.pt"),
            "--model-name",
            "rover_hf_v1",
            "--profiles",
            "baseline",
            "--seeds",
            "20261020",
            "--output",
            str(cli_json),
        ]
    )
    assert rc == 0
    cli_report = json.loads(cli_json.read_text(encoding="utf-8"))
    assert cli_report["student_totals"]["parity_checked"] is True
    assert cli_report["student_totals"]["parity_checked_ticks"] > 0
    assert cli_report["student_totals"]["int8_mismatches"] == 0
    assert cli_report["student_totals"]["wire_mismatches"] == 0
    assert cli_report["student_totals"]["action_mismatches"] == 0
    assert "parity=verified" in format_comparison_markdown(cli_report)

    with pytest.raises(FileNotFoundError):
        load_quantized_reference(
            out_dir / "train" / "checkpoint.pt", tmp_path / "missing_cal.npy"
        )
    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--weights-dir",
                str(out_dir / "export"),
                "--calibration-inputs",
                str(out_dir / "train" / "calibration_inputs.npy"),
            ]
        )
    assert exc_info.value.code != 0
