"""QQmusic-Smart-Sorter: Safe, AI-assisted & rule-based playlist sorter for QQ Music."""

from __future__ import annotations

import os

# Cap BLAS/OpenMP thread pools to 1 before NumPy loads: matrices here are small (N <= 500)
# so multi-threaded OpenBLAS pools waste hundreds of MiB of PrivateBytes with zero speedup.
for _blas_env in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
):
    os.environ.setdefault(_blas_env, "1")

__version__ = "0.2.0"

__all__ = ["__version__"]
