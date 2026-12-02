"""Parallel GIF decode must match the sequential decoder frame for frame."""

from __future__ import annotations

import hashlib
import multiprocessing
import os
import struct
import time

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale.io import iter_gif_frames
from middleware.src.services.media.gif_upscale.parallel_decode import (
    _proven_equivalent,
    iter_gif_frames_parallel,
    scan_gif,
)
from PIL import Image


def _palette(seed: int = 7) -> bytes:
    rng = np.random.default_rng(seed)
    return rng.integers(0, 256, 768, dtype=np.uint8).tobytes()


def _payload(tmp_path, index: np.ndarray, palette: bytes, *, interlace: bool = False) -> bytes:
    """Pillow's LZW image data for an index array, reusing the block scanner."""
    image = Image.fromarray(index, "P")
    image.putpalette(palette)
    path = tmp_path / "one.gif"
    image.save(path, format="GIF", optimize=False, interlace=interlace)
    _info, records = scan_gif(str(path))
    # Pillow silently drops interlace below 16 px; a test that asked for it must get it.
    assert bool(records[0].flags & 0x40) == interlace
    return path.read_bytes()[records[0].start : records[0].end]


def _assemble(tmp_path, width, height, frames, palette, loop=0) -> str:
    """frames: (left, top, index_array, disposal, transparent_index_or_None, delay_cs[, options]).

    ``options`` may set ``interlace`` (descriptor bit 0x40) and ``lct`` (768 bytes, bit 0x80).
    ``palette=None`` writes no global colour table.
    """
    screen = bytes([0xF7, 0, 0]) + palette if palette is not None else bytes([0x70, 0, 0])
    out = bytearray(b"GIF89a" + struct.pack("<HH", width, height) + screen)
    out += b"\x21\xff\x0bNETSCAPE2.0\x03\x01" + struct.pack("<H", loop) + b"\x00"
    for left, top, index, disposal, transparent, delay, *rest in frames:
        options = rest[0] if rest else {}
        interlace = bool(options.get("interlace"))
        lct = options.get("lct")
        packed = (disposal << 2) | (1 if transparent is not None else 0)
        out += b"\x21\xf9\x04" + bytes([packed]) + struct.pack("<H", delay) + bytes([transparent or 0, 0])
        h, w = index.shape
        flags = (0x40 if interlace else 0) | (0x87 if lct else 0)
        out += b"\x2c" + struct.pack("<HHHH", left, top, w, h) + bytes([flags]) + (lct or b"")
        out += _payload(tmp_path, index, lct or palette, interlace=interlace)
    out += b"\x3b"
    path = tmp_path / "built.gif"
    path.write_bytes(bytes(out))
    return str(path)


def _same(path: str, workers: int = 2) -> int:
    expected = list(iter_gif_frames(path))
    got = list(iter_gif_frames_parallel(path, workers))
    assert len(got) == len(expected)
    for i, ((a, da, la), (b, db, lb)) in enumerate(zip(expected, got, strict=True)):
        assert np.array_equal(a, b), f"frame {i} differs"
        assert (da, la) == (db, lb), f"frame {i} duration/loop differs"
    return len(got)


@pytest.mark.parametrize("disposal", [0, 1, 2, 3])
def test_pillow_made_gif_matches(tmp_path, disposal):
    base = Image.new("RGB", (40, 24), (10, 200, 30))
    frames = []
    for step in range(6):
        frame = base.copy()
        frame.paste((255 - step * 30, step * 40, 90), (step * 4, 2, step * 4 + 10, 14))
        frames.append(frame)
    path = tmp_path / "p.gif"
    frames[0].save(
        path,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=[30, 40, 50, 60, 70, 80],
        loop=3,
        disposal=disposal,
    )
    assert _same(str(path)) == 6


def test_partial_transparent_frames_with_variable_delays(tmp_path):
    rng = np.random.default_rng(1)
    pal = _palette()
    full = rng.integers(1, 200, (30, 50), dtype=np.uint8)
    patch = rng.integers(1, 200, (8, 12), dtype=np.uint8)
    holes = rng.integers(0, 3, (10, 14), dtype=np.uint8)  # index 0 is transparent
    frames = [
        (0, 0, full, 1, 0, 4),
        (5, 6, patch, 1, 0, 9),
        (20, 10, holes, 1, 0, 2),
        (0, 0, np.zeros((30, 50), np.uint8), 1, 0, 7),  # fully transparent frame keeps the canvas
    ]
    path = _assemble(tmp_path, 50, 30, frames, pal, loop=3)
    assert _same(path) == 4
    info, records = scan_gif(path)
    assert info.loop == 3 and [r.delay_cs for r in records] == [4, 9, 2, 7]


def test_restore_previous_and_clear_to_transparent(tmp_path):
    rng = np.random.default_rng(2)
    pal = _palette()
    base = rng.integers(1, 200, (24, 36), dtype=np.uint8)
    over = rng.integers(1, 200, (10, 10), dtype=np.uint8)
    frames = [
        (0, 0, base, 1, 0, 5),
        (4, 4, over, 3, 0, 5),  # disposal 3: the next frame sees the canvas without this patch
        (20, 8, over, 2, 0, 5),  # disposal 2 with a transparent index clears its rectangle
        (0, 0, np.zeros((24, 36), np.uint8), 1, 0, 5),
    ]
    assert _same(_assemble(tmp_path, 36, 24, frames, pal)) == 4


def test_first_frame_with_transparent_pixels_keeps_their_colour(tmp_path):
    rng = np.random.default_rng(4)
    pal = _palette()
    first = rng.integers(0, 4, (18, 26), dtype=np.uint8)  # many index-0 (transparent) pixels
    later = rng.integers(0, 4, (18, 26), dtype=np.uint8)
    frames = [(0, 0, first, 1, 0, 3), (0, 0, later, 1, 0, 3), (0, 0, first, 2, 0, 3), (0, 0, later, 1, 0, 3)]
    assert _same(_assemble(tmp_path, 26, 18, frames, pal)) == 4


def test_partial_first_frame_uses_the_sequential_decoder(tmp_path):
    rng = np.random.default_rng(5)
    pal = _palette()
    frames = [
        (2, 2, rng.integers(1, 200, (8, 8), dtype=np.uint8), 1, 0, 3),
        (0, 0, rng.integers(1, 200, (16, 16), dtype=np.uint8), 1, 0, 3),
    ]
    path = _assemble(tmp_path, 16, 16, frames, pal)
    info, records = scan_gif(path)
    assert not _proven_equivalent(info, records)
    assert _same(path) == 2


def test_background_disposal_without_transparency_uses_the_sequential_decoder(tmp_path):
    rng = np.random.default_rng(3)
    pal = _palette()
    frames = [
        (0, 0, rng.integers(0, 200, (20, 20), dtype=np.uint8), 2, None, 5),
        (3, 3, rng.integers(0, 200, (6, 6), dtype=np.uint8), 2, None, 5),
        (0, 0, rng.integers(0, 200, (20, 20), dtype=np.uint8), 0, None, 5),
    ]
    path = _assemble(tmp_path, 20, 20, frames, pal)
    info, records = scan_gif(path)
    assert not _proven_equivalent(info, records)
    assert _same(path) == 3


def test_one_worker_never_starts_a_pool(tmp_path, monkeypatch):
    import middleware.src.services.media.gif_upscale.parallel_decode as module

    def boom(*_a, **_k):
        raise AssertionError("pool started")

    monkeypatch.setattr(module, "ProcessPoolExecutor", boom)
    base = Image.new("RGB", (16, 16), (1, 2, 3))
    other = Image.new("RGB", (16, 16), (200, 2, 3))
    path = tmp_path / "w1.gif"
    base.save(path, format="GIF", save_all=True, append_images=[other], duration=20)
    assert _same(str(path), workers=1) == 2


def test_closing_the_generator_stops_the_pool(tmp_path):
    frames = [Image.new("RGB", (32, 32), (i * 5 % 256, 40, 90)) for i in range(40)]
    path = tmp_path / "many.gif"
    frames[0].save(path, format="GIF", save_all=True, append_images=frames[1:], duration=20)
    generator = iter_gif_frames_parallel(str(path), 2)
    next(generator)
    next(generator)
    generator.close()
    assert multiprocessing.active_children() == []


@pytest.mark.parametrize("disposal", [2, 3])
def test_unspecified_disposal_after_restore_matches_pillow(tmp_path, disposal):
    palette = _palette()
    base = np.ones((12, 16), dtype=np.uint8)
    patch = np.full((4, 4), 2, dtype=np.uint8)
    frames = [
        (0, 0, base, 1, 0, 3),
        (2, 2, patch, disposal, 0, 3),
        (8, 2, patch, 0, 0, 3),
        (0, 0, np.zeros_like(base), 1, 0, 3),
    ]
    assert _same(_assemble(tmp_path, 16, 12, frames, palette)) == 4


@pytest.mark.parametrize("first_transparent", [None, 0])
def test_first_restore_previous_with_transparency_falls_back(tmp_path, first_transparent):
    base = np.ones((8, 8), dtype=np.uint8)
    patch = np.full((2, 2), 2, dtype=np.uint8)
    frames = [(0, 0, base, 3, first_transparent, 3), (2, 2, patch, 1, 0, 7)]
    path = _assemble(tmp_path, 8, 8, frames, _palette(), loop=2)
    info, records = scan_gif(path)
    assert not _proven_equivalent(info, records)
    assert _same(path) == 2


def test_opaque_first_frame_then_transparent_background_disposal_falls_back(tmp_path):
    base = np.ones((8, 8), dtype=np.uint8)
    patch = np.full((2, 2), 2, dtype=np.uint8)
    frames = [
        (0, 0, base, 1, None, 3),
        (2, 2, patch, 2, 0, 7),
        (5, 5, patch, 1, 0, 9),
    ]
    path = _assemble(tmp_path, 8, 8, frames, _palette(), loop=2)
    info, records = scan_gif(path)
    assert not _proven_equivalent(info, records)
    assert _same(path) == 3


def _eligible(path: str) -> list:
    """Records of a clip the parallel decoder really takes (not the sequential fallback)."""
    info, records = scan_gif(path)
    assert _proven_equivalent(info, records)
    return records


def test_interlaced_frames_match(tmp_path):
    rng = np.random.default_rng(8)
    pal = _palette()
    interlaced = {"interlace": True}
    frames = [
        (0, 0, rng.integers(1, 200, (30, 40), dtype=np.uint8), 1, 0, 4, interlaced),
        (6, 5, rng.integers(0, 3, (17, 21), dtype=np.uint8), 1, 0, 6, interlaced),  # holes show frame 0
        (2, 3, rng.integers(1, 200, (8, 10), dtype=np.uint8), 3, 0, 5),  # progressive between interlaced
        (20, 10, rng.integers(1, 200, (16, 18), dtype=np.uint8), 2, 0, 7, interlaced),
        (0, 0, rng.integers(0, 3, (30, 40), dtype=np.uint8), 1, 0, 3, interlaced),
    ]
    path = _assemble(tmp_path, 40, 30, frames, pal, loop=4)
    records = _eligible(path)
    assert [bool(r.flags & 0x40) for r in records] == [True, True, False, True, True]
    assert _same(path) == 5


def test_local_colour_tables_mixed_with_the_global_table_match(tmp_path):
    rng = np.random.default_rng(9)
    gct, lct_a, lct_b = _palette(7), _palette(11), _palette(13)
    frames = [
        (0, 0, rng.integers(1, 200, (24, 32), dtype=np.uint8), 1, 0, 4),
        (4, 3, rng.integers(0, 3, (12, 14), dtype=np.uint8), 1, 0, 5, {"lct": lct_a}),
        (10, 6, rng.integers(1, 200, (8, 9), dtype=np.uint8), 3, 0, 6),
        # Disposal 2 fills with the local table's transparent colour at alpha 0, not the global one.
        (14, 4, rng.integers(1, 200, (16, 16), dtype=np.uint8), 2, 5, 7, {"lct": lct_b, "interlace": True}),
        (0, 0, rng.integers(0, 3, (24, 32), dtype=np.uint8), 1, 0, 8),
        (2, 2, rng.integers(1, 200, (6, 6), dtype=np.uint8), 1, None, 9, {"lct": lct_a}),
    ]
    path = _assemble(tmp_path, 32, 24, frames, gct, loop=1)
    records = _eligible(path)
    assert [len(r.lct) for r in records] == [0, 768, 0, 768, 0, 768]
    assert _same(path) == 6


def test_every_frame_local_without_a_global_table_matches(tmp_path):
    rng = np.random.default_rng(10)
    frames = [
        (0, 0, rng.integers(1, 200, (20, 24), dtype=np.uint8), 1, 0, 4, {"lct": _palette(21)}),
        (3, 2, rng.integers(0, 3, (10, 12), dtype=np.uint8), 2, 0, 5, {"lct": _palette(22)}),
        (8, 6, rng.integers(0, 3, (12, 16), dtype=np.uint8), 1, 0, 6, {"lct": _palette(23)}),
    ]
    path = _assemble(tmp_path, 24, 20, frames, None)
    info, _records = scan_gif(path)
    assert info.gct == b""
    _eligible(path)
    assert _same(path) == 3


@pytest.mark.perf
def test_speed_check_on_a_few_hundred_frames(tmp_path):
    """#1169 speed check on a synthetic clip. Run with ``-m perf -s`` and post the printed lines."""
    rng = np.random.default_rng(12)
    # Frame size and about the 146 KB/frame of the 2232-frame test clip, so LZW work is comparable.
    count, width, height = 300, 720, 400
    palette = _palette()
    yy, xx = np.mgrid[:height, :width]
    frames = []
    for step in range(count):
        index = ((xx // 6 + yy // 6 + step) % 200 + rng.integers(0, 2, (height, width))).astype(np.uint8)
        image = Image.fromarray(index, "P")
        image.putpalette(palette)
        frames.append(image)
    path = tmp_path / "speed.gif"
    frames[0].save(path, format="GIF", save_all=True, append_images=frames[1:], duration=40, optimize=False)
    _eligible(str(path))

    def run(source) -> tuple[float, list[str]]:
        started = time.perf_counter()
        digests = [hashlib.blake2b(frame.tobytes(), digest_size=8).hexdigest() for frame, _d, _l in source]
        return time.perf_counter() - started, digests

    baseline, expected = run(iter_gif_frames(str(path)))
    print(f"\n{count} frames {width}x{height}, cpu_count={os.cpu_count()}, loadavg={os.getloadavg()}")
    print(f"sequential  {baseline:.3f}s  {baseline / count * 1000:.2f} ms/frame")
    for workers in (1, 4, 8):
        elapsed, digests = run(iter_gif_frames_parallel(str(path), workers))
        assert digests == expected, f"workers={workers} output differs"
        print(f"workers={workers}   {elapsed:.3f}s  {elapsed / count * 1000:.2f} ms/frame  x{baseline / elapsed:.2f}")
