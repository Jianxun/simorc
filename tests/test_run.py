"""Running a sweep with a fake ngspice: inputs, errors, resume, and the results table."""

import csv
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from click.testing import CliRunner
from conftest import CONFIG, TEMPLATE

from simorc.cli import cli
from simorc.run import _includes, find_error, find_spiceinit

# Does what the deck's `*!` lines say, and notes each simulation in $RUNS
NGSPICE = """\
#!/bin/sh
if [ "$1" = --version ]; then echo "fake $FAKE_VERSION"; exit; fi
grep '^CL' deck.spice >> "$RUNS"
echo "Warning: m=xx on .subckt line will override multiplier m hierarchy!"
sed -n 's/^\\*! //p' deck.spice > commands
. ./commands
rm commands
"""
SWEEP = "testbench: ac\nparameters:\n  cl: [1p, 2p, 3p]\n"
MEASURE = "def measure(case):\n    return {'double': case.params['cl'] * 2}\n"


@pytest.fixture
def sweep(circuit, tmp_path, monkeypatch):
    """A sweep of three cases whose deck writes one file. Call it to add a shell line to the deck."""
    circuit("bin/ngspice", NGSPICE).chmod(0o755)
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    monkeypatch.setenv("RUNS", str(tmp_path / "runs"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MODELS", str(tmp_path / "models"))
    monkeypatch.delenv("SPICE_USERINIT_DIR", raising=False)
    circuit("models/top.lib", '.lib tt\n.lib "top.lib" common\n.endl\n.lib common\n.inc sub/nch.inc\n.endl\n')
    circuit("models/sub/nch.inc", ".param vth=0.4\n")
    circuit("sweeps/s.yaml", SWEEP)
    circuit("tb/ac/measure.py", MEASURE)

    def deck(line="echo 1 > out.txt"):
        template = TEMPLATE.replace("models.lib", '"$MODELS/top.lib"')
        circuit("tb/ac/tb.spice.j2", f"{template}*! {line}\n")

    deck()
    return deck


def simorc(*args):
    return CliRunner().invoke(cli, [str(arg) for arg in args])


def run(*args):
    """Run the sweep. Returns the result and the loads that were simulated."""
    Path("runs").write_text("")
    result = simorc("run", "sweeps/s.yaml", *args)
    return result, sorted(line.split()[-1] for line in Path("runs").read_text().splitlines())


def table(name="s"):
    with open(f"results/{name}/results.csv", newline="") as file:
        return list(csv.DictReader(file))


def column(name):
    return [row[name] for row in table()]


# ---- a run and its table


def test_run_writes_cases_and_table(sweep):
    result, simulated = run()
    assert result.exit_code == 0, result.output
    assert simulated == ["1p", "2p", "3p"]
    names = {path.name for path in Path("results/s/case_001").iterdir()}
    assert names == {"deck.spice", "dut.spice", "sim.log", "case.json", "out.txt"}
    assert list(table()[1]) == [
        "case", "status", "seconds", "w_in", "corner", "cl", "unused",
        "amp.M5.l", "amp.M1.w", "amp.M2.w", "double", "error",
    ]  # fmt: skip
    row = table()[1]
    assert (row["case"], row["status"], row["cl"], row["double"]) == ("2", "ok", "2e-12", "4e-12")
    assert (row["w_in"], row["amp.M1.w"], row["amp.M5.l"]) == ("", "4e-06", "2e-06")  # also the schematic's


def test_run_without_measure(sweep):
    Path("tb/ac/measure.py").unlink()
    result, _ = run()
    assert result.exit_code == 0
    assert "the table has no metrics" in result.output
    assert simorc("measure", "sweeps/s.yaml").exit_code == 1


def test_parameter_named_like_a_column(sweep, circuit):
    circuit("tb/ac/config.yaml", CONFIG.replace("unused:", "status:"))
    assert "a parameter called `status`" in run()[0].output


def test_missing_ngspice(sweep, monkeypatch):
    monkeypatch.setenv("PATH", "/nowhere")
    assert "ngspice not found" in run()[0].output


# ---- failures


@pytest.mark.parametrize(
    "command, reason",
    [
        ("echo 1 > out.txt; echo 'Error: no such vector'", "sim.log:2: Error: no such vector"),
        ("echo 1 > out.txt; exit 3", "ngspice exited with 3"),
        ("true", "the deck wrote no output file"),
        ("touch out.txt", "the deck wrote no output file"),
        ("sleep 20", "stopped after 0.3 s"),
    ],
)
def test_one_failing_case(sweep, command, reason):
    sweep(f"if grep -q '^CL.* 2p' deck.spice; then {command}; else echo 1 > out.txt; fi")
    timeout = ("--timeout", "0.3" if "sleep" in command else "20")
    result, _ = run(*timeout)
    assert result.exit_code == 1
    assert "1 of 3 cases failed:\n  results/s/case_002: " + reason in result.output
    assert column("status") == ["ok", "failed", "ok"]
    assert reason in table()[1]["error"]
    assert Path("results/s/case_002/sim.log").is_file()
    assert run(*timeout)[1] == ["2p"]  # only the failed one again


@pytest.mark.parametrize(
    "line",
    [
        "Error: no such vector v(x)",
        "ERROR: fatal error in ngspice, exit(1)",
        "PPerror: syntax error in line segment",
        "Warning: singular matrix:  check node b",
        " meas tran t1 when v(a)=5 failed!",
        "foo: no such command available in ngspice",
        "x/ac.raw: No such file or directory",
        "Warning from checkvalid: vector nope is not available or has zero length.",
        'doAnalyses: TRAN:  Timestep too small; time = 5e-08, timestep = 1.25e-21: trouble with node "b"',
        "tran simulation(s) aborted",
    ],
)
def test_log_errors(line):
    assert find_error(f"ok\n{line}\n") == f"sim.log:2: {line.strip()}"


@pytest.mark.parametrize(
    "line",
    [
        "Warning: m=xx on .subckt line will override multiplier m hierarchy!",
        "Warning: Dynamic gmin stepping failed",
        "Warning: source stepping failed",
        "Circuit: * an error amplifier",
        'binary raw file "error.raw"',
        "error                                        1",
        "error = 1.000000e+00",
        "error               =  1.00000e-09 targ=  5.1e-09 trig=  4.1e-09",
        "xerror_amp.out                          0.5",
    ],
)
def test_harmless_log_lines(line):
    assert find_error(line) == ""


# ---- inputs


@pytest.mark.parametrize(
    "line, message",
    [
        ('.include "models/top.lib"', "a relative path won't be found"),
        (".lib top.lib tt", "`.lib top.lib`: ngspice runs in a temporary folder"),
        (".lib $NOT_SET/top.lib tt", "the environment variable isn't set"),
        (".include $MODELS/none.inc", "`.include $MODELS/none.inc`: file not found"),
    ],
)
@pytest.mark.parametrize("file", ["tb/ac/tb.spice.j2", "build/amp.spice"])
def test_includes_are_checked_before_simulating(sweep, circuit, file, line, message):
    circuit(file, Path(file).read_text() + line + "\n")
    result, simulated = run()
    assert result.exit_code == 1
    assert file in result.output and message in result.output
    assert simulated == [] and not Path("results").exists()


def test_includes():
    text = (
        '.include a.inc\n  .INC "b c.inc" ; note\n.lib \'d.lib\' tt\n* .include no.inc\n'
        ".lib $X/e.lib ss $ note\n.lib tt\n.endl tt\n.included\n"
    )
    assert [name for _, name in _includes(text)] == ["a.inc", "b c.inc", "d.lib", "$X/e.lib"]
    assert _includes(".lib whole.lib\n") == [(".lib", "whole.lib")]  # without sections, in ngspice's ps mode


def test_sourcepath(sweep, circuit):
    """PDKs list their model folders in .spiceinit, so a bare file name can be right."""
    circuit("home/.spiceinit", "setcs sourcepath = ( $sourcepath $MODELS/sub )\n")
    circuit("build/amp.spice", Path("build/amp.spice").read_text() + ".include nch.inc\n")
    assert run()[0].exit_code == 0


def test_which_spiceinit(sweep, circuit, monkeypatch):
    """As measured with ngspice 47."""
    assert find_spiceinit() is None
    circuit(".spiceinit", "")  # the current folder isn't the one ngspice runs in
    assert find_spiceinit() is None
    circuit("home/spice.rc", "")
    assert find_spiceinit() == Path("home/spice.rc").absolute()
    home = circuit("home/.spiceinit", "")
    monkeypatch.setenv("SPICE_USERINIT_DIR", "user")
    assert find_spiceinit() == home
    assert find_spiceinit() != circuit("user/spice.rc", "")
    assert find_spiceinit() == Path("user/spice.rc").absolute()


# ---- resume


def test_finished_cases_are_skipped(sweep):
    run()
    result, simulated = run()
    assert simulated == []
    assert result.exit_code == 0
    assert "3 of 3 cases are already done" in result.output
    assert column("double") == ["2e-12", "4e-12", "6e-12"]
    assert run("--force")[1] == ["1p", "2p", "3p"]


@pytest.mark.parametrize("change", ["models/sub/nch.inc", "home/.spiceinit", "version", "build/amp.spice"])
def test_changed_input_reruns(sweep, circuit, monkeypatch, change):
    run()
    if change == "version":
        monkeypatch.setenv("FAKE_VERSION", "48")
    else:
        circuit(change, (Path(change).read_text() if Path(change).exists() else "") + "* changed\n")
    assert run()[1] == ["1p", "2p", "3p"]
    assert run()[1] == []


def test_changed_sweep_keeps_finished_cases(sweep, circuit):
    run()
    circuit("sweeps/s.yaml", SWEEP.replace("1p, 2p, 3p", "3p, 1.5p, 1p, 2p"))
    result, simulated = run()
    assert simulated == ["1.5p"]
    assert column("cl") == ["3e-12", "1.5e-12", "1e-12", "2e-12"]
    for folder, cl in {"case_001": "3p", "case_002": "1.5p", "case_004": "2p"}.items():
        assert f"CL out 0 {cl}\n" in Path("results/s", folder, "deck.spice").read_text()
    assert len(list(Path("results/s").iterdir())) == 5


def test_shorter_sweep(sweep, circuit):
    run()
    circuit("sweeps/s.yaml", SWEEP.replace("1p, 2p, 3p", "3p"))
    assert run()[1] == []
    assert column("cl") == ["3e-12"]
    assert simorc("measure", "sweeps/s.yaml").exit_code == 0
    assert column("cl") == ["3e-12"]


def test_unfinished_case_is_simulated_again(sweep):
    run()
    Path("results/s/case_002/case.json").write_text('{"inputs": "')
    assert run()[1] == ["2p"]


def test_stopped_run(sweep, tmp_path):
    """A stopped run leaves no ngspice and no table, keeps finished cases, and can go on."""
    sweep("echo $$ > $RUNS.pid; grep -q '^CL.* 1p' deck.spice || sleep 30; echo 1 > out.txt")
    command = [sys.executable, "-c", "from simorc.cli import cli; cli()", "run", "sweeps/s.yaml", "-j", "1"]
    run_in = {**os.environ, "PYTHONPATH": str(Path(__file__).parent.parent / "src")}
    process = subprocess.Popen(command, env=run_in, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    while not Path("runs").exists() or Path("runs").read_text().count("\n") < 2:
        time.sleep(0.02)
    time.sleep(0.1)
    process.send_signal(signal.SIGTERM)
    output = process.communicate(timeout=10)[0].decode()
    assert process.returncode == 1
    assert "run the same command again" in output
    with pytest.raises(ProcessLookupError):
        os.kill(int(Path("runs.pid").read_text()), 0)
    assert not Path("results/s/results.csv").exists()
    assert [path.name for path in Path("results/s").iterdir()] == ["case_001"]
    assert json.loads(Path("results/s/case_001/case.json").read_text())["error"] == ""


# ---- simorc measure


def test_measure_again(sweep, circuit):
    run()
    circuit("tb/ac/measure.py", MEASURE.replace("double", "twice"))
    Path("runs").write_text("")
    assert simorc("measure", "sweeps/s.yaml").exit_code == 0
    assert column("twice") == ["2e-12", "4e-12", "6e-12"]
    assert Path("runs").read_text() == ""


def test_measure_rejects_cases_of_an_older_sweep(sweep, circuit):
    run()
    circuit("sweeps/s.yaml", SWEEP.replace("2p", "4p"))
    result = simorc("measure", "sweeps/s.yaml")
    assert result.exit_code == 1
    assert "case_002: not simulated with the current deck and netlist" in result.output
    assert column("status") == ["ok", "failed", "ok"]
    assert column("double") == ["2e-12", "", "6e-12"]


@pytest.mark.parametrize(
    "body, reason",
    [
        ("return {'a': 1 / (case.params['cl'] - 2e-12)}", "measure.py: line 2: ZeroDivisionError"),
        ("return {'a': 1 if case.params['cl'] != 2e-12 else '1'}", "metric `a` is str, not a number"),
        ("return {'a': 1 if case.params['cl'] != 2e-12 else 1j}", "metric `a` is complex, not a number"),
        ("return {'a': 1} if case.params['cl'] != 2e-12 else 1", "must return a dict, not int"),
        ("return {'a' if case.params['cl'] != 2e-12 else 'cl': 1}", "a metric can't be called `cl`"),
        ("return {'a': case.params['cl' if case.params['cl'] != 2e-12 else 'CL']}", "Did you mean `cl`?"),
    ],
)
def test_measure_fails_for_one_case(sweep, circuit, body, reason):
    circuit("tb/ac/measure.py", f"def measure(case):\n    {body}\n")
    result, _ = run()
    assert result.exit_code == 1
    assert column("status") == ["ok", "failed", "ok"]
    assert reason in table()[1]["error"]
    assert run()[1] == []  # the simulation itself was fine


@pytest.mark.parametrize("text", ["def measure(case)\n", "import nothing_like_this\n", "x = 1\n"])
def test_broken_measure_file_shows_before_simulating(sweep, circuit, text):
    circuit("tb/ac/measure.py", text)
    result, simulated = run()
    assert result.exit_code == 1
    assert "tb/ac/measure.py: " in result.output
    assert simulated == []


# ---- converting ngspice's files


def test_missing_sim_normalizer_shows_before_simulating(sweep, monkeypatch):
    monkeypatch.setitem(sys.modules, "sim_normalizer", None)
    sweep("echo 1 > ac.raw")
    result, simulated = run()
    assert result.exit_code == 1
    assert "without the `sim_normalizer` package" in result.output
    assert simulated == []


def test_raw_and_op_files_are_converted(sweep, circuit, tmp_path):
    pytest.importorskip("sim_normalizer", reason="sim_normalizer isn't published")
    import numpy as np

    def plot(name, flags, values):
        header = f"Title: t\nPlotname: {name}\nFlags: {flags}\nNo. Variables: 2\nNo. Points: 2\n"
        names = "Variables:\n\t0\tfrequency\tfrequency\n\t1\tv(out)\tvoltage\nBinary:\n"
        return (header + names).encode() + np.array(values).tobytes()

    ac = plot("AC Analysis", "complex", [1, 1j, 2, 2j])
    Path("one.raw").write_bytes(ac)
    Path("two.raw").write_bytes(ac + plot("Other", "real", [1.0, 5.0, 2.0, 6.0]))
    circuit("op.op", "r1:\n    model              = R\n    resistance         = 1000\n")
    sweep(f"cp {tmp_path}/one.raw {tmp_path}/two.raw {tmp_path}/op.op .")
    circuit(
        "tb/ac/measure.py",
        "def measure(case):\n"
        "    return {'f': case.raw('one')['frequency'][1], 'out': abs(case.raw('one')['v(out)'][1]),\n"
        "            'other': case.raw('two', plot='Other')['v(out)'][1], 'r': case.op('op')['r1']['resistance']}\n",
    )
    result, _ = run()
    assert result.exit_code == 0, result.output
    row = table()[0]
    assert [row[name] for name in ("f", "out", "other", "r")] == ["2", "2", "6", "1000"]
    names = {path.name for path in Path("results/s/case_001").iterdir()}
    assert {"one.h5", "two.h5", "op.op.h5"} < names
    assert not names & {"one.raw", "two.raw", "op.op"}

    sweep("echo junk > cut.raw")
    assert "can't convert cut.raw" in run()[0].output
