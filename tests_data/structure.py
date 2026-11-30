"""Structural checks, run on true UTC times (after the clock check).

- clock offsets found against GPS            -> correct timestamp_utc
- rows with unreadable timestamps            -> exclude all
- exact duplicate rows (same time, same data) -> exclude the later copy
- conflicting duplicates (same time, different data) -> exclude both
- gaps against the expected 10-minute grid  -> exclude all (no rows exist)
- unreadable / empty values                  -> exclude that channel
"""
import pandas as pd

from .clock import clock_segments, assign_true_time
from .flags import Flag, fmt


def _runs(times: pd.DatetimeIndex, step: pd.Timedelta):
    """Group sorted timestamps into contiguous runs -> list of (first, last, count)."""
    if len(times) == 0:
        return []
    s = pd.Series(times)
    grp = (s.diff() != step).cumsum()
    return [(g.iloc[0], g.iloc[-1], len(g)) for _, g in s.groupby(grp)]


def _lines(lines) -> str:
    lines = sorted(int(x) for x in lines)
    if lines[-1] - lines[0] + 1 == len(lines):
        return f"{lines[0]}-{lines[-1]}" if len(lines) > 1 else str(lines[0])
    return ", ".join(map(str, lines[:5])) + (" ..." if len(lines) > 5 else "")


def interval_of(st) -> pd.Timedelta:
    m = st.meta.get("logger_interval_min")
    if m is not None and not pd.isna(m) and m > 0:
        return pd.Timedelta(minutes=float(m))
    d = st.data.logged.sort_values().diff().dropna()
    return d.mode().iloc[0] if not d.empty else pd.Timedelta(minutes=10)


def fix_clock(st, flags):
    """Adds a true-UTC column 't' to st.data and flags clock offsets."""
    interval = interval_of(st)
    segs = clock_segments(st.gps)
    true, spans = assign_true_time(st.data, segs, interval)
    st.data = st.data.reset_index(drop=True)
    st.data["t"] = true.values
    st.clock_spans = spans
    for seg, a, b in spans:
        if seg.offset_min == 0:
            continue
        hours = seg.offset_min / 60
        ahead = "ahead of" if seg.offset_min > 0 else "behind"
        size = f"{abs(hours):g} h" if seg.offset_min % 60 == 0 else f"{abs(seg.offset_min)} min"
        fix = f"subtract {size} from" if seg.offset_min > 0 else f"add {size} to"
        rows = st.data.iloc[a:b + 1]
        flags.append(Flag(
            st.id, "timestamp_utc", rows.t.iloc[0], rows.t.iloc[-1],
            f"logger clock {size} {ahead} UTC", "correct",
            f"{seg.n} checksum-valid GPS fixes (NMEA lines {seg.first_line}-{seg.last_line}) show the "
            f"logger clock {size} {ahead} GPS UTC from CSV line {int(rows.line.iloc[0])} "
            f"(logged {fmt(rows.logged.iloc[0])}) to line {int(rows.line.iloc[-1])}; {fix} these "
            f"timestamp_utc values (and the logger timestamps in the NMEA file, not the GPS times inside the sentences)."))
    return interval


def check_structure(st, network_start, network_end, interval, flags):
    d = st.data
    if len(d) == 0:
        flags.append(Flag(st.id, "all", network_start, network_end, "no data file", "exclude",
                          "The station is listed in stations.csv but the pack has no data file for it; "
                          "there are no readings to use."))
        return
    bad_t = d[d.t.isna()]
    for _, r in bad_t.iterrows():
        flags.append(Flag(st.id, "all", None, None, "unreadable timestamp", "exclude",
                          f"CSV line {int(r.line)} has a timestamp that cannot be read; the row cannot be placed in time."))
    d = d[d.t.notna()]

    off_grid = d[(d.t - network_start) % interval != pd.Timedelta(0)]
    if len(off_grid):
        flags.append(Flag(st.id, "all", off_grid.t.min(), off_grid.t.max(), "timestamps off the logging grid",
                          "exclude", f"{len(off_grid)} rows (lines {_lines(off_grid.line)}) are not on the "
                          f"{interval} grid, so they do not match any logging interval."))

    # duplicates
    dup = d[d.t.duplicated(keep=False)]
    if len(dup):
        chans = st.channels
        exact_later, conflict = [], []
        for t, g in dup.groupby("t"):
            vals = g[chans].astype(float)
            first = vals.iloc[0]
            same = ((vals == first) | (vals.isna() & first.isna())).all(axis=1)
            if same.all():
                exact_later.append(g.iloc[1:])
            else:
                conflict.append(g)
        if exact_later:
            e = pd.concat(exact_later)
            originals = dup[~dup.index.isin(e.index)]
            for a, b, n in _runs(pd.DatetimeIndex(sorted(e.t)), interval):
                rows = e[(e.t >= a) & (e.t <= b)]
                orig = originals[(originals.t >= a) & (originals.t <= b)]
                latest_line = d.loc[d.t == d.t.max(), "line"].min()
                where = (f", appended after the last row ({fmt(d.t.max())})"
                         if rows.line.min() > latest_line else "")
                flags.append(Flag(st.id, "all", a, b, "duplicated rows", "exclude",
                                  f"CSV lines {_lines(rows.line)} are exact copies of lines {_lines(orig.line)}{where}; "
                                  f"exclude the {n} copies and keep the originals."))
        if conflict:
            c = pd.concat(conflict)
            for a, b, n in _runs(pd.DatetimeIndex(sorted(c.t.unique())), interval):
                rows = c[(c.t >= a) & (c.t <= b)]
                flags.append(Flag(st.id, "all", a, b, "conflicting rows for the same time", "exclude",
                                  f"{n} timestamps appear more than once with different values (lines "
                                  f"{_lines(rows.line)}) and the clock check could not explain them; neither copy can be trusted."))

    # gaps against the network-wide grid
    grid = pd.date_range(network_start, network_end, freq=interval)
    missing = grid.difference(pd.DatetimeIndex(d.t.unique()))
    gps_t = st.gps.gps_time.dropna() if not st.gps.empty else pd.Series(dtype="datetime64[ns]")
    for a, b, n in _runs(missing, interval):
        hours = n * interval / pd.Timedelta(hours=1)
        gps_n = int(((gps_t >= a) & (gps_t <= b)).sum())
        gps_note = ("the GPS file has no sentences in this interval either" if gps_n == 0
                    else f"the GPS file still has {gps_n} sentences here, so the logger was running")
        flags.append(Flag(st.id, "all", a, b, "missing data", "exclude",
                          f"No rows exist for {n} intervals ({hours:.1f} h); {gps_note}. Nothing can be "
                          f"recovered from the pack."))

    # unreadable values per channel
    for c in st.channels:
        bad = d[d[c].isna()]
        for a, b, n in _runs(pd.DatetimeIndex(sorted(bad.t.unique())), interval):
            flags.append(Flag(st.id, c, a, b, "missing or unreadable value", "exclude",
                              f"{n} rows have an empty or non-numeric {c}."))
