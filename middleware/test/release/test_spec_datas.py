"""ImageToolkit.spec must bundle nothing from assets/ but images and fonts (#493).

1.0.0 bundled all of assets/, shipping the keystore, vault and encrypted API
blobs. The spec is executed with stub PyInstaller globals so the check sees the
datas list PyInstaller would, however the spec assembles it.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path, PurePath

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
ALLOWED_ASSET_DIRS = ("images", "fonts")


class _Analysis:
    captured: dict = {}

    def __init__(self, scripts, **kwargs):
        type(self).captured = kwargs
        self.scripts = scripts
        self.binaries = list(kwargs.get("binaries", []))
        self.datas = list(kwargs.get("datas", []))
        self.pure = self.zipped_data = self.zipfiles = []


def _spec_datas(spec: Path, monkeypatch) -> list[tuple[str, str]]:
    hooks = types.ModuleType("PyInstaller.utils.hooks")
    # The real hooks import whole ML stacks; they only add package metadata
    # and package data, never anything under assets/.
    hooks.collect_data_files = lambda *a, **k: []
    hooks.copy_metadata = lambda *a, **k: []
    hooks.collect_all = lambda *a, **k: ([], [], [])
    monkeypatch.setitem(sys.modules, "PyInstaller", types.ModuleType("PyInstaller"))
    monkeypatch.setitem(sys.modules, "PyInstaller.utils", types.ModuleType("PyInstaller.utils"))
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    monkeypatch.setattr(sys, "path", list(sys.path))

    def _stub(*_a, **_k):
        return object()

    namespace = {"SPECPATH": str(spec.parent), "Analysis": _Analysis, "PYZ": _stub, "EXE": _stub, "COLLECT": _stub}
    _Analysis.captured = {}
    exec(compile(spec.read_text(encoding="utf-8"), str(spec), "exec"), namespace)
    assert "datas" in _Analysis.captured, "spec never called Analysis(datas=...)"
    return _Analysis.captured["datas"]


def _forbidden_asset_datas(datas, root: Path) -> list[tuple[str, str]]:
    assets = (root / "assets").resolve()
    allowed = [assets / name for name in ALLOWED_ASSET_DIRS]
    bad = []
    for src, dest in datas:
        src_path = Path(src).resolve()
        dest_parts = PurePath(dest).parts
        swallows_assets = assets.is_relative_to(src_path)
        inside_assets = src_path.is_relative_to(assets) and not any(src_path.is_relative_to(a) for a in allowed)
        bad_dest = dest_parts[:1] == ("assets",) and dest_parts[1:2] not in [(n,) for n in ALLOWED_ASSET_DIRS]
        if swallows_assets or inside_assets or bad_dest:
            bad.append((src, dest))
    return bad


def test_spec_bundles_only_images_and_fonts_from_assets(monkeypatch):
    datas = _spec_datas(REPO_ROOT / "ImageToolkit.spec", monkeypatch)
    assert _forbidden_asset_datas(datas, REPO_ROOT) == []
    # Guards against a vacuous pass if the stubs stop capturing the real list.
    assert {"assets/images", "assets/fonts"} <= {PurePath(dest).as_posix() for _src, dest in datas}


@pytest.mark.parametrize(
    "entry",
    [
        ("{root}/assets", "assets"),
        ("{root}/assets/secrets", "assets/secrets"),
        ("{root}/assets/api", "assets/api"),
        ("{root}/assets/api/client_secret.json.enc", "."),
        ("{root}", "."),
        ("{root}/assets/images", "assets/secrets"),
    ],
)
def test_check_flags_bundling_secret_assets(tmp_path, entry):
    for sub in ("images", "fonts", "secrets", "api"):
        (tmp_path / "assets" / sub).mkdir(parents=True)
    (tmp_path / "assets" / "api" / "client_secret.json.enc").write_bytes(b"x")
    src, dest = entry
    datas = [(src.format(root=tmp_path), dest)]
    assert _forbidden_asset_datas(datas, tmp_path) == datas


def test_check_catches_the_1_0_0_spec(tmp_path, monkeypatch):
    # The pre-#493 datas line, run through the same exec path as the real spec.
    (tmp_path / "assets" / "secrets").mkdir(parents=True)
    spec = tmp_path / "Old.spec"
    spec.write_text(
        "import os\n"
        "ROOT_DIR = os.path.abspath(SPECPATH)\n"
        "datas = [(os.path.join(ROOT_DIR, 'assets'), 'assets')]\n"
        "a = Analysis(['gui/__main__.py'], datas=datas)\n",
        encoding="utf-8",
    )
    datas = _spec_datas(spec, monkeypatch)
    assert _forbidden_asset_datas(datas, tmp_path) == datas
