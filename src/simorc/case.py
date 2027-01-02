"""The cases of a testbench: expand a sweep, and turn one set of values into SPICE text."""

from __future__ import annotations

import itertools
from dataclasses import dataclass, replace
from pathlib import Path

import jinja2

from simorc.config import (
    NUMBER,
    Config,
    SimorcError,
    check_keys,
    load_config,
    read_file,
    read_yaml,
    section,
    show,
    suggest,
)
from simorc.netlist import apply_overrides

DECK_FILE = "deck.spice"
DUT_FILE = "dut.spice"  # what {{ dut }} becomes: the copy next to the deck

JINJA = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
JINJA.globals.clear()  # only parameters and `dut` are names


@dataclass(frozen=True)
class Case:
    parameters: dict[str, str]
    deck: str
    netlist: str
    device_values: dict[str, str]  # "amp.M1.w" -> the value in the netlist, overridden or not


# ---- template


def read_template(config: Config) -> tuple[str, dict[str, int]]:
    """Return the template's text and the names it uses, each with its first line number."""
    source = read_file(config.template, f"template of {show(config.path)}").decode("utf-8", "surrogateescape")
    where = show(config.template)
    names: dict[str, int] = {}
    inside: list | None = None  # the tokens of the current {{ }}
    try:
        for line, token, text in JINJA.lex(source):
            if token in ("block_begin", "raw_begin"):
                raise SimorcError(
                    f"{where}:{line}: `{{% %}}` blocks aren't allowed. A template may only "
                    "contain `{{ name }}`; use a second testbench for a different deck."
                )
            if token == "variable_begin":
                inside = []
            elif token == "variable_end":
                if len(inside) != 1 or inside[0][0] != "name":
                    raise SimorcError(
                        f"{where}:{line}: `{{{{ {''.join(text for _, text in inside)} }}}}` isn't a plain name. "
                        "Values are text, so formulas and filters aren't allowed; add a parameter."
                    )
                names.setdefault(inside[0][1], line)
                inside = None
            elif inside is not None and token != "whitespace":
                inside.append((token, text))
        JINJA.parse(source)
    except jinja2.TemplateSyntaxError as error:
        raise SimorcError(f"{where}:{error.lineno}: {error.message}") from None

    for name, line in names.items():
        if name != "dut" and name not in config.parameters:
            raise SimorcError(
                f"{where}:{line}: `{name}` isn't a parameter in {show(config.path)}."
                + suggest(name, [*config.parameters, "dut"])
            )
    if config.overrides and "dut" not in names:
        raise SimorcError(
            f"{where}: the overrides in {show(config.path)} would have no effect, because the "
            "template doesn't use `{{ dut }}`. Add `.include {{ dut }}`."
        )
    return source, names


def check_settable(config: Config, names, where: str) -> None:
    """Each name given by a sweep or `-p` must be declared, and must change something."""
    _, used = read_template(config)
    used = {*used, *(entry.value for entry in config.overrides)}
    for name in names:
        place = getattr(name, "where", "") or where
        if name not in config.parameters:
            raise SimorcError(
                f"{place}: `{name}` isn't a parameter in {show(config.path)}."
                + suggest(name, config.parameters)
            )
        if name not in used:
            raise SimorcError(
                f"{place}: changing `{name}` would do nothing: neither {show(config.template)} "
                f"nor an override in {show(config.path)} uses it."
            )


# ---- sweep file


def load_sweep(path: Path) -> tuple[Config, list[dict[str, str]]]:
    """Load sweeps/<name>.yaml. Each case is a dict of the swept values, first name slowest."""
    path = Path(path)
    data = read_yaml(path, "sweep file")
    check_keys(data, ("testbench", "parameters"))

    benches = path.absolute().parent.parent / "tb"
    name = data.get("testbench")
    if not isinstance(name, str) or not name:
        raise SimorcError(f"{show(path)}: `testbench` is missing. Add `testbench: <folder in tb/>`.")
    if not (benches / name / "config.yaml").is_file():
        known = sorted(config.parent.name for config in benches.glob("*/config.yaml"))
        raise SimorcError(
            f"{name.where}: no testbench `{name}`: {show(benches / name / 'config.yaml')} "
            f"doesn't exist.{suggest(name, known)}"
        )
    config = load_config(benches / name)

    swept = section(data, "parameters", path)
    check_settable(config, swept, show(path))
    lists = []
    for key, values in swept.items():
        values = values if isinstance(values, list) else [values] if values else []
        if not values or not all(isinstance(value, str) for value in values):
            raise SimorcError(f"{key.where}: `{key}` needs a value or a list of values, like `[5p, 10p]`.")
        lists.append([str(value) for value in values])
    keys = [str(key) for key in swept]
    return config, [dict(zip(keys, values)) for values in itertools.product(*lists)]


# ---- one case


def render_case(config: Config, values: dict[str, str]) -> Case:
    """Build the deck and netlist. `values` replace the config's parameter values."""
    parameters = {**config.parameters, **values}
    template, names = read_template(config)
    for name, line in names.items():
        if name != "dut" and not parameters[name]:
            raise SimorcError(
                f"{show(config.template)}:{line}: `{name}` is empty. Give it a value in "
                f"{show(config.path)}, in the sweep or with -p."
            )

    resolved = []
    for entry in config.overrides:
        value = parameters.get(entry.value, entry.value)
        if value and not NUMBER.fullmatch(value):
            raise SimorcError(
                f"{entry.where}: `{entry.label}` needs a number, but parameter "
                f"`{entry.value}` is `{value}`."
            )
        resolved.append(replace(entry, value=value))

    # surrogateescape keeps bytes that aren't UTF-8 unchanged
    netlist = read_file(config.dut, f"netlist (`dut` in {show(config.path)})")
    netlist, device_values = apply_overrides(
        netlist.decode("utf-8", "surrogateescape"), resolved, show(config.dut)
    )
    deck = JINJA.from_string(template).render({**parameters, "dut": DUT_FILE})
    return Case(parameters, deck, netlist, device_values)


def write_case(case: Case, config: Config, folder: Path) -> None:
    """Write deck.spice and dut.spice, but never over one of the inputs."""
    files = {folder / DECK_FILE: case.deck, folder / DUT_FILE: case.netlist}
    for path in files:
        for source in (config.dut, config.template):
            if path.exists() and path.samefile(source):
                raise SimorcError(f"{show(path)} is an input and would be overwritten. Use another folder.")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for path, text in files.items():
            path.write_bytes(text.encode("utf-8", "surrogateescape"))
    except OSError as error:
        raise SimorcError(f"{show(folder)}: can't write the case: {error.strerror}.") from None
