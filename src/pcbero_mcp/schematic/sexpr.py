"""Lossless KiCad S-expression parser and serializer.

Represents KiCad S-expressions using native Python lists, where:
- `Symbol(str)`: unquoted identifier/atom (e.g. `kicad_sch`, `yes`, `no`, `passive`)
- `str`: quoted string (e.g. `"R"`, `"Device:R"`, `""`)
- `int` / `float`: numeric literals
- `list`: parenthesized expression `(head arg1 arg2 ...)`
"""

from __future__ import annotations

import copy
from typing import Any


class Symbol(str):
    """Unquoted S-expression atom/identifier."""

    def __repr__(self) -> str:
        return f"Symbol({super().__repr__()})"


Atom = Symbol | str | int | float
SExpr = list[Any]

_INLINE_HEADS = frozenset({"xy", "pts", "at", "size", "font", "stroke", "fill", "color", "paper", "offset", "justify", "length"})


def _parse_number_or_symbol(token: str) -> Atom:
    """Convert an unquoted token into int, float, or Symbol."""
    # Fast check before exception handling
    first = token[0]
    if first.isdigit() or first in "+-.":
        try:
            if "." not in token and "e" not in token and "E" not in token:
                return int(token)
            return float(token)
        except ValueError:
            pass
    return Symbol(token)


def parse_sexpr(text: str) -> SExpr:
    """Parse a KiCad S-expression string into nested Python lists (iterative)."""
    stack: list[list[Any]] = [[]]
    n = len(text)
    i = 0

    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
            continue

        if ch == "(":
            new_list: list[Any] = []
            stack[-1].append(new_list)
            stack.append(new_list)
            i += 1
            continue

        if ch == ")":
            if len(stack) <= 1:
                raise ValueError(f"Unexpected ')' at offset {i}")
            stack.pop()
            i += 1
            continue

        if ch == '"':
            i += 1
            chars: list[str] = []
            closed = False
            while i < n:
                c = text[i]
                if c == "\\":
                    i += 1
                    if i >= n:
                        raise ValueError("Unterminated escape sequence in string")
                    esc = text[i]
                    if esc == "n":
                        chars.append("\n")
                    elif esc == "r":
                        chars.append("\r")
                    elif esc == "t":
                        chars.append("\t")
                    elif esc == '"':
                        chars.append('"')
                    elif esc == "\\":
                        chars.append("\\")
                    else:
                        chars.append(esc)
                    i += 1
                elif c == '"':
                    closed = True
                    i += 1
                    break
                else:
                    chars.append(c)
                    i += 1
            if not closed:
                raise ValueError("Unterminated quoted string")
            stack[-1].append("".join(chars))
            continue

        # Unquoted atom (symbol or number)
        start = i
        while i < n and text[i] not in ' \t\r\n()"':
            i += 1
        token = text[start:i]
        stack[-1].append(_parse_number_or_symbol(token))

    if len(stack) != 1:
        raise ValueError("Unclosed '(' in S-expression")

    root = stack[0]
    if len(root) == 1:
        return root[0]
    return root


def _escape_str(value: str) -> str:
    """Escape a Python string for KiCad quoted string output."""
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _format_atom(atom: Atom) -> str:
    if isinstance(atom, Symbol):
        return str(atom)
    if isinstance(atom, bool):
        return "yes" if atom else "no"
    if isinstance(atom, int):
        return str(atom)
    if isinstance(atom, float):
        if atom.is_integer():
            return str(int(atom))
        return f"{atom:.6f}".rstrip("0").rstrip(".")
    if isinstance(atom, str):
        return _escape_str(atom)
    raise TypeError(f"Unsupported S-expression atom type: {type(atom)!r}")


def _is_leaf_list(node: list[Any]) -> bool:
    """True when list has no nested sublists."""
    return all(not isinstance(item, list) for item in node)


def _should_inline(node: list[Any]) -> bool:
    """Determine if an S-expression list should be formatted on a single line."""
    if not node:
        return True
    head = node[0]
    if isinstance(head, Symbol) and head == "pts":
        return len(node) <= 7 and all(
            isinstance(child, list) and _is_leaf_list(child) for child in node[1:]
        )
    if _is_leaf_list(node):
        if isinstance(head, Symbol) and head in _INLINE_HEADS:
            return True
        return len(node) <= 4
    return False


def dumps_sexpr(node: Any, indent: int = 0) -> str:
    """Serialize a nested Python list S-expression into KiCad-formatted text."""
    if not isinstance(node, list):
        return _format_atom(node)

    if _should_inline(node):
        parts = [dumps_sexpr(item, indent) for item in node]
        return "(" + " ".join(parts) + ")"

    tab = "\t" * indent
    child_tab = "\t" * (indent + 1)
    lines: list[str] = []

    if not node:
        return "()"

    head_str = dumps_sexpr(node[0], indent)
    # Keep simple leading atoms on the opening line (e.g. `(symbol "R"`, `(property "Reference" "R"`)
    idx = 1
    opening_atoms: list[str] = [head_str]
    while idx < len(node) and not isinstance(node[idx], list):
        opening_atoms.append(dumps_sexpr(node[idx], indent))
        idx += 1

    lines.append("(" + " ".join(opening_atoms))
    for item in node[idx:]:
        rendered = dumps_sexpr(item, indent + 1)
        lines.append(f"{child_tab}{rendered}")
    lines.append(f"{tab})")
    return "\n".join(lines)


def node_tag(node: Any) -> str | None:
    """Return the tag name if node is a non-empty S-expression list."""
    if isinstance(node, list) and node and isinstance(node[0], (Symbol, str)):
        return str(node[0])
    return None


def find_child(node: list[Any], tag: str) -> list[Any] | None:
    """Find the first direct child list with the given tag."""
    for item in node[1:]:
        if node_tag(item) == tag:
            return item
    return None


def find_children(node: list[Any], tag: str) -> list[list[Any]]:
    """Find all direct child lists with the given tag."""
    return [item for item in node[1:] if node_tag(item) == tag]


def get_prop(node: list[Any], prop_name: str) -> str | None:
    """Return the value of `(property "<prop_name>" "<value>" ...)` if present."""
    for child in find_children(node, "property"):
        if len(child) >= 3 and str(child[1]) == prop_name:
            return str(child[2])
    return None


def set_prop(node: list[Any], prop_name: str, value: str) -> bool:
    """Set the value of an existing `(property "<prop_name>" ...)` node."""
    for child in find_children(node, "property"):
        if len(child) >= 3 and str(child[1]) == prop_name:
            child[2] = str(value)
            return True
    return False


def clone_node(node: Any) -> Any:
    """Deep copy an S-expression node."""
    return copy.deepcopy(node)
