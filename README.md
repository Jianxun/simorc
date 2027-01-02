# simorc

Runs one SPICE testbench over a grid of parameters, measures each case, and checks the results against targets.

**Status:** early. All commands work, but reading ngspice's output needs the `sim_normalizer` package, which isn't published yet.

## Install

Needs Linux or macOS, Python 3.10 or newer, and ngspice.

```bash
python3 -m venv venv && venv/bin/python -m pip install -e .
source venv/bin/activate
```

`sim_normalizer` converts ngspice's `.raw` and `.op` files. Until it is published, put its `src` folder on `PYTHONPATH`. Without it you can use `simorc render` and decks that write other files.

## Try it

[example/rc](example/rc) sweeps the R and C of a low-pass filter and compares its cutoff frequency with 1/(2πRC):

```bash
cd example/rc
simorc run sweeps/rc_values.yaml     # 9 simulations, then results/rc_values/results.csv
simorc check specs.yaml              # 18 tests
```

Run `run` again and it skips the finished simulations.

## From a netlist to a checked sweep

1. **Netlist.** Export your circuit as a `.subckt`, for example to `build/amp.spice`.
2. **Testbench.** In `tb/ac/config.yaml`, give the netlist, the parameters and the device values they set:

   ```yaml
   template: tb.spice.j2
   dut: ../../build/amp.spice
   parameters:
     corner: tt
     cl: 5p
     w_in:                      # empty: the schematic's value
   overrides:
     amp: {M1.w: w_in, M2.w: w_in}
   ```

   `tb/ac/tb.spice.j2` is the deck, with `{{ name }}` where a value goes:

   ```spice
   * AC response
   .lib "$PDK_ROOT/models.lib" {{ corner }}
   .include {{ dut }}
   Vdd vdd 0 1.8
   Vin in 0 0.9 AC 1
   Xdut in out vdd 0 amp
   CL out 0 {{ cl }}
   .control
   ac dec 10 1 1g
   write ac.raw
   .endc
   .end
   ```

   `simorc render tb/ac -p cl=10p` writes one case without simulating it, so you can look at it.
3. **Measurements.** `tb/ac/measure.py` turns waveforms into numbers:

   ```python
   import numpy as np

   def measure(case):
       return {"gain_db": 20 * np.log10(abs(case.raw("ac")["v(out)"][0]))}
   ```
4. **Sweep.** `sweeps/corners.yaml` lists the values. All combinations are simulated:

   ```yaml
   testbench: ac
   parameters:
     corner: [tt, ss, ff]
     cl: [5p, 10p]
   ```
5. **Specs.** `specs.yaml` has the targets for each sweep:

   ```yaml
   corners:
     gain_db: {min: 40}
   ```
6. **Run and check.**

   ```bash
   simorc run sweeps/corners.yaml
   simorc check specs.yaml
   ```

Before running cases in parallel, put `set num_threads=1` in your [.spiceinit](docs/running.md#spiceinit).

## Files

```text
<circuit>/
  tb/<name>/config.yaml      parameters, device values, paths
  tb/<name>/tb.spice.j2      stimulus and analysis
  tb/shared.yaml             optional, included by several testbenches
  tb/<name>/measure.py       waveforms in, named numbers out
  sweeps/<name>.yaml         testbench and values
  specs.yaml                 targets
  results/                   generated, not committed
```

- [docs/config.md](docs/config.md): config files, templates, overrides and sweeps.
- [docs/running.md](docs/running.md): running, what fails a case, measuring and specs.

## Test

```bash
venv/bin/python -m pytest -q tests
```
