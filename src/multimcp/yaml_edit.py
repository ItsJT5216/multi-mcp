"""Change individual values in YAML text and leave every other character alone.

PyYAML can report where each value sits in the text, so an edit is a splice at
that position. Dumping a parsed config back out would lose comments, ordering,
quoting and any key the config model doesn't know about.
"""
from __future__ import annotations
from dataclasses import dataclass, field
import re
from typing import Any, Iterator, Optional
import yaml


class Replace:
    """Marks a value in a changes tree that replaces what is in the file."""

    def __init__(self, value: Any) -> None:
        self.value = value


def edit_yaml(text: str, changes: dict[str, Any], ascii_only: bool = False) -> str:
    """Return *text* with *changes* applied.

    *changes* mirrors the document's nesting. A nested dict is merged into the
    mapping at that key, creating it if needed; ``Replace(value)`` replaces the
    value. With *ascii_only*, inserted text escapes non-ASCII characters.

    Raises ValueError when an edit would also change something else, which
    happens when the target is shared through a YAML anchor.
    """
    newline = "\r\n" if "\r\n" in text else "\n"
    lacks_final_newline = bool(text) and not text.endswith("\n")
    source = text + newline if lacks_final_newline else text

    splices = _Splices(source, ascii_only)
    root = _parse_tree(source)
    if root is None:
        splices.insert_lines(len(source), changes, indent=0)
    else:
        splices.merge(root, changes, indent=0, in_flow=False)
    result = splices.apply(newline)
    if lacks_final_newline:
        result = result.removesuffix(newline)

    try:
        as_intended = yaml.safe_load(result) == _merged(yaml.safe_load(text), changes)
    except yaml.YAMLError:  # the edit replaced an anchor that is used elsewhere
        as_intended = False
    if not as_intended:
        raise ValueError(
            "this change can't be made without also changing other values "
            "(are they shared through a YAML anchor?)"
        )
    return result


def _plain(value: Any) -> Any:
    """Changes tree -> the plain data it describes."""
    if isinstance(value, Replace):
        return value.value
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def _merged(data: Any, changes: dict[str, Any]) -> dict[str, Any]:
    """Apply *changes* to parsed data: what the edited text has to parse to."""
    merged = dict(data or {})
    for key, change in changes.items():
        if isinstance(change, dict):
            merged[key] = _merged(merged.get(key), change)
        else:
            merged[key] = _plain(change)
    return merged


# ── Reading positions ──────────────────────────────────────────────────────


@dataclass
class _Node:
    """A YAML value and the slice of text it occupies."""

    kind: str  # "scalar", "alias", "map" or "seq"
    start: int
    end: int
    column: int
    text: str = ""
    is_null: bool = False
    in_braces: bool = False
    items: list[tuple[_Node, _Node]] = field(default_factory=list)


def _parse_tree(text: str) -> Optional[_Node]:
    """Parse *text* into nodes, or None when it holds no document."""
    events = yaml.parse(text, Loader=yaml.SafeLoader)
    for event in events:
        if isinstance(event, yaml.DocumentStartEvent):
            return _read_node(next(events), events)
    return None


def _read_node(event: Any, events: Iterator[Any]) -> _Node:
    start, end = event.start_mark, event.end_mark
    node = _Node("scalar", start.index, end.index, start.column)
    if isinstance(event, yaml.AliasEvent):
        node.kind = "alias"
    elif isinstance(event, yaml.ScalarEvent):
        node.text = event.value
        node.is_null = event.style is None and event.value in ("", "~", "null", "Null", "NULL")
    else:
        children: list[_Node] = []
        for child in events:
            if isinstance(child, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                end = child.end_mark
                break
            children.append(_read_node(child, events))
        node.in_braces = bool(event.flow_style)
        # An indented collection's end mark is wherever the next token starts,
        # past any comments, so use the end of its last child instead.
        node.end = end.index if node.in_braces or not children else children[-1].end
        node.kind = "map" if isinstance(event, yaml.MappingStartEvent) else "seq"
        node.column = event.end_mark.column  # its first entry, also after an anchor or `? `
        if node.kind == "map":
            node.items = list(zip(children[::2], children[1::2]))
    return node


# ── Writing ────────────────────────────────────────────────────────────────


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data: Any) -> bool:
        return True


def _represent_str(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    # Escaped line breaks keep a multi-line string valid at any indentation.
    style = '"' if re.search("[\n\x85\u2028\u2029]", value) else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _represent_str)


class _Splices:
    """Collects replacements against one text, then applies them together."""

    def __init__(self, text: str, ascii_only: bool) -> None:
        self.text = text
        self.ascii_only = ascii_only
        self.splices: list[tuple[int, int, str]] = []

    def apply(self, newline: str) -> str:
        out: list[str] = []
        position = 0
        # The sort is stable: where a nested and an outer insertion land on the
        # same spot, the nested one was collected first and stays first.
        for start, end, new in sorted(self.splices, key=lambda splice: splice[0]):
            out += [self.text[position:start], new.replace("\n", newline)]
            position = end
        return "".join(out) + self.text[position:]

    def merge(self, node: _Node, changes: dict[str, Any], indent: int, in_flow: bool) -> None:
        """Merge *changes* into the mapping *node*, whose keys go at *indent*."""
        if node.is_null or (node.kind == "map" and not node.items):
            self._fill_empty(node, changes, indent, in_flow)
            return
        if node.kind != "map":
            raise ValueError("a value that has to be edited is a YAML alias")

        in_flow = in_flow or node.in_braces
        existing = {key.text: (key, value) for key, value in node.items}
        missing = {}
        for name, change in changes.items():
            if name not in existing:
                missing[name] = change
                continue
            key, value = existing[name]
            if isinstance(change, dict):
                self.merge(value, change, key.column + 2, in_flow)
            else:
                self._replace(value, _plain(change), key.column, in_flow)
        if missing and in_flow:
            self._splice(node.items[-1][1].end, ", " + self._inline_items(missing))
        elif missing:
            self.insert_lines(self._next_line(node.end), missing, node.column)

    def insert_lines(self, position: int, changes: dict[str, Any], indent: int) -> None:
        """Insert *changes* as whole lines at *position*, the start of a line."""
        self._splice(position, self._block(_plain(changes), indent))

    def _splice(self, start: int, new: str, end: Optional[int] = None) -> None:
        self.splices.append((start, start if end is None else end, new))

    def _fill_empty(self, node: _Node, changes: dict[str, Any], indent: int, in_flow: bool) -> None:
        """Put the first keys into a mapping written as ``{}``, ``~`` or nothing."""
        written = self.text[node.start:node.end]
        if node.kind == "map" and (in_flow or not re.fullmatch(r"\{\s*\}", written)):
            self._splice(node.end - 1, self._inline_items(changes))
        elif in_flow:
            self._replace(node, _plain(changes), indent, in_flow)
        else:
            if written:
                self._splice(self._end_of_text_before(node), "", node.end)
            self.insert_lines(self._next_line(node.end), changes, indent)

    def _replace(self, node: _Node, value: Any, key_column: int, in_flow: bool) -> None:
        # A block scalar (| or >) ends after its final newline; keep that newline.
        tail = "\n" if self.text[node.start:node.end].endswith("\n") else ""
        if value and isinstance(value, (dict, list)) and not in_flow:
            indent = key_column + 2 if isinstance(value, dict) else key_column
            block = "\n" + self._block(value, indent).removesuffix("\n")
            self._splice(self._end_of_text_before(node), block + tail, node.end)
            return
        space = " " if self.text[node.start - 1] == ":" else ""
        self._splice(node.start, space + self._inline(value) + tail, node.end)

    def _end_of_text_before(self, node: _Node) -> int:
        return len(self.text[:node.start].rstrip())

    def _next_line(self, position: int) -> int:
        if position and self.text[position - 1] == "\n":
            return position  # just after a block scalar
        return self.text.index("\n", position) + 1

    def _block(self, value: Any, indent: int) -> str:
        lines = re.findall(r"[^\n]*\n", self._dump(value, default_flow_style=False))
        return "".join(" " * indent + line for line in lines)

    def _inline(self, value: Any) -> str:
        """One-line form that is valid both inside and outside braces."""
        dumped = self._dump([value], default_flow_style=True, width=float("inf"))
        return dumped.rstrip("\n")[1:-1]

    def _inline_items(self, changes: dict[str, Any]) -> str:
        return self._inline(_plain(changes))[1:-1]

    def _dump(self, value: Any, **options: Any) -> str:
        return yaml.dump(  # pyre-ignore[7]
            value, Dumper=_Dumper, sort_keys=False, allow_unicode=not self.ascii_only, **options
        )
