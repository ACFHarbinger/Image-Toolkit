"""Synthetic GIF SR corpus. Writes only to a directory outside the repository."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

_REPO_ROOT = Path(__file__).resolve().parents[3]


def ensure_outside_repo(path: Path) -> Path:
    """Corpus and report paths stay out of the git tree."""
    resolved = path.expanduser().resolve()
    if resolved == _REPO_ROOT or _REPO_ROOT in resolved.parents:
        raise ValueError(f"refusing to write evaluation output inside the repo: {resolved}")
    return resolved


def build_synthetic_corpus(output: Path, seed: int = 0) -> Path:
    """Write still pairs, a held clip, a flickering clip, and GIF property cases.

    The directory is the corpus root (``manifest.json`` plus ``cases/`` and
    ``gifs/``). Nothing is downloaded and nothing is written into the repo.
    """
    root = ensure_outside_repo(output)
    root.mkdir(parents=True, exist_ok=True)
    cases = root / "cases"
    gifs = root / "gifs"
    cases.mkdir(exist_ok=True)
    gifs.mkdir(exist_ok=True)
    rng = np.random.default_rng(seed)

    identity = _gradient(64, 80, 0)
    degraded_src = _gradient(96, 96, 1)
    moving = [_moving_square(frame, 72, 72) for frame in range(4)]
    held = [identity, identity.copy(), identity.copy()]
    flicker = [identity, _noise(rng, 64, 80), identity.copy()]

    case_rows = [
        _write_case(cases, "identity", identity, identity.copy(), held),
        _write_case(cases, "gradient", degraded_src, _degrade(degraded_src), moving),
        _write_case(cases, "flicker", identity, _degrade(identity), flicker),
    ]
    gif_rows = [
        _write_gif(
            gifs / "one_frame.gif",
            [_rgba_odd(opaque=True)],
            durations=[80],
            loop=0,
            transparent=False,
        ),
        _write_gif(
            gifs / "transparent.gif",
            [_rgba_odd(opaque=False), _rgba_odd(opaque=True)],
            durations=[40, 120],
            loop=2,
            transparent=True,
        ),
        _write_gif(
            gifs / "variable_duration.gif",
            [_solid(17, 15, (20, 40, 200)), _solid(17, 15, (200, 40, 20)), _solid(17, 15, (20, 180, 40))],
            durations=[40, 80, 160],
            loop=0,
            transparent=False,
        ),
    ]
    manifest = {"version": 1, "cases": case_rows, "gifs": gif_rows}
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return root


def load_manifest(corpus: Path) -> dict[str, object]:
    path = corpus / "manifest.json"
    if not path.is_file():
        raise ValueError(f"corpus has no manifest.json: {corpus}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise ValueError("corpus manifest version must be 1")
    return payload


def _write_case(
    cases: Path,
    case_id: str,
    reference: np.ndarray,
    restored: np.ndarray,
    clip: list[np.ndarray],
) -> dict[str, object]:
    folder = cases / case_id
    clip_dir = folder / "clip"
    clip_dir.mkdir(parents=True, exist_ok=True)
    _save_png(folder / "reference.png", reference)
    _save_png(folder / "restored.png", restored)
    names: list[str] = []
    for index, frame in enumerate(clip):
        name = f"clip/{index:03d}.png"
        _save_png(folder / name, frame)
        names.append(f"cases/{case_id}/{name}")
    return {
        "id": case_id,
        "reference": f"cases/{case_id}/reference.png",
        "restored": f"cases/{case_id}/restored.png",
        "clip": names,
    }


def _write_gif(
    path: Path,
    frames: list[Image.Image],
    durations: list[int],
    loop: int,
    transparent: bool,
) -> dict[str, object]:
    first, *rest = frames
    first.save(
        path,
        save_all=True,
        append_images=rest,
        duration=durations,
        loop=loop,
        disposal=2,
        optimize=False,
    )
    width, height = first.size
    return {
        "id": path.stem,
        "path": f"gifs/{path.name}",
        "frames": len(frames),
        "size": [width, height],
        "loop": loop,
        "durations_ms": durations,
        "transparency": transparent,
        "disposal": 2,
    }


def gif_properties(path: Path) -> dict[str, object]:
    """Properties Pillow actually stored, for the manifest check."""
    with Image.open(path) as image:
        frames = image.n_frames
        durations: list[int] = []
        transparent = False
        disposal: list[int] = []
        for index in range(frames):
            image.seek(index)
            durations.append(int(image.info.get("duration", 0)))
            rgba = image.convert("RGBA")
            if rgba.getextrema()[3][0] < 255:
                transparent = True
            # Pillow stores the GIF disposal method on disposal_method. A header
            # transparency index can exist when no pixel is actually transparent.
            method = getattr(image, "disposal_method", None)
            if method is None:
                method = image.info.get("disposal", 0)
            disposal.append(int(method or 0))
        width, height = image.size
        loop = int(image.info.get("loop", 0))
    return {
        "frames": frames,
        "size": [width, height],
        "loop": loop,
        "durations_ms": durations,
        "transparency": transparent,
        "disposal": disposal,
    }


def _gradient(height: int, width: int, shift: int) -> np.ndarray:
    yy, xx = np.mgrid[0:height, 0:width]
    red = np.clip(xx * (255.0 / max(width - 1, 1)) + shift, 0, 255)
    green = np.clip(yy * (200.0 / max(height - 1, 1)), 0, 255)
    blue = np.clip(255.0 - red * 0.4, 0, 255)
    return np.stack([red, green, blue], axis=-1).astype(np.uint8)


def _noise(rng: np.random.Generator, height: int, width: int) -> np.ndarray:
    return rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)


def _moving_square(frame: int, height: int, width: int) -> np.ndarray:
    image = np.full((height, width, 3), 30, dtype=np.uint8)
    origin = 8 + frame * 8
    image[16:40, origin : origin + 18] = (220, 40, 40)
    return image


def _degrade(image: np.ndarray) -> np.ndarray:
    import cv2

    height, width = image.shape[:2]
    small = cv2.resize(image, (max(1, width // 4), max(1, height // 4)), interpolation=cv2.INTER_AREA)
    return cv2.resize(small, (width, height), interpolation=cv2.INTER_NEAREST)


def _save_png(path: Path, rgb: np.ndarray) -> None:
    Image.fromarray(np.ascontiguousarray(rgb), mode="RGB").save(path)


def _solid(height: int, width: int, color: tuple[int, int, int]) -> Image.Image:
    array = np.empty((height, width, 3), dtype=np.uint8)
    array[..., 0], array[..., 1], array[..., 2] = color
    return Image.fromarray(array, mode="RGB")


def _rgba_odd(opaque: bool) -> Image.Image:
    array = np.zeros((17, 15, 4), dtype=np.uint8)
    array[..., 0] = 180
    array[..., 3] = 255 if opaque else 0
    array[4:12, 4:10, 3] = 255
    array[4:12, 4:10, 1] = 160
    return Image.fromarray(array, mode="RGBA")
