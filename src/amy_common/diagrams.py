"""Mermaid diagrams as text (AMY-187): what Amy's ``add_diagram`` tools check before they put a
diagram in a document or on a slide. The apps draw them in the browser (``@amy-workspaice/suite``
``./diagram``); here we only make sure the source names a diagram type, so a typo comes back to
Amy as an error instead of landing as a broken block.

    source = diagrams.check(args["source"])   # raises DiagramError with the types it knows
    markdown = diagrams.fence(source)          # a ```mermaid block, for Markdown-based apps
"""

import re

KINDS = (
    "flowchart", "graph", "sequenceDiagram", "classDiagram", "stateDiagram", "stateDiagram-v2",
    "erDiagram", "journey", "gantt", "pie", "timeline", "mindmap", "gitGraph", "quadrantChart",
    "requirementDiagram", "C4Context", "C4Container", "C4Component", "C4Dynamic", "C4Deployment",
    "xychart-beta", "xychart", "sankey-beta", "sankey", "block-beta", "block", "packet-beta",
    "packet", "architecture-beta", "architecture", "kanban", "radar-beta", "treemap-beta",
)  # fmt: skip
MAX_SOURCE = 20_000
_KIND = re.compile(r"^\s*([A-Za-z][\w-]*)")
_FENCE = re.compile(r"^```[\w-]*[ \t]*\n?|\n?```$")


class DiagramError(ValueError):
    pass


def kind_of(source: str) -> str:
    """The diagram type a Mermaid source starts with ("" if none), skipping front matter
    (``---`` ... ``---``), ``%%`` comments and ``%%{init}%%`` directives."""
    lines = source.replace("\r\n", "\n").split("\n")
    i = 0
    if lines and lines[0].strip() == "---":
        i = next((j + 1 for j in range(1, len(lines)) if lines[j].strip() == "---"), len(lines))
    for line in lines[i:]:
        text = line.strip()
        if not text or text.startswith("%%"):
            continue
        m = _KIND.match(text)
        return m[1] if m else ""
    return ""


def check(source: str) -> str:
    """The source, trimmed, if it names a known diagram type; else DiagramError."""
    text = _FENCE.sub("", (source or "").strip()).strip()
    if not text:
        raise DiagramError("Give the diagram's Mermaid source.")
    if len(text) > MAX_SOURCE:
        raise DiagramError(f"That diagram is too long (over {MAX_SOURCE} characters).")
    kind = kind_of(text)
    known = {k.lower() for k in KINDS}
    if kind.lower() not in known:
        raise DiagramError(
            "Start the source with a Mermaid diagram type, e.g. flowchart LR, sequenceDiagram, "
            "stateDiagram-v2, classDiagram, erDiagram, gantt, timeline or mindmap."
            + (f' "{kind}" isn\'t one.' if kind else "")
        )
    return text


def fence(source: str) -> str:
    """A Markdown ```mermaid block for the source."""
    return f"```mermaid\n{source.strip()}\n```"
