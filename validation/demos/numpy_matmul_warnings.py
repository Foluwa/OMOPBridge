"""Independent reproduction of the numpy matmul warnings seen in the clinical prediction demo.

No OMOPBridge, R or scikit-learn involved: a plain product of finite random arrays. On
numpy 2.0.2 built against Apple Accelerate (macOS arm64) this raises "divide by zero",
"overflow" and "invalid value encountered in matmul" although every input and result is
finite. Usage: python validation/demos/numpy_matmul_warnings.py"""
import json
import platform
import warnings

import numpy as np

rng = np.random.default_rng(0)
a, b = rng.random((2000, 5)), rng.random(5)
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    result = a @ b
blas = np.__config__.CONFIG["Build Dependencies"].get("blas", {})
print(json.dumps({"numpy": np.__version__, "blas": blas.get("name"), "platform": platform.platform(terse=True),
                  "machine": platform.machine(), "inputs_finite": bool(np.isfinite(a).all() and np.isfinite(b).all()),
                  "result_finite": bool(np.isfinite(result).all()),
                  "warnings": sorted({str(w.message) for w in caught})}, indent=1))
