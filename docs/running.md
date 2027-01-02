# Running, measuring and checking

## `simorc run`

```bash
simorc run sweeps/corners.yaml            # 4 cases at once
simorc run sweeps/corners.yaml -j 8 --timeout 600
simorc run sweeps/corners.yaml --force    # also simulate finished cases again
```

Simulates every case, measures it, and writes the table `results/corners/results.csv`. A failed case doesn't stop the others. All failures are listed at the end, and the command then exits with 1. `--timeout` is the limit for one simulation in seconds, 3600 by default.

Each case has its own folder:

```text
results/corners/case_001/
  deck.spice   dut.spice     what was simulated
  sim.log                    everything ngspice printed
  ac.h5        op.op.h5      converted from ac.raw and op.op
  case.json                  parameters, device values, seconds, error
```

ngspice runs in a temporary folder (set `TMPDIR` to choose where), and the files are copied afterwards. So a relative path in `.include` or `.lib` doesn't work in the deck or the netlist, unless it is found through `sourcepath` in `.spiceinit`. simorc reports such a path before it simulates anything.

### Cases that are already done

Running the same command again skips every case that succeeded with the same inputs, also after Ctrl-C. The inputs are:

- the deck and the netlist
- every file they reach through `.include` and `.lib`, in all sections of a library, because ngspice opens those too
- the `.spiceinit` in use
- the ngspice version

Other files aren't tracked, such as a compiled `.osdi` model or a file the deck loads in `.control`. Use `--force` after changing one.

If you change the sweep, finished cases keep their results, even if their number changes. The table contains only the cases of the current sweep. Folders with higher numbers from a longer sweep stay on disk.

### `.spiceinit`

simorc doesn't write this file. ngspice takes the first one it finds in `$SPICE_USERINIT_DIR`, then in the home folder. One in the folder where you start simorc has no effect, because ngspice runs elsewhere.

When several cases run at once, limit each to one thread. ngspice may otherwise use 8 threads per case, and the cases slow each other down badly. Add this line to the file in use:

```text
set num_threads=1
```

If `SPICE_USERINIT_DIR` points to a PDK's folder, copy its `.spiceinit` to a folder of your own, add the line, and point `SPICE_USERINIT_DIR` there.

### What fails a case

ngspice often exits with 0 after an error, so simorc also reads the log. A case fails if:

- ngspice exits with another code than 0, or reaches the timeout
- the deck writes no file, or only empty ones
- a `.raw` or `.op` file can't be converted
- a line of the log contains one of these, in upper or lower case:

| Text | Example |
|---|---|
| `error` as a word | `Error: no such vector v(x)` |
| `failed` | `meas tran t1 when v(a)=5 failed!` |
| `singular` | `Warning: singular matrix:  check node b`, often a floating node |
| `no such` | `foo: no such command available in ngspice` |
| `checkvalid` | `Warning from checkvalid: vector x is not available or has zero length.` |
| `doAnalyses`, `aborted` | `doAnalyses: TRAN:  Timestep too small; ...`, `tran simulation(s) aborted` |

These lines don't count:

- `Warning: ... stepping failed`: ngspice then tries another way to find the operating point. If the last one fails too, it prints an error.
- The deck's title, the names of written files, and lines with only a name and numbers, such as `error = 0.1`.

Other warnings don't fail a case. A deck can fail its own case with `echo "Error: ..."`.

## Writing waveforms and operating points

In the deck's `.control` section:

```spice
op
set altshow
show all > op.op
ac dec 10 1k 100meg
write ac.raw
```

Every `*.raw` becomes `<name>.h5` and every `*.op` becomes `<name>.op.h5`. Without `set altshow`, ngspice cuts long device names. The conversion needs the `sim_normalizer` package; see the README. Other files are kept as they are.

## `tb/<name>/measure.py`

```python
import numpy as np


def measure(case):
    ac = case.raw("ac")
    gain = np.abs(ac["v(out)"])
    return {
        "gain_db": 20 * np.log10(gain[0]),
        "gm1": case.op("op")["m.xdut.xm1.m0"]["gm"],
    }
```

`measure` gets one case and returns a dict of numbers, which become columns of the table.

| | |
|---|---|
| `case.params["cl"]` | Value of a parameter. `5p` is the number 5e-12. Text such as `tt`, and an empty parameter, stay text. |
| `case.raw("ac")` | Signals of `ac.raw` by name, as numpy arrays, including `frequency` or `time`. |
| `case.raw("all", plot=1)` | The same for a file with several plots. Pick one by its number, from 0, or by its name if only one plot has it, like `plot="AC Analysis"`. |
| `case.op("op")` | Devices of `op.op`, each a dict of its values. Names are ngspice's: R1 in Xdut is `r.xdut.r1`. |
| `case.dir` | The case's folder, for other files. |

An exception marks that case as failed, with the reason in the table, and the other cases continue. Without `measure.py`, `simorc run` writes a table without metrics.

`simorc measure sweeps/corners.yaml` measures again without simulating, for example after changing `measure.py`. It doesn't need ngspice. It rejects cases whose deck or netlist has changed since, but it doesn't notice a changed model file; `simorc run` does.

## `results.csv`

One row per case: `case`, `status` (`ok` or `failed`), `seconds`, every parameter, every device value that the overrides name (`amp.M1.w`), every metric, and `error`. A device value is the one that was simulated, also when it is the schematic's own. Numbers are written without suffixes, so they sort.

## `specs.yaml`

```yaml
corners:                     # sweep name
  gain_db: {min: 60}
  pm_deg: {min: 60, max: 90}
```

```bash
simorc check specs.yaml            # every sweep in the file
simorc check specs.yaml corners    # only this one
```

This reads the tables, so run the sweeps first. Each metric of each case is one pytest test:

- **Failed:** the value misses the spec.
- **Error:** there is no value to judge, because the table or the metric is missing, the case failed, or the value isn't finite. Fix the simulation first.

The message gives the value, the limit and the case's parameters. The command exits with 0 only if everything passed.
