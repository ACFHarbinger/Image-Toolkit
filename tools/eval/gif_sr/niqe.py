"""NIQE no-reference score with a harness-owned pristine model.

Mittal, Soundararajan, and Bovik: MSCN coefficients, AGGD pairwise products,
then Mahalanobis distance to a pristine multivariate Gaussian. The pristine
Gaussian is fit on a fixed synthetic low-frequency set
(``harness-synthetic-v1``). It is not the LIVE laboratory file, so scores are
comparable inside this harness and are not MATLAB NIQE numbers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

_GAMMA = np.linspace(0.2, 10.0, 400)
_R_GAMMA = (np.vectorize(math.gamma)(2.0 / _GAMMA) ** 2) / (
    np.vectorize(math.gamma)(1.0 / _GAMMA) * np.vectorize(math.gamma)(3.0 / _GAMMA)
)
_PATCH = 48
_STRIDE = 24
_FEATURE_COUNT = 18


@dataclass(frozen=True)
class NiqeModel:
    model_id: str
    mean: np.ndarray
    covariance: np.ndarray


def niqe(image: np.ndarray, model: NiqeModel | None = None) -> float:
    """Distance of ``image`` from the pristine model. Higher is worse."""
    pristine = harness_pristine_model() if model is None else model
    features = _image_features(image)
    mean = features.mean(axis=0)
    if features.shape[0] >= 2:
        covariance = np.cov(features, rowvar=False) + np.eye(_FEATURE_COUNT) * 1e-4
    else:
        covariance = np.eye(_FEATURE_COUNT) * 1e-4
    delta = mean - pristine.mean
    middle = (covariance + pristine.covariance) / 2.0
    solved = np.linalg.solve(middle, delta)
    value = float(np.sqrt(max(0.0, np.dot(delta, solved))))
    if not math.isfinite(value):
        raise ValueError("NIQE score was not finite")
    return value


def fit_niqe_model(images: list[np.ndarray], model_id: str) -> NiqeModel:
    rows = [_image_features(image) for image in images]
    matrix = np.concatenate(rows, axis=0)
    if matrix.shape[0] < 2:
        raise ValueError("NIQE fit needs at least two patches")
    covariance = np.cov(matrix, rowvar=False) + np.eye(_FEATURE_COUNT) * 1e-4
    return NiqeModel(model_id, matrix.mean(axis=0), covariance)


@lru_cache(maxsize=1)
def harness_pristine_model() -> NiqeModel:
    rng = np.random.default_rng(0)
    images = [_synthetic_pristine(rng) for _ in range(6)]
    return fit_niqe_model(images, "harness-synthetic-v1")


def _synthetic_pristine(rng: np.random.Generator, size: int = 128) -> np.ndarray:
    yy, xx = np.mgrid[0:size, 0:size]
    kind = int(rng.integers(0, 4))
    if kind == 0:
        image = 40.0 + 180.0 * (xx / size)
    elif kind == 1:
        image = 30.0 + 160.0 * (yy / size) + 20.0 * np.sin(2.0 * np.pi * xx / size)
    elif kind == 2:
        image = 128.0 + 40.0 * np.sin(2.0 * np.pi * xx / 48.0) * np.cos(2.0 * np.pi * yy / 64.0)
    else:
        image = 20.0 + 200.0 * np.exp(-((xx - size / 2.0) ** 2 + (yy - size / 2.0) ** 2) / (2.0 * 30.0**2))
    return np.clip(image, 0, 255).astype(np.float64)


def _image_features(image: np.ndarray) -> np.ndarray:
    gray = _gray(image)
    patches = _patches(gray)
    rows = [_patch_features(patch) for patch in patches]
    matrix = np.stack(rows)
    if not np.isfinite(matrix).all():
        raise ValueError("NIQE features were not finite")
    return matrix


def _gray(image: np.ndarray) -> np.ndarray:
    from tools.eval.gif_sr.metrics import as_rgb_uint8

    rgb = as_rgb_uint8(image).astype(np.float64)
    return 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]


def _patches(gray: np.ndarray) -> list[np.ndarray]:
    import cv2

    height, width = gray.shape
    if height < _PATCH or width < _PATCH:
        resized = cv2.resize(gray.astype(np.float32), (_PATCH, _PATCH), interpolation=cv2.INTER_AREA)
        return [resized.astype(np.float64)]
    rows: list[np.ndarray] = []
    for y in range(0, height - _PATCH + 1, _STRIDE):
        for x in range(0, width - _PATCH + 1, _STRIDE):
            rows.append(gray[y : y + _PATCH, x : x + _PATCH])
    return rows


def _patch_features(patch: np.ndarray) -> np.ndarray:
    import cv2

    image = patch.astype(np.float64)
    mu = cv2.GaussianBlur(image, (7, 7), 7.0 / 6.0)
    sigma = np.sqrt(np.abs(cv2.GaussianBlur(image * image, (7, 7), 7.0 / 6.0) - mu * mu))
    struct = (image - mu) / (sigma + 1.0)
    alpha, beta_l, beta_r = _aggd(struct)
    features = [alpha, (beta_l + beta_r) / 2.0]
    pairs = (
        (struct[:, :-1], struct[:, 1:]),
        (struct[:-1, :], struct[1:, :]),
        (struct[:-1, :-1], struct[1:, 1:]),
        (struct[1:, :-1], struct[:-1, 1:]),
    )
    for left, right in pairs:
        product = (left * right).ravel()
        shape, left_std, right_std = _aggd(product)
        mean = (right_std - left_std) * (math.gamma(2.0 / shape) / math.gamma(1.0 / shape))
        features.extend([shape, mean, left_std, right_std])
    vector = np.asarray(features, dtype=np.float64)
    if vector.shape != (_FEATURE_COUNT,):
        raise ValueError(f"NIQE feature length {vector.shape[0]}, expected {_FEATURE_COUNT}")
    return vector


def _aggd(values: np.ndarray) -> tuple[float, float, float]:
    flat = np.asarray(values, dtype=np.float64).ravel()
    left = flat[flat < 0]
    right = flat[flat >= 0]
    left_sigma = float(np.sqrt(np.mean(left**2))) if left.size else 1e-8
    right_sigma = float(np.sqrt(np.mean(right**2))) if right.size else 1e-8
    gamma_hat = left_sigma / right_sigma
    r_hat = (float(np.mean(np.abs(flat))) ** 2) / (float(np.mean(flat**2)) + 1e-12)
    r_norm = (r_hat * (gamma_hat**3 + 1.0) * (gamma_hat + 1.0)) / ((gamma_hat**2 + 1.0) ** 2)
    index = int(np.argmin((_R_GAMMA - r_norm) ** 2))
    alpha = float(_GAMMA[index])
    scale = math.sqrt(math.gamma(1.0 / alpha) / math.gamma(3.0 / alpha))
    return alpha, left_sigma * scale, right_sigma * scale
