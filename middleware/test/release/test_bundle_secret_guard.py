"""Post-PyInstaller secret scan in the release packagers (#493)."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from tools.release import bundle_guard, package_linux, package_windows
from tools.release.bundle_guard import SecretMaterialError, assert_bundle_clean, find_secret_paths

# Shapes of what the 1.0.0 artifacts actually shipped, plus the other
# credential file types the app or its tooling can produce.
SECRET_FILES = [
    "_internal/assets/secrets/my_keystore-a.p12",
    "_internal/assets/secrets/my_secure_data-a.vault",
    "_internal/assets/secrets/listings.json.enc",
    "_internal/assets/api/client_secret.json.enc",
    "_internal/assets/api/README.md",
    "_internal/assets/secrets/anything.bin",
    "_internal/certs/signing.pfx",
    "_internal/pepper-a.txt",
    "_internal/submodules/CRE/token.json",
    "_internal/submodules/HIE/client_secret_123.apps.googleusercontent.com.json",
    "_internal/submodules/ASP/.env",
    "_internal/submodules/ASP/prod.env",
    "_internal/submodules/ASP/.env.local",
    "_internal/ASSETS/Secrets/KEY.P12",
]

CLEAN_FILES = [
    "ImageToolkitApp",
    "_internal/assets/images/image_toolkit_icon.png",
    "_internal/assets/fonts/Inter-Regular.ttf",
    "_internal/configs/base.yaml",
    "_internal/middleware/src/database/unified/schema.sql",
    "_internal/certifi/cacert.pem",
    "_internal/_tcl_data/encoding/cp1252.enc",
    "_internal/comfyui_frontend_package/static/assets/api-CKi7iT2K.js",
    "_internal/comfyui_frontend_package/static/assets/SecretsPanel-BDqRLOwu.js",
    "_internal/gui/src/secrets_dialog.py",
    "_internal/submodules/ASP/.env.example",
]


def _tree(root: Path, files: list[str]) -> Path:
    for rel in files:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    return root


@pytest.mark.parametrize("rel", SECRET_FILES)
def test_secret_file_is_flagged(tmp_path, rel):
    dist = _tree(tmp_path / "dist", [*CLEAN_FILES, rel])
    assert find_secret_paths(dist) == [dist / rel]
    with pytest.raises(SecretMaterialError, match="refusing to package"):
        assert_bundle_clean(dist)


def test_clean_bundle_passes(tmp_path):
    dist = _tree(tmp_path / "dist", CLEAN_FILES)
    assert find_secret_paths(dist) == []
    assert_bundle_clean(dist)


def test_match_is_relative_to_the_bundle_root(tmp_path):
    # Building from a checkout that happens to sit under assets/api must not trip the guard.
    dist = _tree(tmp_path / "assets" / "api" / "dist", CLEAN_FILES)
    assert find_secret_paths(dist) == []


def test_missing_root_is_an_error_not_a_pass(tmp_path):
    with pytest.raises(FileNotFoundError):
        find_secret_paths(tmp_path / "nope")


def test_error_lists_offending_paths_and_truncates(tmp_path):
    dist = _tree(tmp_path / "dist", [f"_internal/assets/secrets/k{i}.p12" for i in range(5)])
    with pytest.raises(SecretMaterialError) as info:
        assert_bundle_clean(dist, limit=2)
    msg = str(info.value)
    assert "5 secret-looking file(s)" in msg
    assert str(Path("_internal/assets/secrets/k0.p12")) in msg
    assert "... and 3 more" in msg


def test_cli_exit_codes(tmp_path, capsys):
    clean = _tree(tmp_path / "clean", CLEAN_FILES)
    dirty = _tree(tmp_path / "dirty", ["_internal/assets/secrets/k.p12"])
    assert bundle_guard.main([str(clean)]) == 0
    assert bundle_guard.main([str(clean), str(dirty)]) == 1
    assert "k.p12" in capsys.readouterr().err
    assert bundle_guard.main([str(tmp_path / "nope")]) == 1
    assert bundle_guard.main([]) == 2


@pytest.mark.parametrize("script", ["package_linux.py", "package_windows.py"])
def test_scripts_import_the_guard_when_run_directly(script, tmp_path):
    # CI runs `python tools/release/package_*.py`: no package, and sys.path[0]
    # is the script's directory. Reproduce that without running main().
    path = Path(package_linux.__file__).with_name(script)
    code = (
        "import runpy, sys; "
        f"sys.path[0] = {str(path.parent)!r}; "
        f"runpy.run_path({str(path)!r}, run_name='not_main'); print('ok')"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


# -- wiring: the packagers must stop before writing any artifact ------------


@pytest.fixture
def no_external_calls(monkeypatch, tmp_path):
    def _forbidden(*_a, **_k):
        raise AssertionError("packaging tool ran despite secret material in the bundle")

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(package_linux.subprocess, "run", _forbidden)
    monkeypatch.setattr(package_linux, "ensure_appimagetool", _forbidden)
    return _forbidden


def _dirty_dist(tmp_path: Path) -> Path:
    return _tree(tmp_path / "dist" / "ImageToolkit", [*CLEAN_FILES, "_internal/assets/secrets/my_keystore-a.p12"])


def test_linux_main_refuses_before_packaging(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(package_linux, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(package_linux, "get_app_version", lambda: "9.9.9")
    monkeypatch.setattr(package_linux, "build_pyinstaller", lambda: _dirty_dist(tmp_path))
    monkeypatch.setattr(package_linux, "package_appimage", lambda *a: calls.append("appimage"))
    monkeypatch.setattr(package_linux, "package_deb", lambda *a: calls.append("deb"))
    with pytest.raises(SecretMaterialError):
        package_linux.main()
    assert calls == []


def test_linux_main_packages_a_clean_bundle(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(package_linux, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(package_linux, "get_app_version", lambda: "9.9.9")
    monkeypatch.setattr(package_linux, "build_pyinstaller", lambda: _tree(tmp_path / "dist" / "App", CLEAN_FILES))
    monkeypatch.setattr(package_linux, "package_appimage", lambda *a: calls.append("appimage"))
    monkeypatch.setattr(package_linux, "package_deb", lambda *a: calls.append("deb"))
    package_linux.main()
    assert calls == ["appimage", "deb"]


def test_appimage_staging_is_scanned(no_external_calls, tmp_path):
    with pytest.raises(SecretMaterialError, match="AppDir; refusing"):
        package_linux.package_appimage(_dirty_dist(tmp_path), tmp_path, "9.9.9")


def test_deb_staging_is_scanned(no_external_calls, monkeypatch, tmp_path):
    monkeypatch.setattr(package_linux.shutil, "which", lambda _name: "/usr/bin/dpkg-deb")
    with pytest.raises(SecretMaterialError, match="pkg; refusing"):
        package_linux.package_deb(_dirty_dist(tmp_path), tmp_path, "9.9.9")


def test_windows_main_refuses_before_zipping(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(package_windows, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(package_windows, "get_app_version", lambda: "9.9.9")
    monkeypatch.setattr(package_windows, "build_crypto_lib", lambda: None)
    monkeypatch.setattr(package_windows, "build_base_extension", lambda: None)
    monkeypatch.setattr(package_windows, "build_pyinstaller", lambda: _dirty_dist(tmp_path))
    monkeypatch.setattr(package_windows, "package_zip", lambda *a: calls.append("zip"))
    with pytest.raises(SecretMaterialError):
        package_windows.main()
    assert calls == []
