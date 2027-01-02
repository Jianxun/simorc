"""Overrides in netlist text."""

import pytest

from simorc.config import Entry, SimorcError
from simorc.netlist import apply_overrides

NETLIST = """\
** sch_path: amp.sch
.subckt amp inp inn out vdd vss
*.PININFO inp:I inn:I
XM1  d1 inn tail vss nch w=4u l=0.7u  nf=2
XM2 o1 inp tail vss nch W = 4u L=0.7u\tnf=2 ; W=9u
* M3 is split over lines
xm3 d1 d1 vdd vdd pch
+ w=5u
* a comment in between, w=1u
+ l=0.5u ad='2 * W' nf=4   $ m=7

M4 o1 d1 vdd vdd pch w={wp * 2} l=0.5u m=8
Rz zc o1 600
Cc out zc
+ 2.5p ic=0
V1 a 0 dc 1.65
Rm a b rmod w=1u
.ends
.SUBCKT Other a b
XM1 a b 0 0 nch w=1u l=1u
R1 a b 1k
.ends
"""


def apply(*overrides, text=NETLIST):
    entries = [Entry(label, value, f"c.yaml:{i}") for i, (label, value) in enumerate(overrides, 1)]
    return apply_overrides(text, entries, "amp.spice")


def changed(new, old=NETLIST):
    """The lines that differ."""
    pairs = list(zip(old.split("\n"), new.split("\n"), strict=True))
    return [b for a, b in pairs if a != b]


def fails(*overrides, text=NETLIST):
    with pytest.raises(SimorcError) as error:
        apply(*overrides, text=text)
    return str(error.value)


@pytest.mark.parametrize(
    "label, old, line",
    [
        ("amp.M1.w", "4u", "XM1  d1 inn tail vss nch w=9u l=0.7u  nf=2"),
        ("amp.XM1.w", "4u", "XM1  d1 inn tail vss nch w=9u l=0.7u  nf=2"),
        ("AMP.m1.W", "4u", "XM1  d1 inn tail vss nch w=9u l=0.7u  nf=2"),
        ("amp.M2.w", "4u", "XM2 o1 inp tail vss nch W = 9u L=0.7u\tnf=2 ; W=9u"),
        ("amp.M3.w", "5u", "+ w=9u"),
        ("amp.M3.l", "0.5u", "+ l=9u ad='2 * W' nf=4   $ m=7"),
        ("amp.M3.ad", "'2 * W'", "+ l=0.5u ad=9u nf=4   $ m=7"),
        ("amp.M4.w", "{wp * 2}", "M4 o1 d1 vdd vdd pch w=9u l=0.5u m=8"),
        ("amp.M4.m", "8", "M4 o1 d1 vdd vdd pch w={wp * 2} l=0.5u m=9u"),
        ("amp.Rz.value", "600", "Rz zc o1 9u"),
        ("amp.Cc.value", "2.5p", "+ 9u ic=0"),
        ("other.M1.w", "1u", "XM1 a b 0 0 nch w=9u l=1u"),
        ("other.R1.value", "1k", "R1 a b 9u"),
    ],
)
def test_replaces_one_value_and_nothing_else(label, old, line):
    new, values = apply((label, "9u"))
    assert changed(new) == [line]
    assert values == {label: "9u"}

    same, values = apply((label, ""))  # skipped: reports the schematic's value
    assert same == NETLIST
    assert values == {label: old}


def test_left_out_m_is_added_before_the_comment():
    new, values = apply(("amp.M3.m", "3"))
    assert changed(new) == ["+ l=0.5u ad='2 * W' nf=4 m=3   $ m=7"]
    assert values == {"amp.M3.m": "3"}
    assert apply(("amp.M3.m", "")) == (NETLIST, {"amp.M3.m": "1"})


def test_several_overrides_on_one_line():
    new, _ = apply(("amp.M1.nf", "10"), ("amp.M1.w", "12.5u"), ("amp.M1.m", "2"), ("amp.M1.l", "1u"))
    assert changed(new) == ["XM1  d1 inn tail vss nch w=12.5u l=1u  nf=10 m=2"]


def test_other_bytes_are_kept():
    text = ".subckt a\r\nM1 1 2 3 4 n w=1u  \r\n* \udcff \x0c \u2028\r\n.ends"
    assert apply(("a.M1.w", "2u"), text=text)[0] == text.replace("1u", "2u")
    assert apply(("a.M1.m", "2"), text=text)[0] == text.replace("1u", "1u m=2")


def test_nested_subckt_keeps_its_devices():
    text = ".subckt a\n.subckt b\nM1 1 2 3 4 n w=1u\n.ends b\nM1 1 2 3 4 n w=2u\n.ends a\n"
    assert changed(apply(("a.M1.w", "3u"), text=text)[0], text) == ["M1 1 2 3 4 n w=3u"]
    assert apply(("b.M1.w", ""), text=text)[1] == {"b.M1.w": "1u"}


def test_unknown_cell():
    message = fails(("amq.M1.w", "1u"))
    assert message == "c.yaml:1: amp.spice has no `.subckt amq`. Did you mean `amp`?"


def test_cell_commented_out_by_xschem():
    message = fails(("amp.M1.w", "1u"), text="**.subckt amp a b\nXM1 a b 0 0 n w=1u\n**.ends\n")
    assert "commented out" in message and "top level as a .subckt" in message


def test_cell_defined_twice():
    assert "2 times in amp.spice (lines 1, 3)" in fails(
        ("a.M1.w", "1u"), text=".subckt a\n.ends\n.SUBCKT A\n.ends\n"
    )


@pytest.mark.parametrize("value", ["1u", ""])
def test_missing_device_even_if_skipped(value):
    message = fails(("amp.M9.w", value))
    assert "c.yaml:1: no device M9 or XM9 in `.subckt amp` of amp.spice." in message


def test_ambiguous_device():
    message = fails(("a.M1.w", "1u"), text=".subckt a\nM1 1 2 3 4 n w=1u\nxm1 1 2 3 4 n w=1u\n.ends\n")
    assert "ambiguous" in message and "M1 (line 2) and xm1 (line 3)" in message


def test_two_names_for_one_device():
    message = fails(("amp.M1.w", "1u"), ("amp.XM1.w", "1u"))
    assert "`amp.XM1.w` and `amp.M1.w` (c.yaml:1) are the same device, XM1 at amp.spice:4" in message


def test_missing_value_name():
    message = fails(("amp.M1.wf", "1u"))
    assert "`amp.M1.wf`: XM1 at amp.spice:4 has no `wf=`. Did you mean" in message


def test_value_name_written_twice():
    assert "sets `w` 2 times" in fails(("a.M1.w", "1u"), text=".subckt a\nM1 1 2 3 4 n w=1u W=2u\n.ends\n")


@pytest.mark.parametrize("label, found", [("amp.V1.value", "dc"), ("amp.Rm.value", "rmod")])
def test_no_plain_value(label, found):
    assert f"no plain value after its two nodes (found `{found}`)" in fails((label, "1"))


def test_value_is_only_for_two_terminal_devices():
    assert "XM1 at amp.spice:4 has no `value=`" in fails(("amp.M1.value", "1"))


PARENTHESES = """\
.subckt amp a b
M1 (d g s b) nch (w=1u l=2u)
R1 (a b) 1k
M2 d g s b nch w=2*(x+1) l=1u m=(2)
R2 a b 2*(x+1)
.ends
"""


@pytest.mark.parametrize(
    "label, line",
    [
        ("amp.M1.l", "M1 (d g s b) nch (w=1u l=9u)"),
        ("amp.M1.w", "M1 (d g s b) nch (w=9u l=2u)"),
        ("amp.M1.m", "M1 (d g s b) nch (w=1u l=2u) m=9u"),
        ("amp.R1.value", "R1 (a b) 9u"),
        ("amp.M2.l", "M2 d g s b nch w=2*(x+1) l=9u m=(2)"),
    ],
)
def test_parentheses_are_kept(label, line):
    new, _ = apply((label, "9u"), text=PARENTHESES)
    assert changed(new, PARENTHESES) == [line]


@pytest.mark.parametrize("label", ["amp.M2.w", "amp.M2.m", "amp.R2.value"])
def test_formula_without_quotes_is_an_error(label):
    with pytest.raises(SimorcError, match="M2|R2"):
        apply((label, "9u"), text=PARENTHESES)
