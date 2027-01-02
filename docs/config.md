# File formats

A mistake in any of these files is an error that names the file and what to fix. Unknown and repeated keys are errors too.

## `tb/<name>/config.yaml`

```yaml
include: ../shared.yaml      # optional, one path or a list
template: tb.spice.j2
dut: ../../build/amp.spice   # netlist of the circuit, made beforehand
parameters:
  corner: tt
  temp: 27
  cl: 5p
  w_in:                      # empty: overrides that use it are skipped
overrides:
  amp:                       # .subckt name
    M1.w: w_in               # device value: a parameter or a number
    M2.w: w_in
    M5.l: 2u
```

Paths are relative to the file that contains them. Values stay exactly as written: `5p` reaches the netlist as `5p`, and `1e3` as `1e3`.

### Parameters

A name starts with a letter and contains letters, digits and `_`. Upper and lower case differ: `cl` and `CL` are two parameters. `dut`, `true`, `false`, `none` and `self` can't be used as names.

A parameter may be empty as long as the template doesn't use it. Overrides that use it are skipped, so the schematic's value holds.

### Overrides

Overrides change the text of a copy of the netlist, never the schematic or the original netlist.

- `M1.w` under `amp` is the device drawn as M1 inside `.subckt amp`. It matches `M1` or `XM1` in the netlist. Upper and lower case are the same here, as in SPICE.
- A value that starts with a letter is a parameter name. Anything else must be a number such as `2u`. There are no formulas.
- The name after the dot must be on the device's line as `name=value`. Only `m` may be missing, because netlisters leave it out when it is 1; it is then added.
- `R1.value` is the plain value after the two nodes of an R, C, L, V or I line, as in `R1 a b 1k`. It doesn't cover `V1 a 0 dc 1.2` or a model name.
- The device must exist even if its override is skipped.
- Every copy of the cell changes.
- Only the named value changes. If the netlister wrote areas such as `ad=` as numbers, they keep the old width.

### Include

An included file contains only `parameters` and `overrides`. It can't include other files.

The same entry may appear in several files with the same value. Two different values are an error, unless the testbench forces its own with `!` at the end of the key:

```yaml
parameters:
  cl!: 25p                   # shared.yaml says 5p
overrides:
  amp:
    M5.l!: 1u
```

Only the testbench's own `config.yaml` may use `!`, and an included file must set the same entry. `simorc render` lists what was forced and what it replaced.

## `tb/<name>/tb.spice.j2`

The deck, with `{{ name }}` where a value goes:

```spice
.include {{ dut }}
.temp {{ temp }}
CL out 0 {{ cl }}
```

Each name is a parameter or `dut`, the case's own copy of the netlist. Only plain names are allowed: no `{% %}` blocks, formulas or filters.

The deck and the netlist copy are written to another folder, so a relative `.include` or `.lib` path in either won't be found. Use an absolute path or an environment variable: `.lib "$PDK_ROOT/models.lib" {{ corner }}`.

## `sweeps/<name>.yaml`

```yaml
testbench: ac                # folder in tb/
parameters:
  corner: [tt, ss]
  cl: [5p, 10p]              # a single value is allowed too
```

This gives every combination, in the order written: tt 5p, tt 10p, ss 5p, ss 10p. The values replace the ones in `config.yaml`, also forced ones.

Each name must be a parameter in `config.yaml` that the template or an override uses, so that a misspelled sweep can't give a flat result.

## `simorc render`

```bash
simorc render tb/ac -p corner=ss -p cl=10p -o case
```

Writes `deck.spice` and `dut.spice` for one case. `-p` follows the same rules as a sweep. Without `-o` they go to `results/render/<testbench>/` in the circuit folder.
