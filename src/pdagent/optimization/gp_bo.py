"""Pure-Python Sequential Gaussian Process Bayesian Optimization (zero GPU/C deps).

Uses an isotropic RBF kernel, Cholesky factorization with adaptive jitter,
and Expected Improvement (EI) acquisition over a [0, 1]^d SearchSpace.
Designed for low-budget (5-50 trial) sequential ORFS runs on 2-core Codespaces.
"""

from __future__ import annotations

import math
import random
from typing import Sequence

_INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)
_SQRT_2 = math.sqrt(2.0)


def _norm_pdf(z: float) -> float:
    return _INV_SQRT_2PI * math.exp(-0.5 * z * z)


def _norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / _SQRT_2))


def _rbf_kernel(x1: Sequence[float], x2: Sequence[float], lengthscale: float, signal_var: float) -> float:
    sq_dist = sum((a - b) * (a - b) for a, b in zip(x1, x2))
    return signal_var * math.exp(-0.5 * sq_dist / (lengthscale * lengthscale))


def _cholesky(mat: list[list[float]]) -> list[list[float]]:
    """Lower-triangular Cholesky decomposition L such that L @ L^T = mat."""
    n = len(mat)
    L = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            s = sum(L[i][k] * L[j][k] for k in range(j))
            if i == j:
                diag = mat[i][i] - s
                if diag <= 0.0:
                    raise ValueError("Matrix is not positive definite")
                L[i][j] = math.sqrt(diag)
            else:
                L[i][j] = (mat[i][j] - s) / L[j][j]
    return L


def _solve_lower(L: list[list[float]], b: Sequence[float]) -> list[float]:
    n = len(L)
    x = [0.0] * n
    for i in range(n):
        s = sum(L[i][j] * x[j] for j in range(i))
        x[i] = (b[i] - s) / L[i][i]
    return x


def _solve_upper_from_lower(L: list[list[float]], b: Sequence[float]) -> list[float]:
    n = len(L)
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        s = sum(L[j][i] * x[j] for j in range(i + 1, n))
        x[i] = (b[i] - s) / L[i][i]
    return x


class GaussianProcessRegressor:
    """Minimal exact GP with RBF kernel for sequential BO over [0, 1]^d."""

    def __init__(
        self,
        *,
        lengthscale: float = 0.35,
        signal_var: float = 1.0,
        noise_var: float = 1e-4,
    ) -> None:
        self.lengthscale = float(lengthscale)
        self.signal_var = float(signal_var)
        self.noise_var = float(noise_var)
        self._X: list[list[float]] = []
        self._y_mean: float = 0.0
        self._y_std: float = 1.0
        self._L: list[list[float]] = []
        self._alpha: list[float] = []

    def fit(self, X: Sequence[Sequence[float]], y: Sequence[float]) -> None:
        n = len(X)
        if n == 0 or n != len(y):
            raise ValueError("X and y must be non-empty and have equal length")
        self._X = [list(row) for row in X]
        self._y_mean = sum(y) / n
        var = sum((v - self._y_mean) ** 2 for v in y) / max(n, 1)
        self._y_std = math.sqrt(var) if var > 1e-12 else 1.0
        y_norm = [(v - self._y_mean) / self._y_std for v in y]

        K = [
            [
                _rbf_kernel(self._X[i], self._X[j], self.lengthscale, self.signal_var)
                for j in range(n)
            ]
            for i in range(n)
        ]

        # Adaptive jitter guarantees positive definiteness even for duplicate points.
        jitter = self.noise_var
        L: list[list[float]] | None = None
        for _ in range(8):
            K_jit = [
                [K[i][j] + (jitter if i == j else 0.0) for j in range(n)]
                for i in range(n)
            ]
            try:
                L = _cholesky(K_jit)
                break
            except ValueError:
                jitter *= 10.0
        if L is None:
            raise RuntimeError("Cholesky decomposition failed even with adaptive jitter")

        self._L = L
        z = _solve_lower(L, y_norm)
        self._alpha = _solve_upper_from_lower(L, z)

    def predict(self, x: Sequence[float]) -> tuple[float, float]:
        """Return (mean, std) in original y scale."""
        if not self._X:
            return 0.0, math.sqrt(self.signal_var)
        k_star = [_rbf_kernel(x, xi, self.lengthscale, self.signal_var) for xi in self._X]
        mu_norm = sum(k * a for k, a in zip(k_star, self._alpha))
        v = _solve_lower(self._L, k_star)
        var_norm = max(1e-12, self.signal_var - sum(vi * vi for vi in v))
        mean = self._y_mean + mu_norm * self._y_std
        std = math.sqrt(var_norm) * self._y_std
        return mean, std


def expected_improvement(mean: float, std: float, best_y: float, xi: float = 0.01) -> float:
    """Expected Improvement acquisition for maximization."""
    if std <= 1e-12:
        return 0.0
    imp = mean - best_y - xi
    z = imp / std
    return max(0.0, imp * _norm_cdf(z) + std * _norm_pdf(z))


def maximize_ei(
    gp: GaussianProcessRegressor,
    *,
    ndim: int,
    best_y: float,
    rng: random.Random,
    n_candidates: int = 256,
    anchor_vectors: Sequence[Sequence[float]] = (),
    xi: float = 0.01,
) -> tuple[list[float], float]:
    """Search [0, 1]^d via global random pool + local perturbations around best points."""
    candidates: list[list[float]] = []
    for _ in range(n_candidates):
        candidates.append([rng.random() for _ in range(ndim)])

    # Local Gaussian perturbations around top observed points sharpen convergence.
    for anchor in anchor_vectors:
        for scale in (0.04, 0.10):
            for _ in range(12):
                cand = [min(max(a + rng.gauss(0.0, scale), 0.0), 1.0) for a in anchor]
                candidates.append(cand)

    best_vec = candidates[0]
    best_ei = -1.0
    for vec in candidates:
        mu, sigma = gp.predict(vec)
        ei = expected_improvement(mu, sigma, best_y, xi=xi)
        if ei > best_ei:
            best_ei = ei
            best_vec = vec
    return best_vec, round(best_ei, 6)
