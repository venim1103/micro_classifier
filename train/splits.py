"""Deterministic train/val/test split manifests with zero-overlap verification."""

import hashlib
import json
import math
from collections.abc import Sequence
from typing import Any

import numpy as np

SPLIT_SCHEMA = "micro-classifier/train-split-manifest/1"
SPLIT_NAMES = ("train", "val", "test")


def _canonical_sha256(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def make_split_manifest(
    sample_ids: Sequence[str],
    *,
    group_ids: Sequence[str] | None = None,
    ratios: tuple[float, float, float] = (0.7, 0.15, 0.15),
    seed: int = 20261211,
    task_name: str = "",
) -> dict[str, Any]:
    """Create a deterministic, non-overlapping train/val/test split manifest."""
    ids = [str(s) for s in sample_ids]
    if len(ids) < 3:
        raise ValueError("at least 3 samples are required for train/val/test splits")
    if any(not s.strip() for s in ids):
        raise ValueError("sample_ids must be non-empty strings")
    if len(set(ids)) != len(ids):
        raise ValueError("sample_ids must be unique")

    if len(ratios) != 3 or any(not math.isfinite(r) or r <= 0.0 for r in ratios):
        raise ValueError("ratios must be three positive finite numbers")
    r_sum = sum(ratios)
    norm_ratios = tuple(r / r_sum for r in ratios)

    rng = np.random.default_rng(seed)

    groups_list: list[str] | None = None
    if group_ids is not None:
        groups_list = [str(g) for g in group_ids]
        if len(groups_list) != len(ids):
            raise ValueError("group_ids must have the same length as sample_ids")
        if any(not g.strip() for g in groups_list):
            raise ValueError("group_ids must be non-empty strings")

        group_to_indices: dict[str, list[int]] = {}
        for idx, grp in enumerate(groups_list):
            group_to_indices.setdefault(grp, []).append(idx)
        unique_groups = sorted(group_to_indices)
        if len(unique_groups) < 3:
            raise ValueError("at least 3 distinct groups are required for grouped splits")
        order = rng.permutation(len(unique_groups))
        n_groups = len(unique_groups)
        n_val = max(1, round(n_groups * norm_ratios[1]))
        n_test = max(1, round(n_groups * norm_ratios[2]))
        if n_val + n_test >= n_groups:
            n_val = 1
            n_test = 1
        n_train = n_groups - n_val - n_test

        split_groups = {
            "train": [unique_groups[i] for i in order[:n_train]],
            "val": [unique_groups[i] for i in order[n_train : n_train + n_val]],
            "test": [unique_groups[i] for i in order[n_train + n_val :]],
        }
        partitions: dict[str, list[int]] = {
            name: sorted(idx for g in g_list for idx in group_to_indices[g])
            for name, g_list in split_groups.items()
        }
    else:
        n = len(ids)
        order = rng.permutation(n)
        n_val = max(1, round(n * norm_ratios[1]))
        n_test = max(1, round(n * norm_ratios[2]))
        if n_val + n_test >= n:
            n_val = 1
            n_test = 1
        n_train = n - n_val - n_test
        partitions = {
            "train": sorted(int(i) for i in order[:n_train]),
            "val": sorted(int(i) for i in order[n_train : n_train + n_val]),
            "test": sorted(int(i) for i in order[n_train + n_val :]),
        }

    split_records: dict[str, dict[str, Any]] = {}
    for name in SPLIT_NAMES:
        idxs = partitions[name]
        s_ids = [ids[i] for i in idxs]
        rec: dict[str, Any] = {
            "count": len(idxs),
            "indices": idxs,
            "sample_ids": s_ids,
            "ids_sha256": _canonical_sha256(s_ids),
        }
        if groups_list is not None:
            g_unique = sorted({groups_list[i] for i in idxs})
            rec["groups"] = g_unique
            rec["groups_sha256"] = _canonical_sha256(g_unique)
        split_records[name] = rec

    body = {
        "schema": SPLIT_SCHEMA,
        "task_name": task_name,
        "seed": int(seed),
        "ratios": [float(r) for r in norm_ratios],
        "grouped": groups_list is not None,
        "total_samples": len(ids),
        "qualification_flags": {
            "training_approved": False,
            "real_input_qualified": False,
            "safety_qualified": False,
            "command_admission_qualified": False,
        },
        "splits": split_records,
    }
    manifest = {**body, "manifest_sha256": _canonical_sha256(body)}
    validate_split_manifest(manifest)
    return manifest


def validate_split_manifest(
    manifest: dict[str, Any],
    *,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Validate split manifest schema, zero sample/group overlap, and SHA-256 digests."""
    if not isinstance(manifest, dict):
        raise TypeError("split manifest must be a dict")
    if manifest.get("schema") != SPLIT_SCHEMA:
        raise ValueError(f"unsupported split manifest schema: {manifest.get('schema')!r}")
    if "manifest_sha256" not in manifest or "splits" not in manifest:
        raise ValueError("split manifest missing required fields")

    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    computed_sha = _canonical_sha256(body)
    if manifest["manifest_sha256"] != computed_sha:
        raise ValueError("split manifest SHA-256 mismatch")
    if expected_sha256 is not None and expected_sha256 != computed_sha:
        raise ValueError("split manifest does not match expected_sha256")

    splits = manifest["splits"]
    if not isinstance(splits, dict) or set(splits) != set(SPLIT_NAMES):
        raise ValueError(f"splits must contain exactly {SPLIT_NAMES}")

    seen_ids: set[str] = set()
    seen_indices: set[int] = set()
    seen_groups: set[str] = set()
    grouped = bool(manifest.get("grouped", False))
    total = 0

    for name in SPLIT_NAMES:
        rec = splits[name]
        if not isinstance(rec, dict):
            raise TypeError(f"split {name!r} must be a dict")
        s_ids = rec.get("sample_ids")
        idxs = rec.get("indices")
        if not isinstance(s_ids, list) or not s_ids:
            raise ValueError(f"split {name!r} sample_ids must be a non-empty list")
        if not isinstance(idxs, list) or len(idxs) != len(s_ids):
            raise ValueError(f"split {name!r} indices length mismatch")
        if rec.get("count") != len(s_ids):
            raise ValueError(f"split {name!r} count mismatch")
        if rec.get("ids_sha256") != _canonical_sha256(s_ids):
            raise ValueError(f"split {name!r} ids_sha256 mismatch")

        for sid in s_ids:
            if not isinstance(sid, str) or not sid.strip():
                raise ValueError(f"split {name!r} contains invalid sample_id")
            if sid in seen_ids:
                raise ValueError(f"sample_id overlap across splits: {sid!r}")
            seen_ids.add(sid)

        for idx in idxs:
            if type(idx) is not int or idx < 0:
                raise ValueError(f"split {name!r} contains invalid index")
            if idx in seen_indices:
                raise ValueError(f"index overlap across splits: {idx}")
            seen_indices.add(idx)

        if grouped:
            grps = rec.get("groups")
            if not isinstance(grps, list) or not grps:
                raise ValueError(f"grouped split {name!r} requires non-empty groups")
            if rec.get("groups_sha256") != _canonical_sha256(grps):
                raise ValueError(f"split {name!r} groups_sha256 mismatch")
            for grp in grps:
                if not isinstance(grp, str) or not grp.strip():
                    raise ValueError(f"split {name!r} contains invalid group")
                if grp in seen_groups:
                    raise ValueError(f"group overlap across splits: {grp!r}")
                seen_groups.add(grp)

        total += len(s_ids)

    if total != manifest.get("total_samples"):
        raise ValueError("total_samples does not match sum of split counts")

    return {
        "valid": True,
        "manifest_sha256": computed_sha,
        "total_samples": total,
        "counts": {name: splits[name]["count"] for name in SPLIT_NAMES},
    }
