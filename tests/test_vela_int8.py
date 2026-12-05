import json
import shutil
import sys
from collections import namedtuple

import pytest
import torch
import torch.nn.functional as F

from teacher import vela_int8
from teacher.vela_int8 import HostEmbedding, Int8Linear, quantize_int8


def test_quantization_error_is_at_most_half_a_step():
    weight = torch.randn(16, 256).to(torch.bfloat16)
    values, scale = quantize_int8(weight, group_size=64)
    restored = values.view(16, 4, 64).float() * scale.float()[..., None]
    error = (restored - weight.float().view(16, 4, 64)).abs()
    assert values.dtype == torch.int8
    assert values.abs().max() <= 127
    assert torch.all(error <= 0.5001 * scale.float()[..., None])


def test_int8_linear_runs_a_bf16_matmul_close_to_the_original():
    torch.manual_seed(0)
    weight = torch.randn(32, 128)
    layer = Int8Linear(128, 32, group_size=32)
    layer.load(weight)
    inputs = torch.randn(3, 5, 128)
    output = layer(inputs)
    expected = F.linear(inputs, weight)
    assert output.dtype == torch.bfloat16
    assert torch.equal(output, F.linear(inputs.bfloat16(), layer.dequantized_weight()))
    assert (output.float() - expected).norm() / expected.norm() < 0.02
    layer.reference_weight = weight.bfloat16
    assert torch.equal(layer(inputs), F.linear(inputs.bfloat16(), weight.bfloat16()))


def test_host_embedding_is_not_moved_with_the_module():
    table = torch.randn(10, 4)
    embedding = HostEmbedding()
    embedding.weight_host = table
    embedding.to("meta")
    ids = torch.tensor([[1, 2], [3, 9]])
    assert list(embedding.parameters()) == []
    assert torch.equal(embedding(ids), table[ids])


def test_download_rejects_unapproved_revision():
    with pytest.raises(ValueError, match="unapproved revision"):
        vela_int8.download("0" * 40)


def test_download_enforces_free_disk_headroom(monkeypatch):
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _path: usage(100, 90, 39 * 1024**3)
    )
    with pytest.raises(OSError, match="20 GiB free"):
        vela_int8.download()


def test_release_modules_checks_files_before_mutating_sys_path(tmp_path):
    before = list(sys.path)
    with pytest.raises(FileNotFoundError, match="configuration_vela2"):
        vela_int8.release_modules(tmp_path)
    assert sys.path == before


@pytest.mark.parametrize("shard", ["../escape.safetensors", "/abs.safetensors", ".."])
def test_weight_map_rejects_unsafe_shard_paths(tmp_path, shard):
    (tmp_path / "model.safetensors.index.json").write_text(
        json.dumps({"weight_map": {"layer.weight": shard}})
    )
    with pytest.raises(ValueError, match="unsafe weight shard path"):
        vela_int8._weight_map(tmp_path)
