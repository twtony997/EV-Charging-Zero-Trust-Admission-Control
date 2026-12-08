"""Extract the load and PV day profiles used by the study from the SimBench dataset.

Run once (needs the `simbench` package); the result is stored in data/profiles_days.csv 
so that the study itself does not depend on SimBench being installed.

Source: SimBench (Meinecke et al., Energies 13(12):3290, 2020), data set
"1-complete_data-mixed-all-0-sw", tables LoadProfile.csv and RESProfile.csv, year 2016,
15-minute resolution. Licence of the data: ODbL 1.0.

  load  : column mv_semiurb_pload, divided by its annual maximum (so 1.0 = annual peak)
  pv    : column PV5 (per unit of installed capacity)
  peak  : the day that contains the annual load maximum, with the day before and after
  pv    : the weekday with the highest daily PV yield, with the day before and after
Values are interpolated linearly to 5-minute slots.
"""
from __future__ import annotations

import os
import pathlib

import numpy as np
import pandas as pd

LOAD_COL = "mv_semiurb_pload"
PV_COL = "PV5"
SLOT_S = 300


def main() -> None:
    import simbench

    d = os.path.join(os.path.dirname(simbench.__file__), "networks", "1-complete_data-mixed-all-0-sw")
    lp = pd.read_csv(os.path.join(d, "LoadProfile.csv"), sep=";")
    rp = pd.read_csv(os.path.join(d, "RESProfile.csv"), sep=";")
    t = pd.to_datetime(lp["time"], format="%d.%m.%Y %H:%M")
    load = pd.Series(lp[LOAD_COL].to_numpy() / lp[LOAD_COL].max(), index=t)
    pv = pd.Series(rp[PV_COL].to_numpy(), index=pd.to_datetime(rp["time"], format="%d.%m.%Y %H:%M"))

    peak_day = load.idxmax().normalize()
    yield_day = pv.resample("D").sum()
    yield_day = yield_day[yield_day.index.dayofweek < 5]
    pv_day = yield_day.idxmax()

    rows = []
    for label, day in (("peak", peak_day), ("pv", pv_day)):
        start = day - pd.Timedelta(days=1)
        end = day + pd.Timedelta(days=2)
        src_t = np.arange(0, 3 * 86400 + 1, 900, dtype=float)
        l_src = load[start:end].to_numpy()[: src_t.size]
        p_src = pv[start:end].to_numpy()[: src_t.size]
        dst_t = np.arange(0, 3 * 86400, SLOT_S, dtype=float)
        l_dst = np.interp(dst_t, src_t, l_src)
        p_dst = np.interp(dst_t, src_t, p_src)
        for ts, lv, pvv in zip(dst_t, l_dst, p_dst):
            rows.append((label, str(day.date()), int(ts), round(float(lv), 6), round(float(pvv), 6)))
    out = pathlib.Path(__file__).resolve().parents[1] / "data" / "profiles_days.csv"
    out.parent.mkdir(exist_ok=True)
    pd.DataFrame(rows, columns=["label", "analysis_date", "t_s", "load_pu", "pv_pu"]).to_csv(out, index=False)
    print(f"wrote {out}  peak day {peak_day.date()}  pv day {pv_day.date()}")


if __name__ == "__main__":
    main()
