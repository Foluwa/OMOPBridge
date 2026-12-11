"""Collect pages from elsewhere in the repository, before Quarto builds the website.

`make docs` runs this. Nothing here starts R or runs a notebook.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

website = Path(__file__).resolve().parent
repo = website.parent
github = "https://github.com/Foluwa/OMOPBridge/blob/main/"


def without_interactive_plots(text):
    """An interactive plot is a file made when a notebook runs, so the website does not have it."""
    notebook = json.loads(text)
    for cell in notebook["cells"]:
        for output in cell.get("outputs", []):
            if "<iframe" in "".join(output.get("data", {}).get("text/html", "")):
                output["data"] = {"text/plain": ["(Run the notebook to see the interactive plot.)"]}
    return json.dumps(notebook, indent=1)


def collect(source, target, links_to_github):
    """Copy a page, pointing links at GitHub when they lead outside the website."""
    text = source.read_text(encoding="utf-8")
    if source.suffix == ".ipynb":
        text = without_interactive_plots(text)
    for link in links_to_github:
        text = text.replace(f"]({link}", f"]({github}{links_to_github[link]}")
    target.parent.mkdir(exist_ok=True)
    if not target.exists() or target.read_text(encoding="utf-8") != text:
        target.write_text(text, encoding="utf-8")


# the example notebooks, with the results saved in them
for notebook in sorted((repo / "examples").glob("*.ipynb")):
    collect(notebook, website / "articles" / notebook.name,
            {"../": "", "benchmark.qmd": "examples/benchmark.qmd"})

# the guide for contributors
collect(repo / "docs" / "documentation-standard.md", website / "contributing.md",
        {"decisions/": "docs/decisions/", "audits/": "docs/audits/",
         "conversion-compatibility.md": "docs/conversion-compatibility.md"})

# the version shown at the top of every page
version = re.search(r'^version = "(.+)"', (repo / "pyproject.toml").read_text(), re.M).group(1)
(website / "_version.yml").write_text(
    f'website:\n  navbar:\n    title: "OMOPBridge <small class=\'version\'>{version}</small>"\n')

# the reference pages, from the docstrings
shutil.rmtree(website / "reference", ignore_errors=True)
subprocess.run(["quartodoc", "build"], cwd=website, check=True,
               env={**os.environ, "PYTHONPATH": str(repo)})
