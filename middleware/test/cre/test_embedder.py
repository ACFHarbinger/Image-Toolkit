"""Embedder model loading: fp16 only when CUDA is there. No weights load."""

from __future__ import annotations

import sys
import types

import pytest

from middleware.src.cre.data import embedder as embedder_mod


@pytest.fixture
def fake_flag(monkeypatch):
    seen: list[dict] = []
    mod = types.ModuleType("FlagEmbedding")

    class BGEM3FlagModel:
        def __init__(self, name, **kw):
            seen.append({"name": name, **kw})

    mod.BGEM3FlagModel = BGEM3FlagModel  # pyrefly: ignore [missing-attribute]
    monkeypatch.setitem(sys.modules, "FlagEmbedding", mod)
    monkeypatch.setattr(embedder_mod, "_model", None)
    return seen


@pytest.mark.parametrize("cuda", [True, False])
def test_fp16_follows_cuda(fake_flag, monkeypatch, cuda):
    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: cuda)  # pyrefly: ignore [missing-attribute]
    monkeypatch.setitem(sys.modules, "torch", torch)
    embedder_mod._get_model("m")
    assert fake_flag == [{"name": "m", "use_fp16": cuda}]


def test_no_torch_means_fp32(fake_flag, monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", None)  # import torch -> ImportError
    embedder_mod._get_model("m")
    assert fake_flag[0]["use_fp16"] is False
