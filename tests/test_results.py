"""Numbers, waveforms for measure.py, and checking specs."""

import os
from pathlib import Path

import h5py
import numpy as np
import pytest
from click.testing import CliRunner

from simorc.cli import cli
from simorc.config import SimorcError
from simorc.results import MeasuredCase, plain, spice_number

# ---- numbers


@pytest.mark.parametrize(
    "text, number",
    [
        ("5p", 5e-12), ("0.7u", 0.7e-6), ("10MEG", 1e7), ("1M", 1e-3), ("1mil", 25.4e-6), ("2.5k", 2500),
        ("1e3", 1000), ("-1e-3", -1e-3), ("1e3k", 1e6), ("5pF", 5e-12), ("10V", 10), (".5", 0.5), ("27", 27),
        ("tt", None), ("", None), ("3v3", None), ("2*w", None),
    ],
)  # fmt: skip
def test_spice_number(text, number):
    assert spice_number(text) == number


def test_plain():
    cells = ["5p", "1k", "tt", "", np.float64(1) / 3, 3, float("nan")]
    assert [plain(cell) for cell in cells] == ["5e-12", "1000", "tt", "", "0.3333333333333333", "3", "nan"]


# ---- waveforms, in the layout that sim_normalizer writes


def write_plot(group, names, matrix, **attributes):
    group.create_dataset("vectors", data=matrix)
    group.create_dataset("vector_names", data=np.asarray(names, dtype="S"))
    group.attrs.update(attributes)


@pytest.fixture
def case(tmp_path):
    ac = np.array([[1, 1j], [2, 2j]])
    with h5py.File(tmp_path / "ac.h5", "w") as file:
        write_plot(file, ["frequency", "v(out)"], ac)
    with h5py.File(tmp_path / "all.h5", "w") as file:
        for number, name in enumerate(["AC Analysis", "Transient", "Transient"]):
            write_plot(file.create_group(f"plots/{number}"), ["time", "v(out)"], ac.real + number, plot_name=name)
    with h5py.File(tmp_path / "op.op.h5", "w") as file:
        file["devices/m.xdut.xm1/gm"] = 1e-3
        file["elements/resistor/r1/i"] = 2.0
    return MeasuredCase(tmp_path, {"cl": "5p", "corner": "tt"})


def test_case(case, tmp_path):
    assert dict(case.params) == {"cl": 5e-12, "corner": "tt"}
    assert case.dir == tmp_path
    ac = case.raw("ac")
    assert list(ac) == ["frequency", "v(out)"]
    assert ac["frequency"].dtype == float and ac["frequency"].tolist() == [1, 2]
    assert ac["v(out)"].tolist() == [1j, 2j]
    assert case.raw("all", plot="AC Analysis")["time"].tolist() == [1, 2]
    assert case.raw("all", plot=2)["time"].tolist() == [3, 4]
    assert case.op("op") == {"m.xdut.xm1": {"gm": 1e-3}, "r1": {"i": 2.0}}


@pytest.mark.parametrize(
    "action, message",
    [
        (lambda case: case.raw("ac")["v(ou)"], "no `v(ou)`. Did you mean `v(out)`?"),
        (lambda case: case.raw("acc"), "the case has no acc.h5. It has: ac.h5, all.h5, op.op.h5."),
        (lambda case: case.raw("ac", plot=1), "ac.raw has one plot"),
        (lambda case: case.raw("all"), "all.raw has 3 plots, pick one with `plot=`"),
        (lambda case: case.raw("all", plot=3), "`plot=3` doesn't pick one"),
        (lambda case: case.raw("all", plot="Transient"), "0: AC Analysis, 1: Transient, 2: Transient"),
        (lambda case: case.op("op")["r1"]["gm"], "no `gm`"),
    ],
)
def test_case_mistakes(case, action, message):
    with pytest.raises(SimorcError) as error:
        action(case)
    assert message in str(error.value)


# ---- specs

TABLE = "case,status,seconds,cl,gain_db,pm_deg,error\n"


def check(circuit, specs, rows, *args):
    if rows:
        circuit("results/s/results.csv", TABLE + rows)
        circuit("results/s/case_002/case.json", '{"parameters": {"cl": "2p"}}')
    circuit("specs.yaml", specs)
    return CliRunner().invoke(cli, ["check", "specs.yaml", *args])


GOOD = "1,ok,1,1e-12,62,70,\n"
SPECS = "s:\n  gain_db: {min: 60}\n  pm_deg: {min: 60, max: 90}\n"


def test_specs_met(circuit):
    circuit("pytest.ini", "[pytest]\naddopts = --no-such-option\n")  # the project's own settings don't matter
    result = check(circuit, SPECS, GOOD + "2,ok,1,2e-12,60,90,\n")
    assert result.exit_code == 0, result.output
    assert "4 passed" in result.output


@pytest.mark.parametrize(
    "row, count, message",
    [
        ("2,ok,1,2e-12,59.5,70,", "1 failed, 3 passed", "gain_db = 59.5, min is 60 (cl=2e-12)"),
        ("2,ok,1,2e-12,62,91,", "1 failed, 3 passed", "pm_deg = 91, max is 90 (cl=2e-12)"),
        ("2,ok,1,2e-12,nan,70,", "3 passed, 1 error", "gain_db = nan isn't a finite number (cl=2e-12)"),
        ("2,ok,1,2e-12,inf,70,", "3 passed, 1 error", "gain_db = inf isn't a finite number"),
        ("2,ok,1,2e-12,,70,", "3 passed, 1 error", "the table has no value for gain_db. (cl=2e-12)"),
        ("2,failed,1,2e-12,,,singular", "2 passed, 2 errors", "the case failed: singular (cl=2e-12)"),
    ],
)
def test_missed_spec_or_broken_simulation(circuit, row, count, message):
    result = check(circuit, SPECS, GOOD + row + "\n")
    assert result.exit_code == 1
    assert count in result.output
    assert message in result.output


def test_inherited_pytest_options_dont_skip_specs(circuit, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k gain")
    result = check(circuit, SPECS, "1,ok,1,1e-12,62,10,\n")
    assert result.exit_code == 1
    assert "1 failed, 1 passed" in result.output
    assert os.environ["PYTEST_ADDOPTS"] == "-k gain"


def test_missing_table_and_metric(circuit):
    result = check(circuit, SPECS, "")
    assert "2 errors" in result.output
    assert "no table results/s/results.csv; use `simorc run sweeps/s.yaml`" in result.output
    result = check(circuit, "s:\n  gain: {min: 60}\n", GOOD)
    assert "1 error" in result.output
    assert "no value for gain. Did you mean `gain_db`?" in result.output


def test_check_named_sweeps(circuit):
    specs = SPECS + "other:\n  gain_db: {min: 1}\n"
    assert check(circuit, specs, GOOD, "s").exit_code == 0
    assert check(circuit, specs, GOOD).exit_code == 1
    assert "no specs for the sweep `t`" in check(circuit, specs, GOOD, "t").output


@pytest.mark.parametrize(
    "specs, message",
    [
        ("", "there are no specs"),
        ("s:\n", "specs.yaml:1: `s` must contain"),
        ("s:\n  gain_db: 60\n", "specs.yaml:2: `gain_db` needs limits"),
        ("s:\n  gain_db: {mim: 60}\n", "unknown key `mim`"),
        ("s:\n  gain_db: {min: high}\n", "`min` of `gain_db` must be a number"),
    ],
)
def test_specs_mistakes(circuit, specs, message):
    result = check(circuit, specs, GOOD)
    assert result.exit_code == 1
    assert message in result.output
    assert Path("results/s/results.csv").is_file()
