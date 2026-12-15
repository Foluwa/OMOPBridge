"""Generated files in an explicitly designated output directory.

R packages write their own files (``ggsave``, ``saveWidget``, ``gtsave``, Quarto, ...);
OMOPBridge does not render anything itself. ``OutputDirectory`` only

- prepares the directory, when asked to (``create=True``);
- hands out paths inside it that cannot escape it (no ``..``, no absolute paths, no symlinked
  components) and, unless ``overwrite=True``, refuses names that already exist;
- lists what was generated: files that are new or changed since the directory was opened,
  with relative paths, types (from content, not extensions), sizes and SHA-256, plus the
  local assets each HTML file refers to (htmlwidget ``*_files``/``lib`` folders).

It never deletes, moves or overwrites anything, never follows symlinks, and never reports
absolute paths: a manifest names files relative to the directory.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

PathLike = Union[str, "os.PathLike[str]"]

_MAGIC = ((b"\x89PNG\r\n\x1a\n", "png", "image/png"), (b"%PDF", "pdf", "application/pdf"),
          (b"\xff\xd8\xff", "jpeg", "image/jpeg"), (b"GIF8", "gif", "image/gif"),
          (b"{\\rtf", "rtf", "application/rtf"), (b"PK\x03\x04", "zip", "application/zip"))
_OFFICE = {".docx": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
           ".pptx": ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
           ".xlsx": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
_TEXT = {".css": ("css", "text/css"), ".js": ("javascript", "text/javascript"), ".json": ("json", "application/json"),
         ".csv": ("csv", "text/csv"), ".md": ("markdown", "text/markdown"), ".txt": ("text", "text/plain"),
         ".map": ("json", "application/json"), ".qmd": ("quarto", "text/markdown"), ".rmd": ("rmarkdown", "text/markdown")}
_REF = re.compile(rb"""(?:src|href)\s*=\s*["']([^"'#?]+)""", re.IGNORECASE)


def _kind(path: Path, head: bytes) -> Tuple[str, str]:
    """Type from content first; the extension only refines a recognised container or text."""
    for magic, kind, media in _MAGIC:
        if head.startswith(magic):
            if kind == "zip" and path.suffix.lower() in _OFFICE:
                return _OFFICE[path.suffix.lower()]
            return kind, media
    low = head[:1024].lstrip().lower()
    if low.startswith(b"<svg") or (low.startswith(b"<?xml") and b"<svg" in low):
        return "svg", "image/svg+xml"
    if low.startswith(b"<!doctype html") or low.startswith(b"<html") or b"<html" in low[:300]:
        return "html", "text/html"
    try:
        head.decode("utf-8")
    except UnicodeDecodeError:
        return "binary", "application/octet-stream"
    return _TEXT.get(path.suffix.lower(), ("text", "text/plain"))


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class OutputDirectory:
    """An explicitly designated directory for generated files.

    R packages write their own files. This hands out paths that stay inside one folder, and lists
    what was produced. It never deletes, moves or overwrites anything itself. Use ``path`` for every
    output so names stay inside it.

    Parameters
    ----------
    path : str or path
        The folder. Files already present when it is opened are recorded and excluded from
        ``manifest`` unless they change.
    create : bool, default False
        Create it (with parents) if missing; otherwise it must exist.

    Attributes
    ----------
    root : pathlib.Path
        The folder's full path.

    Raises
    ------
    FileNotFoundError
        If it does not exist and ``create`` is False.
    NotADirectoryError
        If it is not a folder, or is a symlink to one.

    Examples
    --------
    >>> from omopbridge import OutputDirectory
    >>> out = OutputDirectory("outputs", create=True)  # doctest: +SKIP
    >>> out.path("figures/plot.png")  # pass this to ggsave()  # doctest: +SKIP
    >>> out.manifest()["files"]  # doctest: +SKIP
    []
    """

    def __init__(self, path: PathLike, *, create: bool = False):
        root = Path(path).expanduser()
        if not root.exists():
            if not create:
                raise FileNotFoundError(f"output directory {root} does not exist; pass create=True "
                                        "to create it")
            root.mkdir(parents=True)
        if root.is_symlink() or not root.is_dir():
            raise NotADirectoryError(f"{root} is not a directory (symlinked directories are refused)")
        self.root = root.resolve()
        # Size, modification time and content hash of what is already there. The hash is what
        # detects a file rewritten with the same size within the clock's resolution; it costs
        # one read of the existing files, once, when the directory is opened.
        self._before = {rel: (*stamp, _digest(self.root / rel)) for rel, stamp in self._scan().items()}

    # -- paths -------------------------------------------------------------------------------
    def path(self, name: PathLike, *, overwrite: bool = False, create_parents: bool = True) -> str:
        """Absolute path (str, for R) of ``name`` inside the directory.

        Parameters
        ----------
        name : str or path
            A relative name, e.g. ``"figures/plot.png"``.
        overwrite : bool, default False
            Allow a name that already exists. R functions overwrite silently, so this is the place to
            decide.
        create_parents : bool, default True
            Create sub-directories, inside the root only.

        Returns
        -------
        str

        Raises
        ------
        ValueError
            For an absolute name, ``..`` or a symlink.
        FileExistsError
            If the name exists and ``overwrite`` is False.
        """
        rel = Path(name)
        if rel.is_absolute() or any(part in ("..", "") for part in rel.parts) or not rel.parts:
            raise ValueError(f"{str(name)!r}: use a relative name inside the output directory")
        target = self.root.joinpath(*rel.parts)
        probe = self.root
        for part in rel.parts[:-1]:
            probe = probe / part
            if probe.is_symlink():
                raise ValueError(f"{str(name)!r}: {part!r} is a symlink; outputs never follow symlinks")
        if target.is_symlink():
            raise ValueError(f"{str(name)!r} is a symlink; outputs never follow symlinks")
        if os.path.commonpath([str(self.root), os.path.realpath(target)]) != str(self.root):
            raise ValueError(f"{str(name)!r} resolves outside the output directory")
        if target.exists() and not overwrite:
            raise FileExistsError(f"{rel} already exists in the output directory; pass overwrite=True "
                                  "to let the R function replace it, or choose another name")
        if create_parents:
            target.parent.mkdir(parents=True, exist_ok=True)
        return str(target)

    def __truediv__(self, name: PathLike) -> str:
        return self.path(name)

    # -- manifest ----------------------------------------------------------------------------
    def _scan(self) -> Dict[str, Tuple[int, int]]:
        found: Dict[str, Tuple[int, int]] = {}
        for dirpath, dirnames, filenames in os.walk(self.root, followlinks=False):
            for f in filenames:
                p = Path(dirpath) / f
                if p.is_symlink():
                    continue
                st = p.stat()
                found[p.relative_to(self.root).as_posix()] = (st.st_size, st.st_mtime_ns)
        return found

    def manifest(self, *, include_existing: bool = False) -> Dict[str, Any]:
        """List what was generated since the directory was opened.

        Parameters
        ----------
        include_existing : bool, default False
            Also list pre-existing, unchanged files.

        Returns
        -------
        dict
            ``files`` (relative ``path``, ``kind``, ``media_type``, ``bytes``, ``sha256``, ``status``
            new/modified, and for HTML the local ``assets`` it references), plus
            ``skipped_symlinks``. No absolute paths.
        """
        now = self._scan()
        files: List[Dict[str, Any]] = []
        for rel, stamp in sorted(now.items()):
            p = self.root / rel
            digest = None
            if rel not in self._before:
                status = "new"
            elif self._before[rel][:2] != stamp:
                status = "modified"
            else:                                    # same size and time: compare the content
                digest = _digest(p)
                status = "modified" if digest != self._before[rel][2] else "unchanged"
            if status == "unchanged" and not include_existing:
                continue
            with open(p, "rb") as fh:
                head = fh.read(4096)
            kind, media = _kind(p, head)
            entry: Dict[str, Any] = {"path": rel, "kind": kind, "media_type": media,
                                     "bytes": stamp[0], "sha256": digest or _digest(p), "status": status}
            if kind == "html":
                entry["assets"] = self._assets(p, now)
            files.append(entry)
        skipped = sorted(str(p.relative_to(self.root).as_posix()) for p in self.root.rglob("*") if p.is_symlink())
        return {"root": self.root.name, "files": files, "skipped_symlinks": skipped}

    def _assets(self, html: Path, present: Dict[str, Any]) -> List[str]:
        """Local files an HTML file refers to (src/href), kept relative to the directory."""
        refs = set()
        data = html.read_bytes()
        for m in _REF.finditer(data):
            ref = m.group(1).decode("utf-8", "replace")
            if "://" in ref or ref.startswith(("data:", "/", "mailto:", "javascript:")):
                continue
            target = os.path.normpath(os.path.join(html.parent.relative_to(self.root).as_posix(), ref))
            if not target.startswith("..") and Path(target).as_posix() in present:
                refs.add(Path(target).as_posix())
        return sorted(refs)

    def __repr__(self) -> str:
        return f"OutputDirectory({self.root.name!r})"
