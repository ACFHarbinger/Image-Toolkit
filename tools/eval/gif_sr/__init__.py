"""GIF super-resolution evaluation harness (#1126).

Builds a synthetic corpus, scores restore pairs, and writes an HTML contact
sheet. Full corpus runs stay with Codex; this package is the scorer.
"""

from tools.eval.gif_sr.corpus import build_synthetic_corpus
from tools.eval.gif_sr.metrics import psnr, ssim, temporal_warping_error
from tools.eval.gif_sr.niqe import niqe
from tools.eval.gif_sr.score import score_corpus

__all__ = [
    "build_synthetic_corpus",
    "niqe",
    "psnr",
    "score_corpus",
    "ssim",
    "temporal_warping_error",
]
