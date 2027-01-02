"""The `simorc` command."""

from __future__ import annotations

from pathlib import Path

import click

from simorc.case import DECK_FILE, DUT_FILE, check_settable, render_case, write_case
from simorc.config import SimorcError, load_config, show, show_value


@click.group()
@click.version_option(package_name="simorc")
def cli():
    """Run one SPICE testbench over a grid of parameters."""


@cli.command()
@click.argument("testbench", type=click.Path(path_type=Path))
@click.option("-p", "settings", multiple=True, metavar="NAME=VALUE", help="Set a parameter. Repeatable.")
@click.option("-o", "output", type=click.Path(path_type=Path), help="Default: results/render/<testbench>.")
def render(testbench: Path, settings: tuple[str, ...], output: Path | None):
    """Write the deck and netlist of one case of the TESTBENCH folder."""
    config = load_config(testbench)
    values = _parse_settings(settings)
    check_settable(config, values, "-p")
    case = render_case(config, values)

    folder = testbench.absolute()
    output = output or folder.parent.parent / "results" / "render" / folder.name
    write_case(case, config, output)

    for entry, replaced in config.forced:
        old = ", ".join(f"{show_value(other.value)} ({other.where})" for other in replaced)
        line = f"forced {entry.label} = {show_value(entry.value)} ({entry.where}), replacing {old}"
        if entry.label in values:
            line += f"; then -p set it to {show_value(values[entry.label])}"
        click.echo(line)
    click.echo(f"wrote {show(output / DECK_FILE)}")
    click.echo(f"wrote {show(output / DUT_FILE)}")


def _parse_settings(settings: tuple[str, ...]) -> dict[str, str]:
    values: dict[str, str] = {}
    for setting in settings:
        name, equals, value = setting.partition("=")
        if not equals or not name:
            raise SimorcError(f"-p {setting}: write it as name=value.")
        if name in values:
            raise SimorcError(f"-p {setting}: `{name}` is given twice.")
        values[name] = value
    return values
