"""OutputDirectory: explicit output directories for files written by R functions.

Generic over output types (ggplot2 PNG/SVG/PDF, htmlwidgets with asset folders, gt HTML),
path safety (traversal, absolute names, symlinks), pre-existing files (never claimed, never
overwritten implicitly), and manifests without absolute paths."""
import json
import os
from pathlib import Path

import pytest

from omopbridge import OutputDirectory


def test_directory_preparation_is_explicit(tmp_path):
    with pytest.raises(FileNotFoundError, match="create=True"):
        OutputDirectory(tmp_path / "missing")
    out = OutputDirectory(tmp_path / "new" / "figures", create=True)
    assert (tmp_path / "new" / "figures").is_dir() and out.manifest()["files"] == []


def test_paths_cannot_escape_or_follow_symlinks(tmp_path):
    out = OutputDirectory(tmp_path / "out", create=True)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    os.symlink(outside, tmp_path / "out" / "link")
    for bad in ("../x.png", "/etc/x.png", "a/../../x.png", "link/x.png", ""):
        with pytest.raises(ValueError):
            out.path(bad)
    os.symlink(tmp_path / "victim.txt", tmp_path / "out" / "file_link")
    with pytest.raises(ValueError, match="symlink"):
        out.path("file_link", overwrite=True)
    assert out.path("plots/a.png").endswith(os.path.join("out", "plots", "a.png"))
    assert out.manifest()["skipped_symlinks"] == ["file_link", "link"]
    with pytest.raises(NotADirectoryError):
        OutputDirectory(tmp_path / "out" / "link")


def test_existing_files_are_never_claimed_or_overwritten_implicitly(tmp_path):
    root = tmp_path / "out"
    root.mkdir()
    (root / "old.csv").write_text("a,b\n1,2\n")
    (root / "kept.txt").write_text("unrelated")
    out = OutputDirectory(root)
    with pytest.raises(FileExistsError, match="overwrite=True"):
        out.path("old.csv")
    Path(out.path("old.csv", overwrite=True)).write_text("a,b\n3,4\n")
    Path(out.path("new.csv")).write_text("x\n1\n")
    files = {f["path"]: f for f in out.manifest()["files"]}
    assert set(files) == {"old.csv", "new.csv"}                       # kept.txt is not claimed
    assert files["old.csv"]["status"] == "modified" and files["new.csv"]["status"] == "new"
    assert files["new.csv"]["kind"] == "csv"
    assert (root / "kept.txt").read_text() == "unrelated"
    assert {f["path"] for f in out.manifest(include_existing=True)["files"]} == {"old.csv", "new.csv", "kept.txt"}


def test_r_outputs_are_listed_with_types_sizes_and_widget_assets(tmp_path):
    from conftest import require_r_packages
    require_r_packages('ggplot2', 'svglite', 'htmlwidgets', 'plotly')
    from omopbridge import import_package, r
    ggplot2, htmlwidgets, plotly, datasets, base = (import_package(p) for p in
                                                    ("ggplot2", "htmlwidgets", "plotly", "datasets", "base"))
    out = OutputDirectory(tmp_path / "results" / "figures", create=True)
    plot = base["+"](ggplot2.ggplot(datasets.dataset("mtcars"), ggplot2.aes(x=r.expr("wt"), y=r.expr("mpg"))),
                     ggplot2.geom_point())
    for ext in ("png", "svg", "pdf"):
        ggplot2.ggsave(filename=out.path(f"mtcars.{ext}"), plot=plot, width=4, height=3, dpi=72)
    htmlwidgets.saveWidget(plotly.ggplotly(plot), file=out.path("interactive/mtcars.html"),
                           selfcontained=False, libdir="lib")
    m = out.manifest()
    files = {f["path"]: f for f in m["files"]}
    assert {files[f"mtcars.{e}"]["kind"] for e in ("png", "svg", "pdf")} == {"png", "svg", "pdf"}
    html = files["interactive/mtcars.html"]
    assert html["kind"] == "html" and html["assets"]
    assert all(a.startswith("interactive/lib/") and a in files for a in html["assets"])
    assert any(a.endswith("htmlwidgets.js") for a in html["assets"])
    assert all(f["bytes"] > 0 and len(f["sha256"]) == 64 for f in m["files"])
    text = json.dumps(m)
    assert m["root"] == "figures" and str(tmp_path) not in text and "/Users/" not in text


# --- change detection (F1): content, not only size and modification time ------------------------
def _status(out, **kw):
    return {f["path"]: f["status"] for f in out.manifest(**kw)["files"]}


def test_manifest_change_detection_is_deterministic(tmp_path):
    import os
    from omopbridge import OutputDirectory
    root = tmp_path / "out"
    root.mkdir()
    for name in ("same.txt", "rewritten.txt", "replaced.txt", "deleted.txt"):
        (root / name).write_text("aaaa", encoding="utf-8")
    stamp = os.stat(root / "rewritten.txt")
    out = OutputDirectory(root)

    # Same size, and the modification time put back exactly: only the content differs.
    (root / "rewritten.txt").write_text("bbbb", encoding="utf-8")
    os.utime(root / "rewritten.txt", ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    # Replaced by a new file (new inode) with the same size and time.
    (root / "replaced.txt").unlink()
    (root / "replaced.txt").write_text("cccc", encoding="utf-8")
    os.utime(root / "replaced.txt", ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    (root / "deleted.txt").unlink()
    (root / "new.txt").write_text("dddd", encoding="utf-8")

    assert _status(out) == {"rewritten.txt": "modified", "replaced.txt": "modified", "new.txt": "new"}
    every = _status(out, include_existing=True)
    assert every["same.txt"] == "unchanged" and "deleted.txt" not in every
    # Rewriting identical bytes with a new time is reported as before (the time changed).
    (root / "same.txt").write_text("aaaa", encoding="utf-8")
    os.utime(root / "same.txt", ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 10**9))
    assert _status(out)["same.txt"] == "modified"
    # The reported hash is the hash of the current content.
    import hashlib
    sha = {f["path"]: f["sha256"] for f in out.manifest()["files"]}
    assert sha["rewritten.txt"] == hashlib.sha256(b"bbbb").hexdigest()
