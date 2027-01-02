import numpy as np


def measure(case):
    ac = case.raw("ac")
    gain = np.abs(ac["v(vout)"] / ac["v(vin)"])
    # Between two points, log(1/gain^2 - 1) is a straight line over log(frequency).
    # Outside the simulated range the result is nan, which `simorc check` reports as an error.
    x = np.log10(1 / gain**2 - 1)
    f3db = 10 ** np.interp(0, x, np.log10(ac["frequency"]), left=np.nan, right=np.nan)

    op = case.op("op")
    r = op["r.xdut.r1"]["resistance"]
    c = op["c.xdut.c1"]["capacitance"]
    return {
        "f3db_hz": f3db,
        "f3db_ratio": f3db * 2 * np.pi * r * c,  # 1 in theory
        "gain_start_db": 20 * np.log10(gain[0]),
    }
