"""Sparse matrix exchange between R (Matrix dgCMatrix) and Python (SciPy CSC) with existing
OMOPBridge functionality; no dedicated conversion layer.

A dgCMatrix *is* compressed sparse column storage: slots i (0-based row indices), p (column
pointers), x (values) and Dim. Reading the slots with methods::slot gives NumPy-convertible
vectors, from which scipy.sparse.csc_matrix is built directly; sparseMatrix(i, p, x, dims)
builds the R object back. Neither direction materialises a dense matrix.

Checks: exact triplets (row, column, value) and dimensions, and R's identical() on the
round-tripped object. Validated scope: numeric (double) dgCMatrix. Other classes (dgTMatrix,
dgRMatrix, logical or pattern matrices, dimnames) need their own slots or a coercion in R
first (e.g. as(m, "CsparseMatrix")). SciPy is a demonstration dependency only.

Usage: python validation/demos/sparse_roundtrip.py [rows cols density]
"""
import json
import resource
import sys

import numpy as np


def run(rows=100_000, cols=2_000, density=0.0005):
    import scipy.sparse as sp
    from omopbridge import import_package, r
    Matrix, methods, base = (import_package(n) for n in ("Matrix", "methods", "base"))
    m = r.eval(f"set.seed(1); Matrix::rsparsematrix({rows}L, {cols}L, density = {density}, repr = 'C')",
               convert="preserve")
    # R -> Python: the CSC slots, as NumPy arrays
    i, p, x = (np.asarray(methods.slot(m, s)) for s in ("i", "p", "x"))
    dim = tuple(int(d) for d in methods.slot(m, "Dim"))
    csc = sp.csc_matrix((x, i, p), shape=dim)
    # exactness: every (row, column, value) triplet, in the same order
    t = r.eval("function(m) { t <- Matrix::summary(m); t[order(t$j, t$i), ] }")(m).to_pandas()
    coo = csc.tocoo()
    order = np.lexsort((coo.row, coo.col))
    exact = (np.array_equal(t["i"].to_numpy() - 1, coo.row[order]) and
             np.array_equal(t["j"].to_numpy() - 1, coo.col[order]) and
             np.array_equal(t["x"].to_numpy(), coo.data[order]))
    # Python -> R: rebuild from the CSC arrays (sparseMatrix takes 1-based i with p)
    back = Matrix.sparseMatrix(i=r.vector((csc.indices + 1).tolist(), "integer"),
                               p=r.vector(csc.indptr.tolist(), "integer"),
                               x=r.vector(csc.data.tolist(), "double"),
                               dims=r.vector(list(csc.shape), "integer"))
    return {"dim": list(dim), "nnz": int(csc.nnz), "r_nnz": int(Matrix.nnzero(m)),
            "triplets_exact": bool(exact), "round_trip_identical_in_R": bool(base.identical(back, m)),
            "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024) / 2**20),
            "dense_would_need_mb": round(dim[0] * dim[1] * 8 / 2**20)}


if __name__ == "__main__":
    args = [float(a) for a in sys.argv[1:]]
    print(json.dumps(run(*(int(args[0]), int(args[1]), args[2]) if args else ()), indent=1))
