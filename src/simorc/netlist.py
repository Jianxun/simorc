"""Change device values in the text of a SPICE netlist."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from simorc.config import Entry, SimorcError, suggest

QUOTED = r"""'[^']*'|"[^"]*"|\{[^{}]*\}"""
# Parentheses outside quotes only group nodes or parameters, so they end a word
WORD = re.compile(rf"(?:{QUOTED}|[^\s'\"{{}}()])+")
ASSIGNMENT = re.compile(rf"(?<![\w.])([A-Za-z_]\w*)\s*=\s*((?:{QUOTED}|[^\s'\"{{}}(),=])+)")
COMMENT = re.compile(r";|//|(?<!\S)\$")


@dataclass
class Line:
    """A line with its `+` continuations joined.

    `code` has the same length as the text it covers: comments, line breaks and `+` are
    replaced by spaces. So offset i in `code` is offset `start + i` in the netlist.
    """

    number: int
    start: int
    code: str

    @property
    def name(self) -> str:
        return self.code.split()[0]


@dataclass
class Cell:
    name: str
    number: int
    devices: list[Line] = field(default_factory=list)


def apply_overrides(text: str, overrides: list[Entry], source: str) -> tuple[str, dict[str, str]]:
    """Return the changed netlist, and the value each override's target now has.

    An override with an empty value changes nothing, but its device must still exist.
    `source` is the netlist's name for messages.
    """
    cells = _read_cells(text)
    edits: dict[tuple[int, int], str] = {}
    targets: dict[tuple[int, str], Entry] = {}
    values: dict[str, str] = {}
    for entry in overrides:
        cell_name, device, name = entry.label.rsplit(".", 2)
        cell = _find_cell(cells, cell_name, entry, text, source)
        line = _find_device(cell, device, entry, source)

        target = (line.start, name.lower())
        if target in targets:
            raise SimorcError(
                f"{entry.where}: `{entry.label}` and `{targets[target].label}` "
                f"({targets[target].where}) are the same device, {line.name} at "
                f"{source}:{line.number}. Keep one."
            )
        targets[target] = entry

        span = _find_value(line, name, entry, source)
        if span is None:  # `m` left out by the netlister
            end = line.start + len(line.code.rstrip())
            if entry.value:
                edits[end, end] = f" {name}={entry.value}"
            values[entry.label] = entry.value or "1"
        else:
            if entry.value:
                edits[span] = entry.value
            values[entry.label] = entry.value or text[slice(*span)]

    for (start, end), new in sorted(edits.items(), reverse=True):
        text = text[:start] + new + text[end:]
    return text, values


def _read_lines(text: str) -> list[Line]:
    lines: list[Line] = []
    start = 0
    for number, raw in enumerate(text.split("\n"), 1):
        comment = COMMENT.search(raw)
        code = raw[: comment.start()] if comment else raw
        code = "" if code.lstrip().startswith("*") else code
        if code.lstrip().startswith("+") and lines:
            last = lines[-1]
            last.code = last.code.ljust(start - last.start) + code.replace("+", " ", 1)
        elif code.strip():
            lines.append(Line(number, start, code))
        start += len(raw) + 1
    return lines


def _read_cells(text: str) -> list[Cell]:
    """Every .subckt with its own devices; a nested .subckt keeps its devices to itself."""
    cells: list[Cell] = []
    open_cells: list[Cell] = []
    for line in _read_lines(text):
        words = line.code.split()
        command = words[0].lower()
        if command == ".subckt" and len(words) > 1:
            open_cells.append(Cell(words[1], line.number))
            cells.append(open_cells[-1])
        elif command == ".ends" and open_cells:
            open_cells.pop()
        elif command[0].isalpha() and open_cells:
            open_cells[-1].devices.append(line)
    return cells


def _find_cell(cells: list[Cell], name: str, entry: Entry, text: str, source: str) -> Cell:
    found = [cell for cell in cells if cell.name.lower() == name.lower()]
    if len(found) == 1:
        return found[0]
    if found:
        numbers = ", ".join(str(cell.number) for cell in found)
        raise SimorcError(
            f"{entry.where}: `.subckt {name}` is defined {len(found)} times in {source} "
            f"(lines {numbers}), so `{entry.label}` is ambiguous."
        )
    if re.search(rf"^\*+\s*\.subckt\s+{re.escape(name)}(?!\S)", text, re.IGNORECASE | re.MULTILINE):
        hint = (
            " It is there, but commented out: xschem does this for the top-level schematic. "
            "Make the netlist with the top level as a .subckt."
        )
    else:
        hint = suggest(name, [cell.name for cell in cells])
    raise SimorcError(f"{entry.where}: {source} has no `.subckt {name}`.{hint}")


def _find_device(cell: Cell, device: str, entry: Entry, source: str) -> Line:
    names = (device.lower(), "x" + device.lower())
    found = [line for line in cell.devices if line.name.lower() in names]
    if len(found) == 1:
        return found[0]
    if found:
        places = " and ".join(f"{line.name} (line {line.number})" for line in found)
        raise SimorcError(
            f"{entry.where}: `{entry.label}` is ambiguous: {source} has {places} in "
            f"`.subckt {cell.name}`. Rename one in the schematic."
        )
    raise SimorcError(
        f"{entry.where}: no device {device} or X{device} in `.subckt {cell.name}` of {source}."
        + suggest(device, [line.name for line in cell.devices])
    )


def _find_value(line: Line, name: str, entry: Entry, source: str) -> tuple[int, int] | None:
    """Where the value is in the netlist, or None for an `m` that isn't written."""
    place = f"{line.name} at {source}:{line.number}"
    if name.lower() == "value" and line.name[0].lower() in "rclvi":
        words = list(WORD.finditer(line.code))
        word = words[3] if len(words) > 3 else None
        if word is None or not re.match(r"[-+.\d'\"{]", word.group()):
            raise SimorcError(
                f"{entry.where}: `{entry.label}`: {place} has no plain value after its two nodes"
                + (f" (found `{word.group()}`)." if word else ".")
            )
        return _span(line, word, 0, entry, place)

    assignments = list(ASSIGNMENT.finditer(line.code))
    found = [match for match in assignments if match[1].lower() == name.lower()]
    if len(found) == 1:
        return _span(line, found[0], 2, entry, place)
    if found:
        raise SimorcError(f"{entry.where}: `{entry.label}`: {place} sets `{name}` {len(found)} times.")
    if re.search(rf"(?<![\w.]){re.escape(name)}\s*=", line.code, re.IGNORECASE):
        raise SimorcError(f"{entry.where}: `{entry.label}`: can't read the value of `{name}` in {place}.")
    if name.lower() == "m":
        return None
    raise SimorcError(
        f"{entry.where}: `{entry.label}`: {place} has no `{name}=`."
        + suggest(name, [match[1] for match in assignments])
    )


def _span(line: Line, match: re.Match, group: int, entry: Entry, place: str) -> tuple[int, int]:
    if line.code[match.end(group) :].startswith("("):  # like 2*(a+b): this is only its start
        raise SimorcError(
            f"{entry.where}: `{entry.label}`: {place} has a formula without quotes. Put it in quotes."
        )
    return line.start + match.start(group), line.start + match.end(group)
