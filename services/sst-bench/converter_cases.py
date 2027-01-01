"""Test cases for the battery's DC/DC converter, beside those of the SST dashboard and on the same plant model.

The converter's fast inner current loop is not modelled: the cases show its droop, response, limits and its work together
with the SST, not its switching.
"""

GROUP = "Battery converter, electrical"
VIEWS = ["dc_bus", "bess_power", "bess_dab", "served"]
RATED_MW = 2.5
LOSS = 0.15  # s, when the grid or the battery goes


def _bus(r, lo=720, hi=880, **span):
    """The load's own limits for an 800 V supply, 10 % either way."""
    r.span("vbus", lo, hi, "bus", **span)


def _limit(r):
    r.span("Pbat", -1.05 * RATED_MW, 1.05 * RATED_MW, "battery power", "MW", d=2)


def _step(r):
    _bus(r, a=0.06)
    _limit(r)
    peak = float(r.get("Pbat", 0.12, 0.13).max())
    r.add(peak >= 1.0, f"battery gives {peak:.2f} MW within 10 ms of the load step (at least 1)")
    r.end("served", 99, 101, "load served", "%", 0)


def _reversal(r):
    _bus(r, a=0.06)
    _limit(r)
    r.span("Pbat", 0.5, 2.63, "battery delivers", "MW", a=0.3, b=0.38, d=2)
    r.end("Pbat", -2.63, -0.5, "battery charges", "MW", 2)


def _carries(r):
    _bus(r, a=0.06)
    _limit(r)
    r.span("served", 99, 101, "load served", "%", d=0)
    r.span("vbus", 776, 824, "bus, last 50 ms", a=0.35)


def _overloaded(r):
    _bus(r, 640, 900, a=0.06)
    _limit(r)
    r.end("served", 10, 60, "load kept", "%", 0)
    r.span("vbus", 720, 880, "bus, last 50 ms", a=0.35)


def _lost(r):
    _bus(r, a=0.06)
    r.span("served", 99, 101, "load served", "%", d=0)
    r.span("Pbat", -0.05, 0.05, "battery power", "MW", a=LOSS + 0.02, d=2)


CONVERTER_CASES = {
    "DCDC_LOAD_STEPS": ("Support in load steps", "Load from 30 to 90 % and back to 20 %. The battery takes the first part of each step and then hands it to the SST.",
                        lambda t: {"load": 0.3 if t < 0.12 else 0.9 if t < 0.24 else 0.2}, 0.38, _step),
    "DCDC_REVERSAL": ("From discharging to charging", "Load 50 %. The grid is asked for 35 % and, from 0.4 s, for 65 %: the battery turns round from delivering to charging.",
                      lambda t: {"load": 0.5, "P_ref_pu": 0.35 if t < 0.4 else 0.65}, 0.9, _reversal),
    "DCDC_GRID_LOSS": ("Takes over after a grid loss", "The grid breaker opens at 20 % load, which is within the converter's rating. It must hold the bus alone without shedding.",
                       lambda t: {"load": 0.2, "breaker_open_ext": t >= LOSS}, 0.4, _carries),
    "DCDC_GRID_LOSS_CHARGING": ("Grid loss while charging", "As before, but the battery is charging when the breaker opens and has to turn round at once.",
                                lambda t: {"load": 0.2, "P_ref_pu": 0.35, "breaker_open_ext": t >= LOSS}, 0.4, _carries),
    "DCDC_POWER_LIMIT": ("Power limit in an island", "The grid breaker opens at 60 % load, more than twice the converter's rating. It must stay at its limit, and load is shed.",
                         lambda t: {"load": 0.6, "breaker_open_ext": t >= LOSS}, 0.4, _overloaded),
    "DCDC_LOST": ("Converter switches off while delivering", "Load 90 %, the battery delivers part of it and is switched off. The SST must take over the whole load.",
                  lambda t: {"load": 0.9, "P_ref_pu": 0.75, "bess_offline": t >= LOSS}, 0.4, _lost),
}


def scenarios():
    """In the form of the dashboard's own."""
    return {k: (title, note, inputs, {"g": GROUP, "t": end, "v": VIEWS, "check": check})
            for k, (title, note, inputs, end, check) in CONVERTER_CASES.items()}
