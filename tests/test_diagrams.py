import pytest

from amy_common import diagrams


def test_amy_187_known_types_pass_and_fence():
    src = diagrams.check("  flowchart LR\n  A --> B\n")
    assert src == "flowchart LR\n  A --> B"
    assert diagrams.fence(src) == "```mermaid\nflowchart LR\n  A --> B\n```"
    assert diagrams.check("sequenceDiagram\n  A->>B: hi")
    assert diagrams.check("stateDiagram-v2\n  [*] --> On")


def test_amy_187_front_matter_and_directives_are_skipped():
    src = "---\ntitle: Flow\n---\n%%{init: {'theme': 'dark'}}%%\n%% a note\ngraph TD\n  A-->B"
    assert diagrams.kind_of(src) == "graph"
    assert diagrams.check(src)


def test_amy_187_unknown_or_empty_source_is_refused():
    with pytest.raises(diagrams.DiagramError, match="flowchart"):
        diagrams.check("boxes\n  A -> B")
    with pytest.raises(diagrams.DiagramError, match="Mermaid source"):
        diagrams.check("   ")


def test_amy_187_fences_inside_the_source_are_removed():
    assert "```" not in diagrams.check('```mermaid\npie\n  "a": 1\n```')
