"""Quartodoc's usual reference pages, plus the "Warns" section, which it does not support yet."""
from griffe import DocstringSectionWarns
from plum import dispatch
from quartodoc.renderers.md_renderer import MdRenderer, ParamRow


class Renderer(MdRenderer):
    style = "omopbridge"

    @dispatch
    def render(self, el: DocstringSectionWarns):
        rows = [ParamRow(None, w.description, annotation=self.render_annotation(w.annotation))
                for w in el.value]
        return self._render_table(rows, ["Name", "Type", "Description"], "returns")
