import pytest

NETLIST = """\
.subckt amp inp inn out vdd vss
XM1 d1 inn tail vss nch w=4u l=0.7u
XM2 out inp tail vss nch w=4u l=0.7u
XM5 tail ib vss vss nch w=5u l=1u
.ends
"""
TEMPLATE = "* {# note #}\n.lib models.lib {{ corner }}\n.include {{ dut }}\nCL out 0 {{cl}}\n.end\n"
CONFIG = """\
include: ../shared.yaml
template: tb.spice.j2
dut: ../../build/amp.spice
parameters:
  corner: tt
  cl: 5p
  unused: 1
overrides:
  amp:
    M1.w: w_in
    M2.w: w_in
"""
SHARED = """\
parameters:
  w_in:
overrides:
  amp:
    M5.l: 2u
"""


@pytest.fixture
def circuit(tmp_path, monkeypatch):
    """A small circuit folder, which is also the current folder. Call it to write a file."""
    monkeypatch.chdir(tmp_path)

    def write(name, text):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    write("build/amp.spice", NETLIST)
    write("tb/ac/tb.spice.j2", TEMPLATE)
    write("tb/ac/config.yaml", CONFIG)
    write("tb/shared.yaml", SHARED)
    return write
