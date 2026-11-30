"""Logger clock check against GPS time.

Each GPS line carries two clocks: the logger's timestamp (outside the
sentence) and the receiver's UTC time (inside an RMC sentence). Only RMC
sentences that pass their checksum and report a valid fix are trusted.

offset = logger time - GPS time. A logger writing a sentence a second or two
after it arrives is normal, so offsets are rounded to whole minutes and only
non-zero minutes count as a clock error. A run of at least MIN_RUN
consecutive trusted sentences with the same offset is a "segment"; isolated
disagreements are ignored rather than treated as clock changes.

The CSV rows are then given a true UTC time: each row inherits the offset of
the segment it was recorded in. Where the offset changes, the boundary row is
found in the CSV itself: the first step between consecutive rows that looks
like the clock jump (interval + change in offset) rather than a normal step.
"""
from dataclasses import dataclass

import pandas as pd

MIN_RUN = 3


@dataclass
class Segment:
    offset_min: int            # logger - GPS, whole minutes
    first_gps: pd.Timestamp    # true UTC of first/last trusted sentence in segment
    last_gps: pd.Timestamp
    first_line: int            # NMEA file lines
    last_line: int
    n: int


def trusted_rmc(gps: pd.DataFrame) -> pd.DataFrame:
    if gps.empty:
        return gps
    r = gps[(gps.kind == "RMC") & gps.checksum_ok & gps.valid & gps.gps_time.notna()
            & gps.logged.notna()].copy()
    r["offset_min"] = ((r.logged - r.gps_time).dt.total_seconds() / 60).round().astype(int)
    return r


def clock_segments(gps: pd.DataFrame) -> list:
    r = trusted_rmc(gps)
    if r.empty:
        return []
    runs = (r.offset_min != r.offset_min.shift()).cumsum()
    segs = []
    for _, g in r.groupby(runs, sort=False):
        if len(g) < MIN_RUN:
            continue
        off = int(g.offset_min.iloc[0])
        if segs and segs[-1].offset_min == off:      # same offset resumes after a glitch
            s = segs[-1]
            s.last_gps, s.last_line, s.n = g.gps_time.iloc[-1], int(g.line.iloc[-1]), s.n + len(g)
        else:
            segs.append(Segment(off, g.gps_time.iloc[0], g.gps_time.iloc[-1],
                                int(g.line.iloc[0]), int(g.line.iloc[-1]), len(g)))
    return segs


def assign_true_time(data: pd.DataFrame, segs: list, interval: pd.Timedelta):
    """Return (true UTC Series, list of (segment, first_row_pos, last_row_pos)).

    Rows are positions in file order. With no GPS segments the logger time is
    taken as-is (nothing to check it against).
    """
    logged = data.logged.reset_index(drop=True)
    offs = pd.Series(0, index=logged.index, dtype="int64")
    spans = []
    if not segs or logged.empty:
        return logged.copy(), spans

    start = 0
    for i, seg in enumerate(segs):
        if i + 1 < len(segs):
            nxt = segs[i + 1]
            jump = pd.Timedelta(minutes=nxt.offset_min - seg.offset_min)
            # rows recorded before the change look like true <= nxt.first_gps under
            # this segment's offset; find the jump step at or after the last trusted
            # sentence of this segment.
            last_ok_logged = seg.last_gps + pd.Timedelta(minutes=seg.offset_min)
            pos = start
            while pos < len(logged) and (pd.isna(logged[pos]) or logged[pos] < last_ok_logged):
                pos += 1
            boundary = None
            for k in range(max(pos, start + 1), len(logged)):
                step = logged[k] - logged[k - 1]
                if pd.isna(step):
                    continue
                if abs(step - (interval + jump)) < abs(step - interval):
                    boundary = k
                    break
            if boundary is None:      # change not visible in CSV (e.g. lies in a gap)
                boundary = pos
            end = boundary - 1
        else:
            end = len(logged) - 1
        offs.iloc[start:end + 1] = seg.offset_min
        spans.append((seg, start, end))
        start = end + 1
    true = logged - pd.to_timedelta(offs, unit="min")
    return true, spans
