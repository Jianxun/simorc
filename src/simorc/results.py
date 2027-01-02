"""Measure the cases of a sweep, write its table, and check the table against specs.yaml."""

from __future__ import annotations

import csv
import io
import math
import numbers
import os
import re
import traceback
from decimal import Decimal
from pathlib import Path
from typing import Callable

import click
import pytest

from simorc.case import DECK_FILE, DUT_FILE
from simorc.config import NUMBER, SimorcError, check_keys, read_file, read_yaml, show, suggest
from simorc.run import FIRST_COLUMNS, LAST_COLUMN, TABLE_FILE, case_folder, read_record, sweep_cases

MEASURE_FILE = "measure.py"
SUFFIXES = {
    "meg": "1e6", "mil": "25.4e-6", "t": "1e12", "g": "1e9", "k": "1e3", "m": "1e-3",
    "u": "1e-6", "µ": "1e-6", "n": "1e-9", "p": "1e-12", "f": "1e-15", "a": "1e-18",
}  # fmt: skip


def spice_number(text: str) -> float | None:
    """`5p` is 5e-12 and `10MEG` is 1e7, as in SPICE. None if it isn't a number."""
    if not NUMBER.fullmatch(text):
        return None
    digits, letters = re.fullmatch(r"([-+\d.]+(?:[eE][-+]?\d+)?)(.*)", text).groups()
    letters = letters.lower()
    scale = next((SUFFIXES[suffix] for suffix in SUFFIXES if letters.startswith(suffix)), "1")
    return float(Decimal(digits) * Decimal(scale))


def plain(value: str | float) -> str:
    """A table cell: numbers without a SPICE suffix, other text unchanged."""
    if isinstance(value, str):
        number = spice_number(value)
        if number is None:
            return value
        value = number
    return repr(float(value)).removesuffix(".0")


# ---- what measure.py works with


class Named(dict):
    """A dict whose error for a missing name suggests the right one."""

    def __missing__(self, name):
        raise SimorcError(f"no `{name}`." + suggest(str(name), self))


class MeasuredCase:
    """The argument of `measure(case)`."""

    def __init__(self, folder: Path, parameters: dict[str, str]) -> None:
        self.dir = folder
        self.params = Named()
        for name, text in parameters.items():
            number = spice_number(text)
            self.params[name] = text if number is None else number

    def raw(self, name: str, plot: int | str | None = None) -> Named:
        """Signals of <name>.raw by name, as numpy arrays. `plot` is a number from 0 or a plot name."""
        with self._open(f"{name}.h5") as file:
            group = _pick_plot(file, name, plot)
            names = [text.decode() for text in group["vector_names"][()]]
            columns = group["vectors"][()].T
        signals = Named(zip(names, columns))
        if names and names[0] == "frequency":  # complex in an AC analysis
            signals[names[0]] = columns[0].real
        return signals

    def op(self, name: str) -> Named:
        """Values of <name>.op: device path -> name -> number."""
        with self._open(f"{name}.op.h5") as file:
            groups = [file["devices"], *file.get("elements", {}).values()]
            return Named(
                (device, Named((key, float(value[()])) for key, value in values.items()))
                for group in groups
                for device, values in group.items()
            )

    def _open(self, name: str):
        import h5py

        if not (self.dir / name).is_file():
            known = sorted(path.name for path in self.dir.glob("*.h5"))
            raise SimorcError(f"the case has no {name}. It has: {', '.join(known) or 'no .h5 files'}.")
        return h5py.File(self.dir / name, "r")


def _pick_plot(file, name: str, plot: int | str | None):
    if "plots" not in file:
        plots = [file]
        names = [None]
    else:
        plots = [file["plots"][key] for key in sorted(file["plots"], key=int)]
        names = [group.attrs["plot_name"] for group in plots]
    if plot is None and len(plots) == 1:
        return plots[0]
    if isinstance(plot, int) and 0 <= plot < len(plots):
        return plots[plot]
    if isinstance(plot, str) and names.count(plot) == 1:
        return plots[names.index(plot)]
    if names == [None]:
        raise SimorcError(f"{name}.raw has one plot, so leave out `plot` or use 0.")
    listed = ", ".join(f"{number}: {text}" for number, text in enumerate(names))
    problem = "pick one with `plot=`" if plot is None else f"`plot={plot!r}` doesn't pick one"
    raise SimorcError(f"{name}.raw has {len(plots)} plots, {problem}. They are {listed}.")


# ---- measure


def load_measure(path: Path) -> Callable:
    """The `measure` function of a testbench's measure.py."""
    namespace = {"__name__": "measure", "__file__": str(path)}
    try:
        exec(compile(read_file(path, "measurements of the testbench"), str(path), "exec"), namespace)
    except SimorcError:
        raise
    except Exception as error:
        raise SimorcError(f"{show(path)}: {_describe(error, path)}") from None
    if not callable(namespace.get("measure")):
        raise SimorcError(f"{show(path)}: there is no `measure` function. Add `def measure(case):`.")
    return namespace["measure"]


def _describe(error: Exception, path: Path) -> str:
    """The error in one line, with the last line of measure.py that led to it."""
    lines = [frame.lineno for frame in traceback.extract_tb(error.__traceback__) if frame.filename == str(path)]
    text = str(error) if isinstance(error, SimorcError) else f"{type(error).__name__}: {error}"
    return f"line {lines[-1]}: {text}" if lines else text


def _measure_case(measure: Callable, case: MeasuredCase, path: Path, columns: set[str]) -> tuple[dict, str]:
    """Returns the metrics and, if it failed, the reason."""
    try:
        metrics = measure(case)
    except Exception as error:
        return {}, f"{path.name}: {_describe(error, path)}"
    if not isinstance(metrics, dict):
        return {}, f"{path.name}: `measure` must return a dict, not {type(metrics).__name__}"
    for name, value in metrics.items():
        if not isinstance(name, str) or name in columns:
            return {}, f"{path.name}: a metric can't be called `{name}`, the table already has that column"
        if not isinstance(value, numbers.Real):
            return {}, f"{path.name}: metric `{name}` is {type(value).__name__}, not a number"
    return metrics, ""


def measure_sweep(path: Path, need_measure: bool = True) -> None:
    """Measure every simulated case and write results.csv. Raises SimorcError if a case failed."""
    config, results, cases = sweep_cases(path)
    file = config.path.parent / MEASURE_FILE
    measure = load_measure(file) if need_measure or file.is_file() else None
    fixed = [*FIRST_COLUMNS, *cases[0].parameters, *cases[0].device_values]
    metric_names: dict[str, None] = {}
    rows = []
    for number, case in enumerate(cases, 1):
        folder = case_folder(results, number)
        record = read_record(folder)
        metrics, error = {}, record.get("error", "")
        # The folder may be from an older version of the sweep
        if not record or not _same_files(case, folder):
            record = {}
            error = f"not simulated with the current deck and netlist; use `simorc run {show(path)}`"
        elif not error and measure:
            metrics, error = _measure_case(
                measure, MeasuredCase(folder, case.parameters), file, {*fixed, LAST_COLUMN}
            )
        metric_names.update(dict.fromkeys(metrics))
        rows.append(
            {
                "case": number,
                "status": "failed" if error else "ok",
                "seconds": record.get("seconds", ""),
                **{name: plain(value) for name, value in {**case.parameters, **case.device_values}.items()},
                **{name: plain(value) for name, value in metrics.items()},
                LAST_COLUMN: " ".join(error.split()),
            }
        )

    text = io.StringIO()
    writer = csv.DictWriter(text, [*fixed, *metric_names, LAST_COLUMN], restval="", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    table = results / TABLE_FILE
    try:
        results.mkdir(parents=True, exist_ok=True)
        table.write_bytes(text.getvalue().encode("utf-8", "replace"))
    except OSError as error:
        raise SimorcError(f"{show(table)}: can't write the table: {error.strerror}.") from None

    click.echo(f"wrote {show(table)}")
    if not measure:
        click.echo(f"{show(file)} doesn't exist, so the table has no metrics")
    failed = [row for row in rows if row[LAST_COLUMN]]
    if failed:
        lines = [f"  {show(case_folder(results, row['case']))}: {row[LAST_COLUMN]}" for row in failed]
        raise SimorcError(f"{len(failed)} of {len(rows)} cases failed:\n" + "\n".join(lines))


def _same_files(case, folder: Path) -> bool:
    for name, text in ((DECK_FILE, case.deck), (DUT_FILE, case.netlist)):
        try:
            if (folder / name).read_bytes() != text.encode("utf-8", "surrogateescape"):
                return False
        except OSError:
            return False
    return True


# ---- check


def load_specs(path: Path) -> dict[str, dict[str, dict[str, float]]]:
    """Sweep -> metric -> {"min": number, "max": number}, with at least one of the two."""
    specs: dict = {}
    for sweep, metrics in read_yaml(path, "specs file").items():
        if not isinstance(metrics, dict) or not metrics:
            raise SimorcError(f"{sweep.where}: `{sweep}` must contain lines like `gain_db: {{min: 60}}`.")
        specs[str(sweep)] = {}
        for metric, limits in metrics.items():
            if not isinstance(limits, dict) or not limits:
                raise SimorcError(f"{metric.where}: `{metric}` needs limits, like `{{min: 60}}`.")
            check_keys(limits, ("min", "max"))
            for key, text in limits.items():
                if not isinstance(text, str) or spice_number(text) is None:
                    raise SimorcError(f"{key.where}: `{key}` of `{metric}` must be a number.")
            specs[str(sweep)][str(metric)] = {key: spice_number(text) for key, text in limits.items()}
    if not specs:
        raise SimorcError(f"{show(path)}: there are no specs.")
    return specs


def check_specs(path: Path, sweeps: tuple[str, ...]) -> bool:
    """Check the tables with pytest, one test per case and metric. True if all passed."""
    path = Path(path).absolute()
    specs = load_specs(path)
    for sweep in sweeps:
        if sweep not in specs:
            raise SimorcError(f"{show(path)}: no specs for the sweep `{sweep}`.{suggest(sweep, specs)}")
    specs = {sweep: metrics for sweep, metrics in specs.items() if not sweeps or sweep in sweeps}
    # The circuit's folder may belong to a project with its own pytest settings; ignore them
    folder = str(path.parent)
    options = ["-c", os.devnull, "--rootdir", folder, "--confcutdir", folder, "--noconftest"]
    options += ["-p", "no:cacheprovider", "-q", "-s"]
    inherited = os.environ.pop("PYTEST_ADDOPTS", None)  # could deselect specs, which would then seem to pass
    try:
        return pytest.main([*options, str(path)], plugins=[_SpecPlugin(path, specs)]) == 0
    finally:
        if inherited is not None:
            os.environ["PYTEST_ADDOPTS"] = inherited


class _SpecPlugin:
    """Makes pytest read specs.yaml as a file of tests."""

    def __init__(self, path: Path, specs: dict) -> None:
        self.path = path
        self.specs = specs

    def pytest_collect_file(self, file_path: Path, parent):
        if file_path == self.path:
            return _SpecFile.from_parent(parent, path=file_path, specs=self.specs)


class _SpecFile(pytest.File):
    def __init__(self, *, specs: dict, **kwargs) -> None:
        super().__init__(**kwargs)
        self.specs = specs

    def collect(self):
        for sweep, metrics in self.specs.items():
            results = self.path.parent / "results" / sweep
            rows = _read_table(results / TABLE_FILE)
            for row in rows or [None]:
                label = f"{sweep}-{case_folder(results, int(row['case'])).name}" if row else sweep
                for metric, limits in metrics.items():
                    yield _SpecItem.from_parent(
                        self, name=f"{label}-{metric}", results=results, row=row, metric=metric, limits=limits
                    )


def _read_table(path: Path) -> list[dict[str, str]]:
    try:
        return list(csv.DictReader(io.StringIO(path.read_text("utf-8"))))
    except FileNotFoundError:
        return []


class _SpecItem(pytest.Item):
    """One metric of one case. A problem in `setup` is a pytest error, one in `runtest` a failure."""

    def __init__(self, *, results: Path, row: dict | None, metric: str, limits: dict, **kwargs) -> None:
        super().__init__(**kwargs)
        self.results = results
        self.row = row
        self.metric = metric
        self.limits = limits

    def setup(self) -> None:
        if self.row is None:
            sweep = self.path.parent / "sweeps" / f"{self.results.name}.yaml"
            self._stop(f"no table {show(self.results / TABLE_FILE)}; use `simorc run {show(sweep)}`")
        if self.row["status"] != "ok":
            self._stop(f"the case failed: {self.row[LAST_COLUMN]}{self._parameters()}")
        text = self.row.get(self.metric) or ""
        if not text:
            known = [name for name in self.row if name not in (*FIRST_COLUMNS, LAST_COLUMN)]
            hint = suggest(self.metric, known) if self.metric not in self.row else ""
            self._stop(f"the table has no value for {self.metric}.{hint}{self._parameters()}")
        value = spice_number(text)
        if value is None or not math.isfinite(value):
            self._stop(f"{self.metric} = {text} isn't a finite number{self._parameters()}")
        self.value = value

    def runtest(self) -> None:
        for name, limit in self.limits.items():
            if self.value < limit if name == "min" else self.value > limit:
                self._stop(f"{self.metric} = {plain(self.value)}, {name} is {plain(limit)}{self._parameters()}")

    def _stop(self, message: str) -> None:
        pytest.fail(message, pytrace=False)

    def _parameters(self) -> str:
        names = read_record(case_folder(self.results, int(self.row["case"]))).get("parameters", {})
        text = " ".join(f"{name}={self.row[name]}" for name in names if self.row.get(name))
        return f" ({text})" if text else ""

    def reportinfo(self):
        return self.path, None, self.name
