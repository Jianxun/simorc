# simorc

Runs one SPICE testbench over a grid of parameters, measures each case, and checks the results against targets.

**Status:** early. Reading the config files, changing device values and `simorc render` work. Running sweeps, measuring and checking are next ([#5](https://github.com/Jianxun/simorc/issues/5)). They will use the `sim_normalizer` package, which isn't published yet.

## Install

Needs Python 3.10 or newer.

```bash
python3 -m venv venv && venv/bin/python -m pip install -e ".[dev]"
```

## Try it

```bash
venv/bin/simorc render example/rc/tb/ac -p r=10k
```

This writes `deck.spice` and `dut.spice` to `example/rc/results/render/ac/`. `dut.spice` is a copy of the circuit's netlist with R1 changed to 10k. To simulate it:

```bash
cd example/rc/results/render/ac && ngspice -b deck.spice
```

## Files

```text
<circuit>/
  tb/<name>/config.yaml      parameters, device values, paths
  tb/<name>/tb.spice.j2      stimulus and analysis
  tb/shared.yaml             optional, included by several testbenches
  sweeps/<name>.yaml         testbench and values
  results/                   generated, not committed
```

[docs/config.md](docs/config.md) explains each file. [example/rc](example/rc) is a small complete circuit.

## Test

```bash
venv/bin/python -m pytest -q tests
```
