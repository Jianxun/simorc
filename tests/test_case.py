"""Templates, sweeps, rendering and the command line."""

from pathlib import Path

import pytest
from click.testing import CliRunner
from conftest import CONFIG, NETLIST, SHARED, TEMPLATE

from simorc.case import load_sweep, render_case
from simorc.cli import cli
from simorc.config import SimorcError, load_config


def render(**values):
    return render_case(load_config(Path("tb/ac")), values)


def fails(action, *args, **kwargs):
    with pytest.raises(SimorcError) as error:
        action(*args, **kwargs)
    return str(error.value)


def run(*args):
    return CliRunner().invoke(cli, ["render", "tb/ac", *args])


# ---- template


def test_render(circuit):
    case = render(w_in="6u")
    assert case.deck == "* \n.lib models.lib tt\n.include dut.spice\nCL out 0 5p\n.end\n"
    assert case.netlist == NETLIST.replace("w=4u", "w=6u").replace("l=1u", "l=2u")
    assert case.device_values == {"amp.M5.l": "2u", "amp.M1.w": "6u", "amp.M2.w": "6u"}


def test_empty_parameter_keeps_the_schematic_value(circuit):
    assert render().device_values["amp.M1.w"] == "4u"


@pytest.mark.parametrize(
    "line, message",
    [
        ("{% if cl %}x{% endif %}", "tb/ac/tb.spice.j2:6: `{% %}` blocks aren't allowed"),
        ("{% raw %}x{% endraw %}", "`{% %}` blocks aren't allowed"),
        ("{{ cload }}", "tb.spice.j2:6: `cload` isn't a parameter in tb/ac/config.yaml"),
        ("{{ CL }}", "Did you mean `cl`?"),
        ("{{ range }}", "`range` isn't a parameter"),
        ("{{ cl*2 }}", "`{{ cl*2 }}` isn't a plain name"),
        ("{{ cl|upper }}", "isn't a plain name"),
        ("{{ }}", "isn't a plain name"),
        ("{{ cl", "tb/ac/tb.spice.j2:"),
        ("{{ w_in }}", "tb/ac/tb.spice.j2:6: `w_in` is empty. Give it a value in tb/ac/config.yaml"),
    ],
)
def test_template_mistakes(circuit, line, message):
    circuit("tb/ac/tb.spice.j2", TEMPLATE + line)
    assert message in fails(render)


def test_overrides_need_dut_in_the_template(circuit):
    circuit("tb/ac/tb.spice.j2", TEMPLATE.replace("{{ dut }}", "../../build/amp.spice"))
    assert "would have no effect" in fails(render)


def test_override_needs_a_number(circuit):
    assert "`amp.M1.w` needs a number, but parameter `w_in` is `wide`" in fails(render, w_in="wide")


def test_missing_files(circuit):
    Path("build/amp.spice").unlink()
    assert fails(render) == "build/amp.spice: netlist (`dut` in tb/ac/config.yaml) not found."
    Path("tb/ac/tb.spice.j2").unlink()
    assert "tb/ac/tb.spice.j2: template of tb/ac/config.yaml not found" in fails(render)


# ---- sweep


def sweep(circuit, parameters, testbench="ac"):
    return load_sweep(circuit("sweeps/s.yaml", f"testbench: {testbench}\nparameters:\n{parameters}"))


def test_sweep_order(circuit):
    config, cases = sweep(circuit, "  corner: [tt, ss]\n  w_in: 3u\n  cl: [5p, 10p]\n")
    assert [" ".join(case.values()) for case in cases] == ["tt 3u 5p", "tt 3u 10p", "ss 3u 5p", "ss 3u 10p"]
    assert render_case(config, cases[3]).parameters == {
        "w_in": "3u", "corner": "ss", "cl": "10p", "unused": "1"
    }  # fmt: skip


def test_sweep_replaces_forced_value(circuit):
    circuit("tb/shared.yaml", SHARED.replace("w_in:", "w_in:\n  cl: 20p"))
    circuit("tb/ac/config.yaml", CONFIG.replace("cl:", "cl!:"))
    config, cases = sweep(circuit, "  cl: 1p\n")
    assert "CL out 0 1p" in render_case(config, cases[0]).deck


@pytest.mark.parametrize(
    "parameters, message",
    [
        ("  cll: [1p]\n", "sweeps/s.yaml:3: `cll` isn't a parameter in tb/ac/config.yaml. Did you mean `cl`?"),
        ("  CL: [1p]\n", "Did you mean `cl`?"),
        ("  unused: [1, 2]\n", "sweeps/s.yaml:3: changing `unused` would do nothing"),
        ("  cl: []\n", "`cl` needs a value"),
        ("  cl:\n", "`cl` needs a value"),
        ("  cl: [[1p]]\n", "`cl` needs a value"),
        ("  cl: 1p\n  cl: 2p\n", "`cl` is already set"),
        ("  cl: 1p\nrepeat: 2\n", "unknown key `repeat`"),
    ],
)
def test_sweep_mistakes(circuit, parameters, message):
    assert message in fails(sweep, circuit, parameters)


def test_sweep_testbench(circuit):
    assert "s.yaml:1: no testbench `acc`" in fails(sweep, circuit, "", testbench="acc")
    assert "`testbench` is missing" in fails(sweep, circuit, "", testbench="")


# ---- simorc render


def test_command_writes_one_case(circuit):
    result = run("-p", "w_in=6u", "-o", "out")
    assert result.exit_code == 0, result.output
    assert result.output == "wrote out/deck.spice\nwrote out/dut.spice\n"
    assert Path("out/dut.spice").read_text().count("w=6u") == 2
    assert Path("build/amp.spice").read_text() == NETLIST

    assert run().exit_code == 0
    assert Path("results/render/ac/deck.spice").is_file()


def test_command_lists_forced_values(circuit):
    circuit("tb/ac/config.yaml", CONFIG.replace("M2.w: w_in", "M5.l!: 1u"))
    assert (
        "forced amp.M5.l = `1u` (tb/ac/config.yaml:11), replacing `2u` (tb/shared.yaml:5)" in run().output
    )


@pytest.mark.parametrize(
    "args, message",
    [
        (["-p", "cll=1p"], "-p: `cll` isn't a parameter"),
        (["-p", "unused=1"], "changing `unused` would do nothing"),
        (["-p", "cl"], "write it as name=value"),
        (["-p", "cl=1p", "-p", "cl=2p"], "`cl` is given twice"),
    ],
)
def test_command_mistakes(circuit, args, message):
    result = run(*args)
    assert result.exit_code == 1
    assert message in result.output
    assert not Path("results").exists()


def test_command_never_overwrites_an_input(circuit):
    circuit("build/dut.spice", NETLIST)
    circuit("tb/ac/config.yaml", CONFIG.replace("amp.spice", "dut.spice"))
    assert "would be overwritten" in run("-o", "build").output
    assert Path("build/dut.spice").read_text() == NETLIST


@pytest.mark.parametrize("name", ["ac", "tran"])
def test_example_renders(name, tmp_path):
    folder = Path(__file__).parent.parent / "example/rc"
    result = CliRunner().invoke(cli, ["render", str(folder / "tb" / name), "-p", "r=10k", "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "R1 vin vout 10k\nC1 vout gnd 1n\n" in (tmp_path / "dut.spice").read_text()
    assert len(load_sweep(folder / "sweeps/rc_values.yaml")[1]) == 9
