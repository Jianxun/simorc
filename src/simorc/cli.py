"""The `simorc` command."""

from __future__ import annotations

import signal
from pathlib import Path

import click

from simorc.case import DECK_FILE, DUT_FILE, check_settable, render_case, write_case
from simorc.config import SimorcError, load_config, show, show_value
from simorc.results import MEASURE_FILE, check_specs, load_measure, measure_sweep
from simorc.run import simulate_sweep, sweep_cases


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


@cli.command()
@click.argument("sweep", type=click.Path(path_type=Path))
@click.option("-j", "jobs", type=click.IntRange(min=1), default=4, show_default=True, help="Cases at once.")
@click.option("--force", is_flag=True, help="Simulate finished cases again.")
@click.option(
    "--timeout", type=click.FloatRange(min=0, min_open=True), default=3600, show_default=True,
    help="Stop a simulation after this many seconds.",
)  # fmt: skip
def run(sweep: Path, jobs: int, force: bool, timeout: float):
    """Simulate the cases of a SWEEP file, then measure them."""
    for name in (signal.SIGTERM, signal.SIGHUP):  # stop like Ctrl-C does, without leaving ngspice behind
        signal.signal(name, signal.default_int_handler)
    measurements = sweep_cases(sweep)[0].path.parent / MEASURE_FILE
    if measurements.is_file():
        load_measure(measurements)  # a mistake in it should show before a long simulation
    simulate_sweep(sweep, jobs, force, timeout)
    measure_sweep(sweep, need_measure=False)


@cli.command()
@click.argument("sweep", type=click.Path(path_type=Path))
def measure(sweep: Path):
    """Measure the cases of a SWEEP file again, without simulating."""
    measure_sweep(sweep)


@cli.command()
@click.argument("specs", type=click.Path(path_type=Path))
@click.argument("sweeps", nargs=-1, metavar="[SWEEP]...")
def check(specs: Path, sweeps: tuple[str, ...]):
    """Check the tables of the sweeps in a SPECS file, or only the named ones."""
    if not check_specs(specs, sweeps):
        raise click.exceptions.Exit(1)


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
