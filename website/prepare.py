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


COLAB = "https://colab.research.google.com/github/Foluwa/OMOPBridge/blob/main/examples/"
COLAB_LIMITS = {"04_results_plots_shiny.ipynb": " The Shiny app starts inside Colab, so its address does "
                "not open from your browser; the rest of the notebook works."}


def as_article(text, name):
    """The notebook as a website article: links to GitHub and Colab, saved outputs only."""
    notebook = json.loads(text)
    for cell in notebook["cells"]:
        for output in cell.get("outputs", []):
            data = output.get("data", {})
            # an interactive plot is a file made when the notebook runs: the website does not have it
            if "<iframe" in "".join(data.get("text/html", "")):
                output["data"] = {"text/plain": ["(Run the notebook to see the interactive plot.)"]}
            # warnings name the kernel's temporary file, which says nothing to a reader
            if "text" in output:
                output["text"] = [re.sub(r"/(?:private/)?var/folders/\S+?/ipykernel_\d+/\d+\.py", "<cell>", line)
                                  for line in output["text"]]
    links = [
        '::: {.callout-note appearance="simple"}\n',
        f"[View on GitHub]({github}examples/{name}) · [Open in Colab]({COLAB}{name})\n\n",
        "The results shown were saved when the notebook was last run in the repository. Building this "
        "website does not run it, so they are not new evidence about the current version.\n\n",
        "Its first cells install OMOPBridge and the R packages it needs, skipping anything already "
        "installed, so it also runs in Colab (see [Google Colab](../user-guide.html#google-colab))."
        + COLAB_LIMITS.get(name, "") + "\n",
        ":::\n"]
    notebook["cells"].insert(1, {"cell_type": "markdown", "metadata": {}, "source": links})
    return json.dumps(notebook, indent=1)


def collect(source, target, links_to_github):
    """Copy a page, pointing links at GitHub when they lead outside the website."""
    text = source.read_text(encoding="utf-8")
    if source.suffix == ".ipynb":
        text = as_article(text, source.name)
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
        {"decisions/": "docs/decisions/", "validation/": "docs/validation/"})

# the user guide: links that leave docs/ go to GitHub
def to_github(text):
    """Point relative links (outside code) at GitHub, as seen from docs/."""
    link = re.compile(r"\]\((?!https?:|#|mailto:)([^)\s]+)\)")
    parts = re.split(r"(```.*?```|`[^`\n]*`)", text, flags=re.S)
    return "".join(part if part.startswith("`") else link.sub(
        lambda m: "](" + github + os.path.normpath("docs/" + m.group(1)).replace(os.sep, "/") + ")", part)
        for part in parts)


guide = (repo / "docs" / "user-guide.md").read_text(encoding="utf-8")
(website / "user-guide.md").write_text(to_github(guide), encoding="utf-8")

# the version shown at the top of every page
version = re.search(r'^version = "(.+)"', (repo / "pyproject.toml").read_text(), re.M).group(1)
(website / "_version.yml").write_text(
    f'website:\n  navbar:\n    title: "OMOPBridge <small class=\'version\'>{version}</small>"\n')

# the reference pages, from the docstrings
shutil.rmtree(website / "reference", ignore_errors=True)
import importlib.util
import sys
if importlib.util.find_spec("quartodoc") is None:
    sys.exit("quartodoc is not installed for this Python. Run `make docs-setup` once, then `make docs`.")
subprocess.run([sys.executable, "-m", "quartodoc", "build"], cwd=website, check=True,
               env={**os.environ, "PYTHONPATH": str(repo)})
