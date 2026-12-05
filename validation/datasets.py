"""Benchmark dataset cache and integrity verification.

Policy:
* Datasets are never downloaded or replaced implicitly. A missing file raises
  :class:`DatasetMissingError`; downloading is an explicit step (e.g. ``omock::
  downloadMockDataset`` in a test that is allowed to use the network).
* Every use verifies the file against its pinned sha256 (``KNOWN``). A mismatch raises
  :class:`DatasetIntegrityError` and nothing is replaced.
* Hashing a large dataset on every run is expensive (GiBleed: 6.75 MB, ~0.02 s; the
  10k–200k omock datasets: 0.8–1.4 GB, seconds each). By default (``cached``) a full
  hash is stored next to the cache, keyed by size and modification time, and redone
  whenever either changes. ``OMOPBRIDGE_DATASET_VERIFY=always`` re-hashes every time;
  formal validation runs should use it.
* Cache location: ``$OMOPBRIDGE_OMOP_DATA``, else ``~/.omopbridge/data`` (used as
  omock's ``OMOP_DATA_FOLDER``).
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

KNOWN: Dict[str, Dict[str, Any]] = {
    "GiBleed": {
        "file": "mockDatasets/GiBleed.zip", "size": 6754786, "provider": "omock",
        "cdm_version": "5.3", "persons": 2694,
        "sha256": "ab5cf8a9b2981490d8ea922fea0092bb5a87ed8318081d560021467cc28ee6fe",
    },
}
_STATE = ".omopbridge-verified.json"


class DatasetMissingError(FileNotFoundError):
    """The dataset is not in the cache; download it explicitly."""


class DatasetIntegrityError(RuntimeError):
    """The cached dataset does not match its pinned checksum."""


def data_dir() -> Path:
    return Path(os.environ.get("OMOPBRIDGE_OMOP_DATA") or "~/.omopbridge/data").expanduser()


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(name: str, folder: Optional[Path] = None, *, policy: Optional[str] = None) -> Dict[str, Any]:
    """Verify a cached dataset; return its identity record (for validation reports)."""
    if name not in KNOWN:
        raise KeyError(f"unknown dataset {name!r}; pin it in validation.datasets.KNOWN first")
    spec = KNOWN[name]
    folder = Path(folder) if folder else data_dir()
    path = folder / spec["file"]
    policy = policy or os.environ.get("OMOPBRIDGE_DATASET_VERIFY", "cached")
    if policy not in ("cached", "always"):
        raise ValueError("OMOPBRIDGE_DATASET_VERIFY must be 'cached' or 'always'")
    if not path.is_file():
        raise DatasetMissingError(f"{name} is not cached at {path}; download it explicitly "
                                  f"(omock::downloadMockDataset({name!r})) with OMOP_DATA_FOLDER={folder}")
    st = path.stat()
    state_file = folder / _STATE
    try:
        state = json.loads(state_file.read_text()) if state_file.is_file() else {}
    except ValueError:
        state = {}
    entry = state.get(spec["file"], {})
    fresh = entry.get("size") == st.st_size and entry.get("mtime_ns") == st.st_mtime_ns
    if policy == "always" or not fresh or entry.get("sha256") != spec["sha256"]:
        digest = sha256(path)
        method = "full hash"
        if digest != spec["sha256"] or st.st_size != spec["size"]:
            raise DatasetIntegrityError(
                f"{path} does not match the pinned {name} dataset (sha256 {digest}, size "
                f"{st.st_size}; expected {spec['sha256']}, {spec['size']}). It was modified "
                "or corrupted; it is not replaced automatically. Delete it and download again "
                "explicitly if that is intended.")
        state[spec["file"]] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": digest,
                               "verified_at": datetime.datetime.now(
                                   datetime.timezone.utc).isoformat(timespec="seconds")}
        try:
            state_file.write_text(json.dumps(state, indent=2))
        except OSError:
            pass
    else:
        method = "cached hash (size and mtime unchanged)"
    return {"name": name, "path": str(path), "sha256": spec["sha256"], "size": st.st_size,
            "provider": spec["provider"], "cdm_version": spec["cdm_version"],
            "verification": method, "policy": policy}
