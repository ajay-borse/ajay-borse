#!/usr/bin/env python3
"""
check.py - checker for a volunteer weather-station data pack.

Usage:   python check.py <pack_folder>
Output:  flags.csv in the folder you run it from.

The pack must look like: stations.csv, data/<ID>.csv, gps/<ID>.nmea
Nothing in here is tied to a station name or a date: every window, step and
size is found from the data itself.
"""
import sys
import os
import glob
import math
import numpy as np
import pandas as pd

CH = ["temp_c", "rh_pct", "pressure_hpa", "wind_kmh", "wind_dir_deg", "rain_mm", "ghi_wm2"]

# physically impossible outside these limits
LIMITS = {
    "temp_c": (-60, 60),
    "rh_pct": (0, 100),
    "pressure_hpa": (300, 1100),
    "wind_kmh": (0, 200),
    "wind_dir_deg": (0, 360),
    "rain_mm": (0, 50),
    "ghi_wm2": (-5, 1500),
}
# typical "sensor says I am broken" values
SENT_TEMP = [-40.0, 85.0, 125.0, -127.0]
SENT_ANY = [-9999.0, -999.0, 9999.0, 999.9]
# common unit mix-ups for wind: factor -> meaning
WIND_UNITS = {
    3.6: "m/s logged as km/h",
    1.609: "mph logged as km/h",
    1.852: "knots logged as km/h",
}

FLAGS = []
STEP = pd.Timedelta(minutes=10)
RPH = 6  # rows per hour, set from the data in main()


# ----------------------------------------------------------------- helpers
def fmt(t):
    return pd.Timestamp(t).strftime("%Y-%m-%d %H:%M")


def add(sid, channel, start, end, issue, action, note):
    FLAGS.append(
        dict(
            station_id=sid,
            channel=channel,
            start_utc=fmt(start),
            end_utc=fmt(end),
            issue=issue,
            action=action,
            note=note,
        )
    )


def safe(fn, *args):
    """one broken check must never kill the whole run (important on unseen packs)"""
    try:
        fn(*args)
    except Exception as e:  # noqa
        print(f"warning: {fn.__name__} failed: {type(e).__name__}: {e}", file=sys.stderr)


def runs_of_true(mask, tol=0):
    """(first, last) positions of True runs; runs closer than tol+1 rows are merged"""
    pos = np.where(np.asarray(mask, bool))[0]
    if len(pos) == 0:
        return []
    out, start, prev = [], pos[0], pos[0]
    for p in pos[1:]:
        if p - prev - 1 > tol:
            out.append((start, prev))
            start = p
        prev = p
    out.append((start, prev))
    return out


def mad(a):
    a = np.asarray(a, float)
    a = a[~np.isnan(a)]
    return 1.4826 * np.median(np.abs(a - np.median(a))) if len(a) else np.nan


def find_step(x, W):
    """largest persistent level change in x: median of next W values minus median of previous W values"""
    s = pd.Series(np.asarray(x, float))
    left = s.rolling(W, min_periods=max(2, W // 2)).median().shift(1).values
    right = s[::-1].rolling(W, min_periods=max(2, W // 2)).median().values[::-1]
    step = right - left
    if np.all(np.isnan(step)):
        return None, 0.0, step
    i = int(np.nanargmax(np.abs(step)))
    return i, float(step[i]), step


def refine(z, i, W):
    """place a step exactly: the split inside i+-W that makes two flat pieces fit best (least squares)"""
    a, b = max(0, i - W), min(len(z), i + W)
    seg = pd.Series(np.asarray(z[a:b], float)).interpolate().bfill().ffill().values
    n = len(seg)
    if n < 4 * RPH:
        return i
    c1, c2 = np.cumsum(seg), np.cumsum(seg ** 2)
    best, bk = np.inf, i - a
    for k in range(RPH, n - RPH):
        ls, rs = c1[k - 1], c1[-1] - c1[k - 1]
        sse = (c2[k - 1] - ls ** 2 / k) + ((c2[-1] - c2[k - 1]) - rs ** 2 / (n - k))
        if sse < best:
            best, bk = sse, k
    return a + bk


def matrix(S, c):
    return pd.DataFrame({sid: df[c] for sid, df in S.items()})


def others_median(S, sid, c):
    return matrix(S, c).drop(columns=sid).median(axis=1)


# ----------------------------------------------------------------- loading
def load_pack(pack):
    st = None
    p = os.path.join(pack, "stations.csv")
    if os.path.exists(p):
        st = pd.read_csv(p).set_index("station_id")
    raw = {}
    for f in sorted(glob.glob(os.path.join(pack, "data", "*.csv"))):
        sid = os.path.splitext(os.path.basename(f))[0]
        df = pd.read_csv(f)
        df["timestamp_utc"] = pd.to_datetime(df["timestamp_utc"], errors="coerce")
        for c in CH:
            df[c] = pd.to_numeric(df[c], errors="coerce") if c in df else np.nan
        raw[sid] = df.dropna(subset=["timestamp_utc"]).reset_index(drop=True)
    return st, raw


def nmea_ok(sentence):
    """NMEA checksum = XOR of every character between $ and *"""
    if not sentence.startswith("$") or "*" not in sentence:
        return False
    body, cs = sentence[1:].split("*", 1)
    x = 0
    for ch in body:
        x ^= ord(ch)
    try:
        return x == int(cs[:2], 16)
    except ValueError:
        return False


def dm(v, hemi):
    """NMEA ddmm.mmmm -> decimal degrees"""
    v = float(v)
    deg = int(v // 100)
    out = deg + (v - 100 * deg) / 60
    return -out if hemi in ("S", "W") else out


def read_gps(path):
    rows, alts = [], []
    if not os.path.exists(path):
        return pd.DataFrame(), alts
    with open(path, errors="ignore") as fh:
        for line in fh:
            line = line.strip()
            if "," not in line:
                continue
            ts, sentence = line.split(",", 1)
            if not nmea_ok(sentence):
                continue
            p = sentence.split(",")
            try:
                if p[0].endswith("RMC") and p[2] == "A":
                    gps_t = pd.to_datetime(p[9] + p[1][:6], format="%d%m%y%H%M%S")
                    rows.append(
                        dict(
                            logger=pd.Timestamp(ts),
                            gps=gps_t,
                            lat=dm(p[3], p[4]),
                            lon=dm(p[5], p[6]),
                        )
                    )
                elif p[0].endswith("GGA") and p[6] not in ("", "0"):
                    alts.append(float(p[9]))
            except Exception:  # noqa
                continue
    return pd.DataFrame(rows), alts


# ----------------------------------------------------------------- A. time
def row_offsets(df, gps):
    """seconds the logger clock is ahead (+) / behind (-) GPS UTC, for every data row"""
    n = len(df)
    off = np.zeros(n)
    if gps is None or len(gps) == 0:
        return off
    ts = df.timestamp_utc
    key = pd.DataFrame({"t": ts.values, "occ": ts.groupby(ts).cumcount().values, "i": np.arange(n)})
    g = gps.copy()
    g["t"] = g.logger.dt.round(f"{int(STEP.total_seconds() // 60)}min")
    g["occ"] = g.groupby("t").cumcount()
    g["off"] = (g.logger - g.gps).dt.total_seconds()
    m = key.merge(g[["t", "occ", "off"]], on=["t", "occ"], how="inner")
    matched = np.full(n, np.nan)
    matched[m.i.values] = m.off.values

    d = np.diff(ts.values).astype("timedelta64[s]").astype(float)
    bounds = [0] + list(np.where(np.abs(d - STEP.total_seconds()) > 1)[0] + 1) + [n]
    last = 0.0
    for a, b in zip(bounds[:-1], bounds[1:]):
        vals = matched[a:b]
        ok = ~np.isnan(vals)
        if not ok.any():
            off[a:b] = last
        elif np.ptp(vals[ok]) <= 120:
            off[a:b] = np.median(vals[ok])
        else:
            off[a:b] = np.interp(np.arange(a, b), np.arange(a, b)[ok], vals[ok])
        last = off[b - 1]
    off = np.round(off / 60) * 60
    off[np.abs(off) < 300] = 0
    return off


def fix_time(sid, df, gps):
    """flag + repair clock offsets, duplicate stamps and gaps. returns a frame indexed by true UTC"""
    df = df.copy()
    off = row_offsets(df, gps)
    if (off != 0).any():
        for a, b in runs_of_true(off != 0, 0):
            o = float(np.median(off[a : b + 1]))
            f0, f1 = df.timestamp_utc.iloc[a], df.timestamp_utc.iloc[b]
            t0, t1 = f0 - pd.Timedelta(seconds=o), f1 - pd.Timedelta(seconds=o)
            wob = np.ptp(off[a : b + 1]) > 600
            word = "behind" if o < 0 else "ahead of"
            note = (
                f"GPS time and logger time disagree: the logger clock is {abs(o) / 3600:.2f} h {word} GPS UTC "
                f"(file shows {fmt(f0)} to {fmt(f1)}); "
                + (
                    "the offset drifts, correct it row by row from the GPS."
                    if wob
                    else f"{'add' if o < 0 else 'subtract'} {abs(o) / 3600:.2f} h to every timestamp in this period."
                )
            )
            add(sid, "all", t0, t1, "logger clock offset from GPS", "correct", note)
        df["timestamp_utc"] = (df.timestamp_utc - pd.to_timedelta(off, unit="s")).dt.round(STEP)

    df["_order"] = np.arange(len(df))
    df = df.sort_values(["timestamp_utc", "_order"], kind="mergesort").reset_index(drop=True)
    dup = df.timestamp_utc.duplicated(keep="first")
    if dup.any():
        first = df[~dup].set_index("timestamp_utc")
        d = df[dup].reset_index(drop=True)
        run = (d.timestamp_utc.diff() > STEP).cumsum()
        for _, idx in run.groupby(run).groups.items():
            sub = d.iloc[list(idx)]
            a = first.loc[sub.timestamp_utc, CH].values
            b = sub[CH].values
            ndiff = int(np.sum(~((a == b) | (np.isnan(a) & np.isnan(b)))))
            same = "identical to the first copy" if ndiff == 0 else f"{ndiff} values differ from the first copy"
            add(
                sid,
                "all",
                sub.timestamp_utc.min(),
                sub.timestamp_utc.max(),
                "duplicated records",
                "exclude",
                f"{len(sub)} records repeat timestamps already logged ({same}); keep the first copy only.",
            )
    df = df[~dup].drop(columns="_order").set_index("timestamp_utc")

    full = pd.date_range(df.index.min(), df.index.max(), freq=STEP)
    missing = full.difference(df.index)
    if len(missing):
        run = pd.Series(missing).diff().gt(STEP).cumsum()
        for _, g in pd.Series(missing).groupby(run.values):
            if len(g) >= 3:
                add(
                    sid,
                    "all",
                    g.iloc[0],
                    g.iloc[-1],
                    "missing data (gap)",
                    "exclude",
                    f"{len(g)} intervals ({len(g) * STEP.total_seconds() / 3600:.1f} h) have no record at all.",
                )
    return df.reindex(full)


# ----------------------------------------------------------------- B. single-station checks
def check_limits(sid, df):
    for c in CH:
        lo, hi = LIMITS[c]
        x = df[c]
        bad = (x < lo) | (x > hi)
        for a, b in runs_of_true(bad, tol=12 * RPH):
            seg = x.iloc[a : b + 1]
            add(
                sid,
                c,
                x.index[a],
                x.index[b],
                "impossible values",
                "exclude",
                f"{int(bad.iloc[a : b + 1].sum())} reading(s) outside {lo} to {hi} "
                f"(min {seg.min():g}, max {seg.max():g}), so the sensor is faulty for the whole window.",
            )
            df.iloc[a : b + 1, df.columns.get_loc(c)] = np.nan


def check_sentinels(sid, df):
    for c in CH:
        x = df[c]
        if c == "temp_c":
            med = x.rolling(7, center=True, min_periods=3).median()
            hit = x.isin(SENT_TEMP) & ((x - med).abs() > 10)
        else:
            med = None
            hit = x.isin(SENT_ANY)
        for a, b in runs_of_true(hit, tol=2):
            v = x.iloc[a]
            around = f" while the readings around it are about {med.iloc[a]:.1f}" if med is not None else ""
            add(
                sid,
                c,
                x.index[a],
                x.index[b],
                "sensor error code",
                "exclude",
                f"A reading of exactly {v:g}{around}; this is a typical error value of digital sensors, not weather.",
            )
            df.iloc[a : b + 1, df.columns.get_loc(c)] = np.nan


def check_stuck(sid, df, S):
    for c in ["temp_c", "rh_pct", "pressure_hpa", "wind_kmh", "wind_dir_deg"]:
        x = df[c]
        grp = (x != x.shift()).cumsum()
        for _, pos in x.groupby(grp).indices.items():
            L = len(pos)
            if L < 2 * RPH or np.isnan(x.iloc[pos[0]]):
                continue
            a, b, v = pos[0], pos[-1], x.iloc[pos[0]]
            t0, t1 = x.index[a], x.index[b]
            others = others_median(S, sid, c).iloc[a : b + 1] if len(S) > 3 else None
            if c == "rh_pct" and v >= 100:
                if others is not None and others.median() >= 90:
                    add(
                        sid,
                        c,
                        t0,
                        t1,
                        "humidity pinned at 100 (real)",
                        "keep",
                        f"{L} readings at 100 % but the other stations also sit near {others.median():.0f} % then, so it is fog or rain.",
                    )
                elif L >= 6 * RPH:
                    add(
                        sid,
                        c,
                        t0,
                        t1,
                        "stuck at saturation",
                        "exclude",
                        f"Humidity stays at 100 % for {L / RPH:.0f} h while the other stations are at "
                        f"{others.median() if others is not None else float('nan'):.0f} %.",
                    )
                    df.iloc[a : b + 1, df.columns.get_loc(c)] = np.nan
                continue
            if v == 0 and c in ("wind_kmh", "wind_dir_deg"):
                if c == "wind_kmh" and L >= 12 * RPH and others is not None and others.median() >= 5:
                    add(
                        sid,
                        c,
                        t0,
                        t1,
                        "wind stuck at zero",
                        "exclude",
                        f"Zero wind for {L / RPH:.0f} h while the other stations average {others.median():.0f} km/h.",
                    )
                    df.iloc[a : b + 1, df.columns.get_loc(c)] = np.nan
                continue
            if L >= 6 * RPH:
                tail = " while the other stations keep changing" if others is not None else ""
                add(
                    sid,
                    c,
                    t0,
                    t1,
                    "stuck sensor",
                    "exclude",
                    f"The same value {v:g} repeats for {L} readings ({L / RPH:.0f} h){tail}; real weather never stays flat that long.",
                )
                df.iloc[a : b + 1, df.columns.get_loc(c)] = np.nan


# ----------------------------------------------------------------- C. comparison with the other stations
def check_pressure(S, st):
    P = matrix(S, "pressure_hpa")
    if P.shape[1] < 4:
        return
    A = P - P.median()
    have_elev = st is not None and all(k in st.index for k in P.columns) and "elevation_m" in st
    for sid in P.columns:
        r = A[sid] - A.drop(columns=sid).median(axis=1)
        i, size, step = find_step(r.values, 6 * RPH)
        if i is None or abs(size) < max(1.5, 8 * mad(step)):
            continue
        i = refine(r.values, i, 12 * RPH)
        size = float(np.nanmedian(r.values[i:]) - np.nanmedian(r.values[:i]))
        if abs(size) < 1.5:
            continue
        wrong = "later"
        gl = gr = float("nan")
        if have_elev:
            exp = {k: 1013.25 * (1 - 2.25577e-5 * st.elevation_m[k]) ** 5.25588 for k in P.columns}
            dev = pd.DataFrame({k: P[k] - exp[k] for k in P.columns})

            def gap(rows):
                d = dev.iloc[rows]
                return d[sid].median() - d.drop(columns=sid).median(axis=1).median()

            gl, gr = gap(slice(None, i)), gap(slice(i, None))
            wrong = "later" if abs(gr) >= abs(gl) else "earlier"
        valid = P[sid].dropna().index
        if wrong == "later":
            t0, t1, corr = P.index[i], valid[-1], -size
            S[sid].iloc[i:, S[sid].columns.get_loc("pressure_hpa")] += corr
        else:
            t0, t1, corr = valid[0], P.index[i - 1], size
            S[sid].iloc[:i, S[sid].columns.get_loc("pressure_hpa")] += corr
        evid = (
            f"; compared with the height-expected level of the network the {wrong} part is off by "
            f"{(gr if wrong == 'later' else gl):+.1f} hPa"
            if have_elev
            else ""
        )
        add(
            sid,
            "pressure_hpa",
            t0,
            t1,
            "pressure level step",
            "correct",
            f"Pressure jumps {size:+.1f} hPa against the other stations at {fmt(P.index[i])} and then stays a constant "
            f"distance away{evid}; add {corr:+.1f} hPa to this period.",
        )


def check_wind(S):
    Wd = matrix(S, "wind_kmh")
    if Wd.shape[1] < 4:
        return
    for sid in Wd.columns:
        ref = Wd.drop(columns=sid).median(axis=1)
        a = Wd[sid].rolling(12 * RPH, center=True, min_periods=4 * RPH).mean()
        b = ref.rolling(12 * RPH, center=True, min_periods=4 * RPH).mean()
        lr = np.log((a + 0.5) / (b + 0.5))
        i, size, step = find_step(lr.values, 48 * RPH)
        if i is None or abs(size) < math.log(1.5) or abs(size) < 4 * mad(step):
            continue
        i = refine(np.log((Wd[sid].values + 0.5) / (ref.values + 0.5)), i, 24 * RPH)
        ok = Wd[sid].notna() & ref.notna()
        x, y = Wd[sid].where(ok), ref.where(ok)
        rl = x.iloc[:i].sum() / max(y.iloc[:i].sum(), 1e-9)
        rr = x.iloc[i:].sum() / max(y.iloc[i:].sum(), 1e-9)
        if rl <= 0 or rr <= 0:
            continue
        wrong = "later" if abs(math.log(rr)) >= abs(math.log(rl)) else "earlier"
        f = rl / rr if wrong == "later" else rr / rl
        meaning = ""
        for u, name in WIND_UNITS.items():
            if abs(math.log(max(f, 1 / f) / u)) < 0.08:
                f, meaning = (u if f > 1 else 1 / u), f" ({name})"
        valid = Wd[sid].dropna().index
        col = S[sid].columns.get_loc("wind_kmh")
        if wrong == "later":
            t0, t1 = Wd.index[i], valid[-1]
            S[sid].iloc[i:, col] *= f
        else:
            t0, t1 = valid[0], Wd.index[i - 1]
            S[sid].iloc[:i, col] *= f
        add(
            sid,
            "wind_kmh",
            t0,
            t1,
            "wind speed scale changed",
            "correct",
            f"Against the other stations this wind sensor reads {rl:.2f} of normal before {fmt(Wd.index[i])} and "
            f"{rr:.2f} after, a constant factor, so multiply this period by {f:.2f}{meaning}.",
        )


def check_rain(S):
    R = matrix(S, "rain_mm")
    if R.shape[1] < 4:
        return
    win = 12 * RPH
    for sid in R.columns:
        ref = R.drop(columns=sid).median(axis=1)
        me = R[sid]
        refs = ref.rolling(win, min_periods=win // 2).sum()
        mes = me.rolling(win, min_periods=win // 2).sum()
        under = ((refs >= 8) & (mes <= 0.15 * refs)).fillna(False)
        eps = []
        for a, b in runs_of_true(under, tol=RPH):
            lo = max(a - win + 1, 0)
            nz = np.where(ref.values[lo : a + 1] > 0)[0]
            eps.append((lo + (nz[0] if len(nz) else 0), b))
        spike = ((me >= 5.0) & (ref <= 0.2)).fillna(False)
        used = set()
        rain_col = S[sid].columns.get_loc("rain_mm")

        def mask(a, b):
            S[sid].iloc[a : b + 1, rain_col] = np.nan

        for sa, sb in runs_of_true(spike, tol=3):
            dump = me.iloc[sa : sb + 1].sum()
            prev = [(k, ab) for k, ab in enumerate(eps) if ab[1] < sa and sa - ab[1] <= 14 * 24 * RPH]
            deficit = sum(ref.iloc[a : b + 1].sum() - me.iloc[a : b + 1].sum() for _, (a, b) in prev)
            if prev and deficit > 0 and dump >= 0.4 * deficit:
                a0 = min(a for _, (a, b) in prev)
                tot_me = me.iloc[a0 : sb + 1].sum()
                tot_ref = R.drop(columns=sid).iloc[a0 : sb + 1].sum().median()
                add(
                    sid,
                    "rain_mm",
                    R.index[a0],
                    R.index[sb],
                    "blocked rain gauge, then dump",
                    "exclude",
                    f"The gauge caught {deficit:.0f} mm less than its neighbours in {len(prev)} rainy spell(s), then logged "
                    f"{dump:.1f} mm in {(sb - sa + 1) * 10} min while neighbours were dry (funnel emptying); the window total "
                    f"{tot_me:.1f} mm is close to the neighbours' {tot_ref:.1f} mm, so only the timing is lost.",
                )
                mask(a0, sb)
                used |= {k for k, _ in prev}
            else:
                add(
                    sid,
                    "rain_mm",
                    R.index[sa],
                    R.index[sb],
                    "rain burst with dry neighbours",
                    "exclude",
                    f"{dump:.1f} mm in {(sb - sa + 1) * 10} min while the other stations recorded none; not real rain.",
                )
                mask(sa, sb)
        for k, (a, b) in enumerate(eps):
            if k in used:
                continue
            add(
                sid,
                "rain_mm",
                R.index[a],
                R.index[b],
                "rain gauge not catching rain",
                "exclude",
                f"Neighbours caught a median {ref.iloc[a : b + 1].sum():.1f} mm in this spell and this gauge only {me.iloc[a : b + 1].sum():.1f} mm.",
            )
            mask(a, b)


def check_temp_bias(S):
    T, G = matrix(S, "temp_c"), matrix(S, "ghi_wm2")
    if T.shape[1] < 4:
        return
    gref = G.median(axis=1)
    sun, night = gref > 300, gref <= 0
    days = T.index.normalize()
    for sid in T.columns:
        d = T[sid] - T.drop(columns=sid).median(axis=1)
        d = d - d[night].median()
        use = sun & d.notna()
        num = (d[use] * gref[use]).groupby(days[use]).sum()
        den = (gref[use] ** 2).groupby(days[use]).sum()
        cnt = gref[use].groupby(days[use]).size()
        k = (num / den)[cnt >= 2 * RPH]
        if len(k) < 20:
            continue
        vals = k.values
        best_i, best_sse = None, float("inf")
        for idx in range(4, len(vals) - 4):
            l, r = vals[:idx], vals[idx:]
            sse = np.sum((l - np.median(l)) ** 2) + np.sum((r - np.median(r)) ** 2)
            if sse < best_sse:
                best_sse, best_i = sse, idx
        kl, kr = float(np.median(vals[:best_i])), float(np.median(vals[best_i:]))
        noise = max(0.5 * (mad(vals[:best_i]) + mad(vals[best_i:])), 1e-6)
        if (kr - kl) < 0.0015 or (kr - kl) / noise < 2.5:
            continue
        valid = T[sid].dropna().index
        add(
            sid,
            "temp_c",
            k.index[best_i],
            valid[-1],
            "sun-dependent temperature bias",
            "exclude",
            f"From this day daytime readings run warmer than the neighbours by about {(kr - kl) * 800:.1f} C at 800 W/m2 "
            f"and the gap grows with sunlight (nights are fine), pointing to solar heating/reflection on the shield; "
            f"exclude the daytime values.",
        )


# ----------------------------------------------------------------- D. metadata and things that are real
def check_positions(st, gps_by, S):
    if st is None:
        return
    for sid, (g, alts) in gps_by.items():
        if sid not in st.index or len(g) == 0 or sid not in S:
            continue
        lat, lon = g.lat.median(), g.lon.median()
        la0, lo0 = float(st.lat[sid]), float(st.lon[sid])
        dx = (lon - lo0) * 111.32 * math.cos(math.radians(lat))
        dy = (lat - la0) * 110.57
        dkm = math.hypot(dx, dy)
        t0, t1 = S[sid].index[0], S[sid].index[-1]
        if dkm > 1:
            add(
                sid,
                "metadata",
                t0,
                t1,
                "station position wrong",
                "correct",
                f"stations.csv gives ({la0}, {lo0}) but the GPS fixes sit at ({lat:.4f}, {lon:.4f}), {dkm:.1f} km away; use the GPS position.",
            )
        if alts and "elevation_m" in st and abs(np.median(alts) - float(st.elevation_m[sid])) > 100:
            add(
                sid,
                "metadata",
                t0,
                t1,
                "station elevation wrong",
                "correct",
                f"stations.csv gives {st.elevation_m[sid]} m but GPS altitude is {np.median(alts):.0f} m.",
            )


def check_storms(S):
    R = matrix(S, "rain_mm")
    if R.shape[1] < 4:
        return
    daily = R.resample("D").sum(min_count=RPH * 12)
    for sid in daily.columns:
        for day, v in daily[sid].items():
            if v >= 15:
                n = int((daily.drop(columns=sid).loc[day] >= 8).sum())
                if n >= 3:
                    add(
                        sid,
                        "rain_mm",
                        day,
                        day + pd.Timedelta(hours=23, minutes=50),
                        "heavy rain day (real)",
                        "keep",
                        f"{v:.1f} mm in one day looks extreme, but {n} other stations also had 8 mm or more that day, so it is a real storm.",
                    )


# ----------------------------------------------------------------- main
def main(pack):
    global STEP, RPH
    st, raw = load_pack(pack)
    if not raw:
        sys.exit(f"no data/*.csv files found in {pack}")
    diffs = pd.concat([d.timestamp_utc.diff().dropna() for d in raw.values()])
    STEP = diffs[diffs > pd.Timedelta(0)].mode().iloc[0]
    RPH = max(1, int(round(pd.Timedelta(hours=1) / STEP)))

    gps_by = {sid: read_gps(os.path.join(pack, "gps", sid + ".nmea")) for sid in raw}
    S = {}
    for sid, df in raw.items():
        try:
            S[sid] = fix_time(sid, df, gps_by[sid][0])
        except Exception as e:  # noqa
            print(f"warning: time check failed for {sid}: {e}", file=sys.stderr)
    lo = min(d.index.min() for d in S.values())
    hi = max(d.index.max() for d in S.values())
    grid = pd.date_range(lo, hi, freq=STEP)
    S = {sid: d.reindex(grid) for sid, d in S.items()}

    for sid in S:
        safe(check_limits, sid, S[sid])
        safe(check_sentinels, sid, S[sid])
    for sid in S:
        safe(check_stuck, sid, S[sid], S)
    safe(check_pressure, S, st)
    safe(check_wind, S)
    safe(check_rain, S)
    safe(check_temp_bias, S)
    safe(check_positions, st, gps_by, S)
    safe(check_storms, S)

    cols = ["station_id", "channel", "start_utc", "end_utc", "issue", "action", "note"]
    out = pd.DataFrame(FLAGS, columns=cols).sort_values(["station_id", "start_utc", "channel"])
    out.to_csv("flags.csv", index=False)
    print(f"wrote flags.csv with {len(out)} flags")
    print(out.groupby(["station_id", "action"]).size().unstack(fill_value=0).to_string())


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python check.py <pack_folder>")
    main(sys.argv[1])