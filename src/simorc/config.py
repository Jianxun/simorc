"""Read YAML strictly, and load a testbench's config.yaml with its includes."""

from __future__ import annotations

import difflib
import os
import re
from dataclasses import dataclass
from pathlib import Path

import click
import yaml

NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?[A-Za-zµ]*")  # 5, 0.5u, 1e-12, 10MEG


class SimorcError(click.ClickException):
    """A mistake in the user's files. The command prints the message and exits with 1."""


class Text(str):
    """A YAML scalar exactly as written, with the "file:line" it came from."""

    where = ""


@dataclass(frozen=True)
class Entry:
    """One parameter ("cl") or one device value ("amp.M1.w") and where it was set."""

    label: str
    value: str
    where: str
    forced: bool = False


@dataclass(frozen=True)
class Config:
    path: Path
    template: Path
    dut: Path
    parameters: dict[str, str]
    overrides: list[Entry]
    forced: list[tuple[Entry, list[Entry]]]  # each forced entry and the ones it replaced


# ---- messages


def show(path: Path | str) -> str:
    """A path for messages: relative to the current folder when it is inside it."""
    full = os.path.abspath(path)
    short = os.path.relpath(full)
    return full if short.startswith("..") else short


def show_value(value: str) -> str:
    return f"`{value}`" if value else "(empty)"


def suggest(name: str, options) -> str:
    """A hint to append: the closest option, or else what exists."""
    options = list(options)
    by_lower = {option.lower(): option for option in options}
    close = difflib.get_close_matches(name.lower(), by_lower, n=1)
    if close:
        return f" Did you mean `{by_lower[close[0]]}`?"
    if not options:
        return " There are none."
    more = ", ..." if len(options) > 20 else ""
    return f" Known: {', '.join(options[:20])}{more}."


# ---- YAML


def read_file(path: Path, what: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        raise SimorcError(f"{show(path)}: {what} not found.") from None
    except OSError as error:
        raise SimorcError(f"{show(path)}: can't read the {what}: {error.strerror}.") from None


def read_yaml(path: Path, what: str) -> dict:
    """Load a mapping. Every scalar stays text, and a repeated key is an error."""
    data = read_file(path, what)
    try:
        node = yaml.compose(data, Loader=yaml.BaseLoader)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        line = f":{mark.line + 1}" if mark else ""
        problem = getattr(error, "problem", None) or error
        raise SimorcError(f"{show(path)}{line}: not valid YAML: {problem}.") from None
    if node is None:
        return {}
    if not isinstance(node, yaml.MappingNode):
        raise SimorcError(f"{show(path)}: expected `key: value` lines.")
    return _plain(node, path)


def _plain(node: yaml.Node, path: Path):
    if isinstance(node, yaml.SequenceNode):
        return [_plain(item, path) for item in node.value]
    if isinstance(node, yaml.MappingNode):
        result: dict = {}
        for key_node, value_node in node.value:
            key = _plain(key_node, path)
            if not isinstance(key, Text):
                line = key_node.start_mark.line + 1
                raise SimorcError(f"{show(path)}:{line}: a key must be a plain word.")
            if key in result:
                first = next(k for k in result if k == key)
                raise SimorcError(f"{key.where}: `{key}` is already set at {first.where}. Keep one.")
            result[key] = _plain(value_node, path)
        return result
    text = Text(node.value)
    text.where = f"{show(path)}:{node.start_mark.line + 1}"
    return text


def check_keys(data: dict, allowed: tuple[str, ...]) -> None:
    for key in data:
        if key not in allowed:
            raise SimorcError(f"{key.where}: unknown key `{key}`. Allowed here: {', '.join(allowed)}.")


def section(data: dict, name: str, path: Path) -> dict:
    """A nested mapping; missing or empty counts as no entries."""
    value = data.get(name) or {}
    if not isinstance(value, dict):
        raise SimorcError(f"{show(path)}: `{name}` must contain `name: value` lines.")
    return value


# ---- config.yaml


def load_config(folder: Path) -> Config:
    """Load <folder>/config.yaml, merge its includes and check every name."""
    path = Path(folder) / "config.yaml"
    data = read_yaml(path, "testbench config")
    check_keys(data, ("include", "template", "dut", "parameters", "overrides"))

    for key in ("template", "dut"):
        if not isinstance(data.get(key), str) or not data[key]:
            raise SimorcError(f"{show(path)}: `{key}` is missing. Add `{key}: <path>`.")

    included = []
    for name in _include_list(data, path):
        other = path.parent / name
        shared = read_yaml(other, f"file included at {name.where}")
        for key in shared:
            if key in ("include", "template", "dut"):
                raise SimorcError(
                    f"{key.where}: an included file can't set `{key}`. Move it to {show(path)}."
                )
        check_keys(shared, ("parameters", "overrides"))
        included.append((shared, other))

    forced: list = []
    merged = []
    for read in (_read_parameters, _read_overrides):
        own = read(data, path)
        others = [read(shared, other) for shared, other in included]
        merged.append(_merge(own, others, path, forced))

    parameters = {entry.label: entry.value for entry in merged[0]}
    for entry in merged[1]:
        _check_override(entry, parameters)
    return Config(
        path, path.parent / data["template"], path.parent / data["dut"], parameters, merged[1], forced
    )


def _include_list(data: dict, path: Path) -> list[Text]:
    names = data.get("include") or []
    names = names if isinstance(names, list) else [names]
    if not all(isinstance(name, Text) and name for name in names):
        raise SimorcError(f"{show(path)}: `include` must be a path or a list of paths.")
    return names


def _entry(key: Text, value, prefix: str = "") -> Entry:
    name = key[:-1] if key.endswith("!") else str(key)
    if not isinstance(value, str):
        raise SimorcError(f"{key.where}: `{prefix}{name}` must be a single value.")
    return Entry(prefix + name, str(value), key.where, forced=key.endswith("!"))


def _add(entries: dict, identity: str, entry: Entry) -> None:
    if identity in entries:
        first = entries[identity]
        raise SimorcError(
            f"{entry.where}: `{entry.label}` is already set at {first.where}"
            + (f" as `{first.label}`" if first.label != entry.label else "")
            + ". Keep one."
        )
    entries[identity] = entry


def _read_parameters(data: dict, path: Path) -> dict[str, Entry]:
    entries: dict[str, Entry] = {}
    for key, value in section(data, "parameters", path).items():
        entry = _entry(key, value)
        if not NAME.fullmatch(entry.label):
            raise SimorcError(
                f"{key.where}: `{entry.label}` can't be a parameter name. "
                "Use letters, digits and `_`, starting with a letter."
            )
        if entry.label == "dut":
            raise SimorcError(
                f"{key.where}: a parameter can't be called `dut`; "
                "templates use that name for the netlist. Rename it."
            )
        if entry.label.lower() in ("true", "false", "none", "self"):
            raise SimorcError(
                f"{key.where}: a parameter can't be called `{entry.label}`, "
                "which has its own meaning in Jinja. Rename it."
            )
        _add(entries, entry.label, entry)
    return entries


def _read_overrides(data: dict, path: Path) -> dict[str, Entry]:
    """Device values by lower-case name, because SPICE ignores case."""
    entries: dict[str, Entry] = {}
    cells: dict[str, Text] = {}
    for cell, values in section(data, "overrides", path).items():
        if cell.endswith("!"):
            raise SimorcError(f"{cell.where}: `!` goes on a device value (`M1.w!`), not on `{cell[:-1]}`.")
        if cell.lower() in cells:
            first = cells[cell.lower()]
            raise SimorcError(f"{cell.where}: `{cell}` is already set at {first.where} as `{first}`. Keep one.")
        cells[cell.lower()] = cell
        if not isinstance(values, dict):
            raise SimorcError(f"{cell.where}: `{cell}` must contain lines like `M1.w: 2u`.")
        for key, value in values.items():
            entry = _entry(key, value, prefix=f"{cell}.")
            device_value = entry.label[len(cell) + 1 :]
            if not re.fullmatch(r"[^\s.]+\.[A-Za-z_]\w*", device_value):
                raise SimorcError(
                    f"{key.where}: `{device_value}` isn't a device value. Write `<device>.<name>`, "
                    "like `M1.w`, under the .subckt that contains the device."
                )
            _add(entries, entry.label.lower(), entry)
    return entries


def _merge(own: dict, others: list[dict], path: Path, forced: list) -> list[Entry]:
    """Combine entries. Only the testbench's own file may force a value with `!`."""
    found: dict[str, list[Entry]] = {}
    for entries in others:
        for identity, entry in entries.items():
            if entry.forced:
                raise SimorcError(
                    f"{entry.where}: `{entry.label}!` is in an included file. "
                    f"Only {show(path)} may force a value with `!`."
                )
            found.setdefault(identity, []).append(entry)

    for identity, entry in own.items():
        replaced = found.get(identity, [])
        if not entry.forced:
            found[identity] = replaced + [entry]
        elif replaced:
            forced.append((entry, replaced))
            found[identity] = [entry]
        else:
            raise SimorcError(
                f"{entry.where}: `{entry.label}!` forces nothing: no included file sets "
                f"`{entry.label}`. Remove the `!`, or check the name."
            )

    for first, *rest in found.values():
        for entry in rest:
            if entry.value != first.value:
                raise SimorcError(
                    f"`{entry.label}` has two values: {show_value(first.value)} at {first.where} and "
                    f"{show_value(entry.value)} at {entry.where}. Remove one, or write "
                    f"`{entry.label.split('.', 1)[-1]}!:` in {show(path)} to force a value."
                )
    return [entries[-1] for entries in found.values()]


def _check_override(entry: Entry, parameters: dict[str, str]) -> None:
    value = entry.value
    if not value:
        raise SimorcError(
            f"{entry.where}: `{entry.label}` has no value. Give a number or a parameter name; "
            "to keep the schematic's value, use an empty parameter or remove the line."
        )
    if value[0].isalpha():
        if value not in parameters:
            raise SimorcError(
                f"{entry.where}: `{entry.label}` uses `{value}`, which isn't a parameter."
                + suggest(value, parameters)
            )
    elif not NUMBER.fullmatch(value):
        raise SimorcError(
            f"{entry.where}: `{entry.label}` is `{value}`, which is neither a number nor a "
            "parameter name. Formulas aren't supported."
        )
