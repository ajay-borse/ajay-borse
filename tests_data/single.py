"""Stage 4: checks on one station's own readings.

Order matters: the widest faults are found first and their rows are masked,
so later, narrower checks do not report the same readings twice.

  1. humidity saturated for many hours while the rest of the network is dry
  2. stuck sensor: the same value for far longer than this network ever shows
  3. isolated spikes (one reading that jumps away and straight back)
  4. physical limits (values no working sensor can report)
  5. sunlight above what a cloudless sky can give at that sun height,
     separated into station faults and network-wide patterns
"""
import numpy as np
import pandas as pd

from .flags import Flag, fmt
from .network import runs, clear_sky_ghi

# hard limits: outside these no sensor reading is physically possible
LIMITS = {
    "temp_c": (-60, 60), "rh_pct": (0, 100), "pressure_hpa": (500, 1100),
    "wind_kmh": (0, 250), "wind_dir_deg": (0, 360), "rain_mm": (0, 50), "ghi_wm2": (0, 1400),
}
# values that common sensors/loggers emit when they fail, not real readings
ERROR_CODES = {-40.0: "the bottom of a typical sensor's range", 85.0: "the top of a typical sensor's range",
               -999.0: "a missing-value code", -9999.0: "a missing-value code", 999.0: "a missing-value code"}
SPIKE = {"temp_c": 10.0, "rh_pct": 40.0, "pressure_hpa": 5.0}   # jump away and back within one row
STUCK_HOURS = 6          # identical readings for longer than this
SAT_RH, SAT_HOURS, DRY_NETWORK_RH = 97, 12, 80
GHI_FACTOR, GHI_MARGIN = 1.5, 50   # allow cloud-edge brightening and timing smoothing
MIN_SUN_DEG = 5                    # sunlight checks only with the sun clearly up


def _desc(v):
    return f"{v:g}"


def check_humidity_saturation(net, sid, flags):
    rh = net.series(sid, "rh_pct")
    if rh.dropna().empty:
        return
    ref = net.ref(sid, "rh_pct")
    rain = net.series(sid, "rain_mm").fillna(0).rolling(6, min_periods=1).sum()
    step = int(round(pd.Timedelta(hours=1) / pd.Series(net.idx).diff().median()))
    for a, b, n in runs(rh >= SAT_RH, max_gap=step, min_len=SAT_HOURS * step):
        seg_ref, seg = ref[a:b], rh[a:b]
        dry_share = (seg_ref < DRY_NETWORK_RH).mean()
        raining = (rain[a:b] > 0).mean()
        if dry_share >= 0.5 and raining < 0.2:
            over = int((seg > 100).sum())
            flags.append(Flag(sid, "rh_pct", a, b, "humidity sensor saturated", "exclude",
                              f"Humidity stayed at {seg.min():g}-{seg.max():g}% for {(b - a) / pd.Timedelta(hours=1):.0f} h "
                              f"({over} readings above the physical limit of 100%) while the other stations read a median "
                              f"{seg_ref.median():.0f}% and no rain fell; the sensor was not measuring the air."))
            net.exclude(sid, "rh_pct", a, b)


def check_stuck(net, sid, flags):
    step = pd.Series(net.idx).diff().median()
    need = int(pd.Timedelta(hours=STUCK_HOURS) / step)
    for ch in ("temp_c", "rh_pct", "pressure_hpa", "wind_kmh", "wind_dir_deg", "ghi_wm2"):
        s = net.series(sid, ch)
        if s.dropna().empty:
            continue
        same = s.eq(s.shift()) & s.notna()
        same = same | same.shift(-1, fill_value=False)     # include the first reading of each run
        if ch == "ghi_wm2":
            # at night every sunlight sensor sits on a steady dark reading; only daylight counts
            same &= net.sun(sid).reindex(net.idx) > MIN_SUN_DEG
        for a, b, n in runs(same, min_len=need):
            v = s[a]
            if ch in ("wind_kmh", "ghi_wm2") and v == 0:
                continue   # calm or night: zero is a normal long-lasting value
            if ch == "rh_pct" and v >= SAT_RH:
                continue   # fog/saturation is handled by the humidity check
            moving = [c for c in ("rh_pct", "temp_c", "ghi_wm2", "pressure_hpa") if c != ch
                      and net.series(sid, c)[a:b].nunique() > 5]
            longest_other = _longest_normal_run(net, sid, ch)
            compare = (f"; elsewhere in the network the longest repeat is {longest_other} readings"
                       if longest_other else "")
            flags.append(Flag(sid, ch, a, b, "stuck sensor", "exclude",
                              f"{ch} read exactly {_desc(v)} for {n} readings ({(b - a) / pd.Timedelta(hours=1):.0f} h) while "
                              f"{', '.join(moving) or 'the other channels'} kept changing{compare}."))
            net.exclude(sid, ch, a, b)


def _longest_normal_run(net, sid, ch):
    best = 0
    for o in net.ids:
        if o == sid or ch not in net.f[o]:
            continue
        s = net.f[o][ch]
        best = max(best, int(s.groupby((s != s.shift()).cumsum()).size().max()))
    return best


def check_spikes(net, sid, flags):
    for ch, jump in SPIKE.items():
        s = net.series(sid, ch)
        if s.dropna().empty:
            continue
        prev, nxt = s.shift(1), s.shift(-1)
        spike = ((s - prev).abs() > jump) & ((s - nxt).abs() > jump) & ((prev - nxt).abs() < jump / 2)
        for t in s.index[spike.fillna(False)]:
            v = s[t]
            why = ERROR_CODES.get(float(v))
            flags.append(Flag(sid, ch, t, t, "impossible single reading", "exclude",
                              f"{ch} jumps to {_desc(v)} between {_desc(prev[t])} and {_desc(nxt[t])}"
                              + (f"; {_desc(v)} is {why}, an error code rather than a measurement." if why
                                 else "; no real change is that fast.")))
            net.exclude(sid, ch, t, t)


def check_limits(net, sid, flags):
    for ch, (lo, hi) in LIMITS.items():
        s = net.series(sid, ch)
        if s.dropna().empty:
            continue
        bad = (s < lo) | (s > hi)
        for a, b, n in runs(bad, max_gap=6):
            seg = s[a:b][bad[a:b]]
            flags.append(Flag(sid, ch, a, b, "value outside physical limits", "exclude",
                              f"{n} readings of {ch} between {_desc(seg.min())} and {_desc(seg.max())}, outside the "
                              f"possible range {lo}..{hi}."))
            net.exclude(sid, ch, a, b)


def check_sunlight(net, flags):
    """Sunlight above GHI_FACTOR x clear-sky + margin. When most stations do it at
    the same moments it is a pattern in the pack, not a sensor fault; the note says so."""
    over = {}
    for sid in net.ids:
        s = net.series(sid, "ghi_wm2")
        if s.dropna().empty:
            continue
        elev = net.sun(sid).reindex(net.idx)
        limit = GHI_FACTOR * clear_sky_ghi(elev.to_numpy()) + GHI_MARGIN
        # below MIN_SUN_DEG the clear-sky model and 10-minute averaging are too rough to judge
        over[sid] = (s > limit) & s.notna() & (elev > MIN_SUN_DEG)
        over[sid].attrs["elev"], over[sid].attrs["limit"] = elev, pd.Series(limit, net.idx)
    if not over:
        return
    share = pd.DataFrame(over).mean(axis=1)
    for sid, m in over.items():
        s = net.series(sid, "ghi_wm2")
        for a, b, n in runs(m, max_gap=3):
            common = len(over) >= 3 and share[a:b].max() >= 0.5   # 'network-wide' needs a network
            el = m.attrs["elev"][a:b]
            lim = m.attrs["limit"][a:b]
            msg = (f"Sunlight of {s[a:b].max():.0f} W/m2 with the sun only {el.min():.0f}-{el.max():.0f} deg high, "
                   f"above the {lim.min():.0f}-{lim.max():.0f} W/m2 a clear sky can give")
            if common:
                n_st = int((pd.DataFrame(over)[a:b].any()).sum())
                msg += (f"; {n_st} of {len(over)} stations do the same at the same time, so it comes from the data pack "
                        f"rather than this sensor, but the readings are still impossible.")
                issue = "impossible sunlight (network-wide)"
            else:
                msg += "; no other station does this."
                issue = "impossible sunlight"
            flags.append(Flag(sid, "ghi_wm2", a, b, issue, "exclude", msg))
            net.exclude(sid, "ghi_wm2", a, b)


def check_sensor_covered(net, flags):
    """A day when one station gets far less sunlight than all the others under a
    mostly clear sky: snow, dirt or a fallen object on the sensor."""
    for sid in net.ids:
        s = net.series(sid, "ghi_wm2")
        if s.dropna().empty:
            continue
        day = s.resample("D").sum(min_count=100)
        ref = net.ref(sid, "ghi_wm2").resample("D").sum(min_count=100)
        clear = pd.Series(clear_sky_ghi(net.sun(sid).to_numpy()), net.f[sid].index).resample("D").sum()
        low = (day < 0.3 * ref) & (ref > 0.6 * clear)
        for a, b, n in runs(low):
            flags.append(Flag(sid, "ghi_wm2", a, b + pd.Timedelta(hours=23, minutes=50), "sunlight sensor covered",
                              "exclude", f"Daily sunlight was under 30% of the other stations' on {n} mostly clear day(s); "
                              f"something was blocking the sensor."))
            net.exclude(sid, "ghi_wm2", a, b + pd.Timedelta(hours=23, minutes=50))


def run_single_station(net, flags):
    for sid in net.ids:
        check_humidity_saturation(net, sid, flags)
        check_stuck(net, sid, flags)
        check_spikes(net, sid, flags)
        check_limits(net, sid, flags)
    check_sunlight(net, flags)
    check_sensor_covered(net, flags)
