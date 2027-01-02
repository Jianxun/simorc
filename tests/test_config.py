"""YAML reading, includes and name checks."""

from pathlib import Path

import pytest
from conftest import CONFIG, SHARED

from simorc.config import SimorcError, load_config, read_yaml


def fails(folder="tb/ac"):
    with pytest.raises(SimorcError) as error:
        load_config(Path(folder))
    return str(error.value)


def values(config):
    return {entry.label: entry.value for entry in config.overrides}


def test_loads_and_merges(circuit):
    config = load_config(Path("tb/ac"))
    assert config.parameters == {"w_in": "", "corner": "tt", "cl": "5p", "unused": "1"}
    assert values(config) == {"amp.M5.l": "2u", "amp.M1.w": "w_in", "amp.M2.w": "w_in"}
    assert config.template.is_file() and config.dut.is_file()
    assert config.forced == []


def test_scalars_stay_text(circuit):
    circuit("a.yaml", "a: 1e3\nb: 010\nc: yes\nd: 1.0\ne: [0x10, null]\nf:\ng: 1:30\n")
    assert read_yaml(Path("a.yaml"), "file") == {
        "a": "1e3", "b": "010", "c": "yes", "d": "1.0", "e": ["0x10", "null"], "f": "", "g": "1:30"
    }  # fmt: skip


@pytest.mark.parametrize(
    "old, new, message",
    [
        ("  cl: 5p", "  cl: 5p\n  cl: 5p", "tb/ac/config.yaml:7: `cl` is already set at tb/ac/config.yaml:6"),
        ("  cl: 5p", "  cl: 5p\n  cl!: 6p", "config.yaml:7: `cl` is already set at tb/ac/config.yaml:6"),
        ("M2.w", "m1.W", "config.yaml:11: `amp.m1.W` is already set at tb/ac/config.yaml:10 as `amp.M1.w`"),
        ("template:", "templat:", "config.yaml:2: unknown key `templat`. Allowed here: include, template"),
        ("template: tb.spice.j2\n", "", "`template` is missing"),
        ("dut: ../../build/amp.spice\n", "", "`dut` is missing"),
        ("  cl: 5p", "  cl: [5p, 6p]", "config.yaml:6: `cl` must be a single value"),
        ("  cl: 5p", "  dut: 5p", "config.yaml:6: a parameter can't be called `dut`"),
        ("  cl: 5p", "  None: 5p", "a parameter can't be called `None`"),
        ("  cl: 5p", "  c-l: 5p", "`c-l` can't be a parameter name"),
        ("M2.w: w_in", "M2.w: w_im", "`amp.M2.w` uses `w_im`, which isn't a parameter. Did you mean `w_in`?"),
        ("M2.w: w_in", "M2.w: 2*3u", "neither a number nor a parameter name"),
        ("M2.w: w_in", "M2.w:", "`amp.M2.w` has no value"),
        ("M2.w: w_in", "M2: 3u", "config.yaml:11: `M2` isn't a device value"),
        ("M2.w: w_in", "X1.M2.w: 3u", "`X1.M2.w` isn't a device value"),
        ("  amp:", "  amp!:", "`!` goes on a device value"),
        ("  amp:", "  AMP:\n    M5.l: 2u\n  amp:", "`amp` is already set at tb/ac/config.yaml:9 as `AMP`"),
        ("../shared.yaml", "../share.yaml", "tb/share.yaml: file included at tb/ac/config.yaml:1 not found"),
        # forcing
        ("  cl: 5p", "  cl!: 5p", "config.yaml:6: `cl!` forces nothing"),
        ("M2.w: w_in", "M2.w!: 3u", "`amp.M2.w!` forces nothing"),
        ("M2.w: w_in", "M5.l: 3u", "`M5.l!:` in tb/ac/config.yaml"),
    ],
)
def test_mistakes_in_config(circuit, old, new, message):
    assert old in CONFIG
    circuit("tb/ac/config.yaml", CONFIG.replace(old, new, 1))
    assert message in fails()


@pytest.mark.parametrize(
    "text, message",
    [
        ("parameters:\n  cl!: 6p\n", "tb/shared.yaml:2: `cl!` is in an included file"),
        ("include: a.yaml\n", "tb/shared.yaml:1: an included file can't set `include`"),
        ("dut: a.spice\n", "can't set `dut`. Move it to tb/ac/config.yaml"),
        ("parameter:\n  cl: 5p\n", "tb/shared.yaml:1: unknown key `parameter`"),
        ("- a\n", "tb/shared.yaml: expected `key: value` lines"),
        ("parameters: 3\n", "`parameters` must contain"),
        ("parameters:\n  a: b: c\n", "tb/shared.yaml:2: not valid YAML"),
    ],
)
def test_mistakes_in_included_file(circuit, text, message):
    circuit("tb/shared.yaml", text)
    assert message in fails()


def test_include_conflict_names_both_files_and_values(circuit):
    circuit("tb/shared.yaml", SHARED.replace("w_in:", "w_in:\n  cl: 10p"))
    assert fails() == (
        "`cl` has two values: `10p` at tb/shared.yaml:3 and `5p` at tb/ac/config.yaml:6. "
        "Remove one, or write `cl!:` in tb/ac/config.yaml to force a value."
    )


def test_same_value_twice_is_fine(circuit):
    circuit("tb/shared.yaml", SHARED.replace("w_in:", "w_in:\n  cl: 5p").replace("M5.l", "m1.W: w_in\n    M5.l"))
    config = load_config(Path("tb/ac"))
    assert config.parameters["cl"] == "5p"
    assert values(config)["amp.M1.w"] == "w_in"


def test_force_replaces_included_values(circuit):
    circuit("tb/other.yaml", "parameters:\n  cl: 10p\n")
    circuit("tb/shared.yaml", SHARED.replace("w_in:", "w_in:\n  cl: 20p"))
    text = CONFIG.replace("../shared.yaml", "[../shared.yaml, ../other.yaml]")
    assert "two values: `20p`" in _after(circuit, text)  # the two included files disagree

    circuit("tb/ac/config.yaml", text.replace("cl:", "cl!:").replace("M2.w: w_in", "m5.L!: 1u"))
    config = load_config(Path("tb/ac"))
    assert config.parameters["cl"] == "5p"
    assert values(config) == {"amp.m5.L": "1u", "amp.M1.w": "w_in"}
    assert [(entry.label, [old.value for old in replaced]) for entry, replaced in config.forced] == [
        ("cl", ["20p", "10p"]),
        ("amp.m5.L", ["2u"]),
    ]


def _after(circuit, config_text):
    circuit("tb/ac/config.yaml", config_text)
    return fails()


def test_missing_config(circuit):
    assert fails("tb/dc") == "tb/dc/config.yaml: testbench config not found."
