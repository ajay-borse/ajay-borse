"""Stage 5: compare each station with the rest of the network.

A station's reading minus the median of the other stations (moved to its
height where that matters) is its *residual*. Real weather moves the whole
network together, so a residual that changes level and stays there points to
the instrument. Every size, factor and time below is measured from the data;
nothing is looked up from the maintenance log.

  pressure   a lasting step in the residual          -> correct by the step
  wind       a lasting change in the ratio to others -> correct if it matches
             a unit conversion, otherwise exclude
  temp       a lasting daytime-only change that grows with sunlight -> exclude
  rain       a burst while every other gauge is dry -> exclude (released water)
             wet days the gauge missed completely   -> exclude (blocked)
Plus "keep" rows for readings that look odd but are explained by the network.
"""
import numpy as np
import pandas as pd

from .flags import Flag, fmt
from .network import runs

# --- thresholds ---------------------------------------------------------
P_STEP_HPA = 2.0          # smallest pressure step worth acting on
W_RATIO = 1.5             # wind: change in ratio to the network
UNIT_FACTORS = {          # factor the readings were multiplied by -> what went wrong
    1 / 3.6: "m/s logged as km/h", 3.6: "km/h logged as m/s",
    1 / 1.852: "knots logged as km/h", 1.852: "km/h logged as knots",
    1 / 1.609: "mph logged as km/h", 1.609: "km/h logged as mph",
}
UNIT_TOL = 0.10
W_CONSISTENT = 1.35       # a sensor change gives ~the same factor against every other station
W_BAND_SPREAD = 1.5       # ...and roughly the same factor in light and strong wind (cups start late in light wind)
T_DAY_STEP = 1.0          # daytime temperature residual change (deg C)
T_MIN_SEG_DAYS = 5
RAIN_BURST_MM = 5.0       # one 10-minute value
RAIN_WET_DAY_MM = 2.0     # network median for a day to count as wet
RAIN_MISSED_MM = 10.0     # a blockage must miss at least this much that the others caught
# "keep" rows are only written where a reader could mistake real weather for a fault
KEEP_RAIN_EXTRA_MM = 5.0  # a day with this much more rain than the network median
KEEP_RH_READINGS = 18     # 3 h at >= 99% humidity (fog/rain), long enough to look like the sensor fault


def _t_stat(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    a, b = a[~np.isnan(a)], b[~np.isnan(b)]
    if len(a) < 3 or len(b) < 3:
        return 0.0
    se = np.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b))
    return float((b.mean() - a.mean()) / se) if se > 0 else 0.0


def _best_split(x: pd.Series, min_seg: int):
    """Single change point in the mean of x (NaNs ignored). Returns (time, t-stat)."""
    v = x.dropna()
    if len(v) < 2 * min_seg:
        return None, 0.0
    best_k, best_t = None, 0.0
    vals = v.to_numpy()
    for k in range(min_seg, len(v) - min_seg + 1):
        t = abs(_t_stat(vals[:k], vals[k:]))
        if t > best_t:
            best_k, best_t = k, t
    return v.index[best_k], best_t


def _segments(x: pd.Series, min_seg: int, min_t: float, min_delta: float, depth=2):
    """Binary segmentation: change points whose mean shift is large and clear."""
    out = []

    def rec(seg, d):
        if d == 0:
            return
        k, t = _best_split(seg, min_seg)
        if k is None or t < min_t:
            return
        left, right = seg[:k].iloc[:-1], seg[k:]
        if abs(right.mean() - left.mean()) < min_delta:
            return
        out.append(k)
        rec(left, d - 1)
        rec(right, d - 1)

    rec(x, depth)
    return sorted(out)


def _refine(r: pd.Series, coarse: pd.Timestamp, half_window: pd.Timedelta, w: int = 6):
    """Exact 10-minute time of a step near `coarse`: biggest jump between the
    mean of the w readings before and the w readings from that time on."""
    seg = r[coarse - half_window: coarse + half_window].dropna()
    best, best_t = 0.0, coarse
    for i in range(w, len(seg) - w):
        d = abs(seg.iloc[i:i + w].mean() - seg.iloc[i - w:i].mean())
        if d > best:
            best, best_t = d, seg.index[i]
    return best_t


# --- pressure -------------------------------------------------------------
def check_pressure(net, sid, flags):
    p = net.series(sid, "pressure_hpa")
    if p.dropna().empty:
        return
    ref = net.pressure_ref(sid)
    r = p - ref
    hourly = r.resample("h").mean()
    for k in _segments(hourly, min_seg=24, min_t=8, min_delta=P_STEP_HPA, depth=1):
        t0 = _refine(r, k, pd.Timedelta(hours=3))
        before, after = r[:t0 - pd.Timedelta(minutes=1)], r[t0:]
        near = r[t0 - pd.Timedelta(hours=1):t0 + pd.Timedelta(minutes=50)]
        step = near[t0:].mean() - near[:t0 - pd.Timedelta(minutes=1)].mean()
        long_step = after.median() - before.median()
        wrong_after = abs(after.median()) > abs(before.median())
        a, b = (t0, r.index[-1]) if wrong_after else (r.index[0], t0 - pd.Timedelta(minutes=10))
        fix = -step if wrong_after else step
        drift = after.resample("D").mean().std() if wrong_after else before.resample("D").mean().std()
        flags.append(Flag(
            sid, "pressure_hpa", a, b, "pressure offset after a sudden step", "correct",
            f"Pressure jumped {step:+.1f} hPa against the other stations (moved to this height) at {fmt(t0)} "
            f"and stayed there (median over the whole period {long_step:+.1f} hPa, day-to-day spread "
            f"{drift:.1f} hPa, so a fixed offset, not a drift); {'subtract' if fix < 0 else 'add'} "
            f"{abs(fix):.1f} hPa {'from' if fix < 0 else 'to'} every pressure_hpa reading in this period."))


# --- wind -------------------------------------------------------------------
def _match_unit(f):
    best = min(UNIT_FACTORS, key=lambda u: abs(np.log(f / u)))
    return (best, UNIT_FACTORS[best]) if abs(f / best - 1) <= UNIT_TOL else (None, None)


def _factor_by_speed(w, ref, before_idx, after_idx, wrong_after, bins=(2, 5, 10, 20, 200), min_n=100):
    """Change factor within each band of the reference wind speed.

    The same banding is applied before and after the change and the two are
    divided. (Dividing a band's ratio by the overall ratio instead is biased:
    grouping by the noisy reference speed inflates the ratio in light wind and
    deflates it in strong wind, even for a perfect sensor.)"""
    def ratio(idx):
        x = pd.DataFrame({"s": w.reindex(idx), "r": ref.reindex(idx)}).dropna()
        g = x.groupby(pd.cut(x.r, list(bins)), observed=True)
        out = g.s.mean() / g.r.mean()
        return out[g.size() >= min_n]
    rb, ra = ratio(before_idx), ratio(after_idx)
    f = (ra / rb) if wrong_after else (rb / ra)
    return f.dropna()


def check_wind(net, sid, flags):
    w = net.series(sid, "wind_kmh")
    if w.dropna().empty:
        return
    ref = net.ref(sid, "wind_kmh")
    s6, r6 = w.resample("6h").mean(), ref.resample("6h").mean()
    lr = np.log(s6 / r6).where(r6 >= 3)
    for k in _segments(lr, min_seg=8, min_t=6, min_delta=np.log(W_RATIO), depth=1):
        fine = np.log((w + 0.5) / (ref + 0.5))
        t0 = _refine(fine, k, pd.Timedelta(hours=12))
        before, after = w[:t0 - pd.Timedelta(minutes=1)], w[t0:]
        rb, ra = before.mean() / ref[before.index].mean(), after.mean() / ref[after.index].mean()
        wrong_after = abs(np.log(ra)) > abs(np.log(rb))
        factor = ra / rb if wrong_after else rb / ra
        a, b = (t0, w.index[-1]) if wrong_after else (w.index[0], t0 - pd.Timedelta(minutes=10))
        # same factor against each other station separately, and across wind speeds
        per = []
        for o in net.ids:
            if o == sid:
                continue
            ow = net.series(o, "wind_kmh")
            fb = before.mean() / ow[before.index].mean()
            fa = after.mean() / ow[after.index].mean()
            per.append(fa / fb if wrong_after else fb / fa)
        by_speed = _factor_by_speed(w, ref, before.index, after.index, wrong_after)
        unit, why = _match_unit(factor)
        spread = f"{min(per):.3f}-{max(per):.3f}"
        bands = f"{by_speed.min():.2f}-{by_speed.max():.2f}" if len(by_speed) else "n/a"
        if max(per) / min(per) > W_CONSISTENT:
            continue      # the 'factor' depends on which neighbour you ask: weather, not the sensor
        if unit is not None and len(by_speed) >= 2 and by_speed.max() / by_speed.min() <= W_BAND_SPREAD:
            mult = 1 / unit
            # first readings after the change can be lower still (sensor being fitted)
            corr = w[a:b] * mult
            low = (corr < 0.5 * ref[a:b]) & (ref[a:b] >= 2)
            first = runs(low[: a + pd.Timedelta(hours=2)])
            if first and first[0][0] == a:
                ta, tb, n = first[0]
                flags.append(Flag(sid, "wind_kmh", ta, tb, "wind sensor change-over", "exclude",
                                  f"Right after the change the readings stay below half the other stations even "
                                  f"after the unit correction ({n} reading{'s' if n > 1 else ''}); most likely the "
                                  f"sensor was being fitted."))
                a = tb + pd.Timedelta(minutes=10)
            flags.append(Flag(
                sid, "wind_kmh", a, b, f"wind in wrong units ({why})", "correct",
                f"From {fmt(t0)} wind is {factor:.3f}x what it was relative to the other stations "
                f"({spread} against each one separately, {bands} across wind-speed bands), matching {why} "
                f"(x{unit:.3f}); multiply wind_kmh by {mult:.2f} to get km/h. Inferred from the network, not from "
                f"sensor documentation."))
        else:
            reason = ("matches no unit conversion" if unit is None
                      else f"is close to {why} but not steady across wind speeds ({bands})")
            flags.append(Flag(
                sid, "wind_kmh", a, b, "wind sensor reading changed", "exclude",
                f"From {fmt(t0)} wind is {factor:.3f}x what it was relative to the other stations "
                f"({spread} against each one), which {reason}; the right values cannot be recovered."))
        net.exclude(sid, "wind_kmh", a, b)


# --- temperature ----------------------------------------------------------
def check_temperature_bias(net, sid, flags):
    t = net.series(sid, "temp_c")
    g = net.series(sid, "ghi_wm2")
    if t.dropna().empty or g.dropna().empty:
        return
    r = t - net.temp_ref(sid)
    sun = net.sun(sid).reindex(net.idx)
    day = r.where(g > 300).resample("D").mean()
    night = r.where(sun < -6).resample("D").mean()
    # look for up to two change points; the bias is flagged from the earliest one that
    # passes every test (a bias that grows later shows up as a second, bigger step)
    for k in _segments(day, min_seg=T_MIN_SEG_DAYS, min_t=4, min_delta=T_DAY_STEP, depth=2):
        db, da = day[:k].iloc[:-1], day[k:]
        nb, na = night[:k].iloc[:-1], night[k:]
        d_day, d_night = da.mean() - db.mean(), na.mean() - nb.mean()
        if abs(d_night) > 0.5 * abs(d_day):
            continue      # night changed too: weather or a whole-sensor change, not sunlight
        # does the extra error grow with sunlight? (radiation error signature)
        x = pd.DataFrame({"r": r, "g": g}).dropna()
        xb, xa = x[:k - pd.Timedelta(minutes=1)], x[k:]
        sb = np.polyfit(xb.g, xb.r, 1)[0] * 1000 if len(xb) > 50 else 0
        sa = np.polyfit(xa.g, xa.r, 1)[0] * 1000 if len(xa) > 50 else 0
        if np.sign(sa - sb) != np.sign(d_day) or abs(sa - sb) < 1.0:
            continue
        first_wk, last_wk = da.iloc[:7].mean(), da.iloc[-7:].mean()
        # how firm is the start date? repeat the search leaving out one neighbour at a time
        onsets = []
        for o in net.ids:
            if o == sid or "temp_c" not in net.f[o]:
                continue
            alt = (t - net.temp_ref(sid, leave_out=(o,))).where(g > 300).resample("D").mean()
            ks = _segments(alt, min_seg=T_MIN_SEG_DAYS, min_t=4, min_delta=T_DAY_STEP, depth=2)
            if ks:
                onsets.append(min(ks))
        same = sum(1 for x in onsets if abs((x - k).days) <= 2)
        lowest = da.min() - db.mean()
        flags.append(Flag(
            sid, "temp_c", k, t.dropna().index[-1], "temperature biased in sunshine", "exclude",
            f"From {k:%Y-%m-%d} daytime temperature runs {d_day:+.1f} C against the other stations "
            f"(night {d_night:+.1f} C) and every later day is at least {lowest:+.1f} C above the earlier average; "
            f"the error grows with sunlight ({sb:+.1f} -> {sa:+.1f} C per 1000 W/m2) and rises from {first_wk:+.1f} C "
            f"in the first week to {last_wk:+.1f} C in the last, so no fixed correction fits. Start date is "
            f"approximate: leaving out one neighbour at a time gives it within 2 days in {same} of {len(onsets)} "
            f"cases (range {min(onsets):%m-%d} to {max(onsets):%m-%d})."
            if onsets else f"From {k:%Y-%m-%d} daytime temperature runs {d_day:+.1f} C high (night {d_night:+.1f} C); "
                           f"the error grows with sunlight and is not constant, so no fixed correction fits."))
        net.exclude(sid, "temp_c", k, t.dropna().index[-1])
        break


# --- rain -------------------------------------------------------------------
def check_rain(net, sid, flags):
    rain = net.series(sid, "rain_mm")
    if rain.dropna().empty:
        return
    others = net.others(sid, "rain_mm")
    if others.shape[1] < 2:
        return
    step = pd.Series(net.idx).diff().median()

    # 1. bursts while every other gauge is dry: water released, not rain
    bursts = []
    for t0 in rain.index[(rain >= RAIN_BURST_MM).fillna(False)]:
        around = others[t0 - pd.Timedelta(hours=2): t0 + pd.Timedelta(hours=2)]
        if around.max().max() < 1.0:
            bursts.append(t0)
    burst_mask = pd.Series(rain.index.isin(bursts), rain.index)

    # 2. wet days the gauge missed: gauge (nearly) silent while the network is wet
    dr = rain.resample("D").sum(min_count=1)
    ref_d = others.resample("D").sum(min_count=1).median(axis=1)
    wet = ref_d >= RAIN_WET_DAY_MM
    missed = wet & (dr <= np.maximum(0.2, 0.1 * ref_d))
    caught = wet & ~missed
    # consecutive missed wet days (dry days in between do not break the run)
    wet_days = ref_d.index[wet]
    groups, cur = [], []
    for d in wet_days:
        if missed[d]:
            cur.append(d)
        else:
            if cur:
                groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    for g in groups:
        if ref_d[g].sum() < RAIN_MISSED_MM:
            continue      # a few mm missed is a local dry patch in showery weather
        a = g[0]
        nxt = rain[g[-1] + pd.Timedelta(days=1):]      # first reading after the last missed day
        nxt = nxt[nxt > 0]
        b = (nxt.index[0] - step) if len(nxt) else rain.index[-1]
        missed_mm = others[a:b].sum().median()
        flags.append(Flag(
            sid, "rain_mm", a, b, "rain gauge blocked", "exclude",
            f"The gauge recorded {rain[a:b].sum():.1f} mm while the other stations caught a median {missed_mm:.1f} mm "
            f"over {len(g)} wet day(s); it under-reads, and the true amount cannot be rebuilt from neighbours."))
        net.exclude(sid, "rain_mm", a, b)
        # a burst right after a blockage is the stored water coming out
        for ra, rb_, n in runs(burst_mask[b: b + pd.Timedelta(hours=6)], max_gap=1):
            total = rain[ra:rb_].sum()
            flags.append(Flag(
                sid, "rain_mm", ra, rb_, "stored water released", "exclude",
                f"{total:.1f} mm in {n * step / pd.Timedelta(minutes=1):.0f} minutes while every other gauge was dry, "
                f"straight after the blocked period; about the {missed_mm:.1f} mm the gauge missed, so it is trapped "
                f"water draining out, not rain at this time."))
            burst_mask[ra:rb_] = False
            net.exclude(sid, "rain_mm", ra, rb_)
    for ra, rb_, n in runs(burst_mask, max_gap=1):
        flags.append(Flag(sid, "rain_mm", ra, rb_, "rain burst with no rain elsewhere", "exclude",
                          f"{rain[ra:rb_].sum():.1f} mm in {n} readings while no other gauge had even 1 mm per 10 minutes "
                          f"within 2 hours; not consistent with real rain."))
        net.exclude(sid, "rain_mm", ra, rb_)


# --- looks odd but is real ----------------------------------------------
def keep_checks(net, sid, flags):
    # a much colder/warmer day that still follows the network's daily shape
    t = net.series(sid, "temp_c")
    if not t.dropna().empty:
        r = t - net.temp_ref(sid)
        dres = r.resample("D").mean()
        base = dres.median()
        ref = net.temp_ref(sid)
        for d, v in dres.items():
            if pd.isna(v) or abs(v - base) <= 3:
                continue
            day = slice(d, d + pd.Timedelta(hours=23, minutes=50))
            c = t[day].corr(ref[day])
            if c > 0.9:
                flags.append(Flag(sid, "temp_c", d, d + pd.Timedelta(hours=23, minutes=50),
                                  f"unusually {'cold' if v < base else 'warm'} day", "keep",
                                  f"Daily mean {v - base:+.1f} C off this station's usual difference from the others, but it "
                                  f"follows the same daily curve (correlation {c:.2f}); a local weather difference, "
                                  f"not a sensor fault."))

    # heavy local rain on a day the whole network was wet
    rain = net.series(sid, "rain_mm")
    if not rain.dropna().empty:
        others = net.others(sid, "rain_mm")
        dr = rain.resample("D").sum(min_count=1)
        od = others.resample("D").sum(min_count=1)
        ref_d = od.median(axis=1)
        wet_share = (od > 0.5).mean(axis=1)
        for d in dr.index[(dr >= 2 * ref_d) & (dr - ref_d >= KEEP_RAIN_EXTRA_MM) & (wet_share >= 0.5)]:
            flags.append(Flag(sid, "rain_mm", d, d + pd.Timedelta(hours=23, minutes=50), "more rain than neighbours", "keep",
                              f"{dr[d]:.1f} mm against a network median of {ref_d[d]:.1f} mm, but {wet_share[d]:.0%} of "
                              f"the other gauges were wet too; heavier local rain, the gauge is working."))

    # saturated air during rain / when the network is humid too
    rh = net.series(sid, "rh_pct")
    if not rh.dropna().empty:
        ref = net.ref(sid, "rh_pct")
        wet = net.series(sid, "rain_mm").fillna(0).rolling(6, min_periods=1).sum() > 0
        for a, b, n in runs(rh >= 99, max_gap=3, min_len=KEEP_RH_READINGS):
            if (wet[a:b].mean() > 0.3) or (ref[a:b].max() >= 90):
                flags.append(Flag(sid, "rh_pct", a, b, "humidity at 100%", "keep",
                                  f"Humidity reached {rh[a:b].max():g}% for {n} readings, but it was raining here "
                                  f"or the other stations were also near saturation (max {ref[a:b].max():.0f}%); real fog or rain."))


def run_cross_station(net, flags):
    for sid in net.ids:
        check_pressure(net, sid, flags)
        check_wind(net, sid, flags)
        check_rain(net, sid, flags)
    for sid in net.ids:          # after the other fixes, so references are cleaner
        check_temperature_bias(net, sid, flags)
    for sid in net.ids:
        keep_checks(net, sid, flags)
