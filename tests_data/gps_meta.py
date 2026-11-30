"""GPS position and altitude against stations.csv, plus GPS health counts.

Uses only sentences that pass their checksum and report a valid fix. The
median of hundreds of fixes is metres-accurate, while install-sheet typos are
usually kilometres off, so the thresholds are generous.
"""
import math

import pandas as pd

from .flags import Flag

POS_TOL_M = 200      # sheet vs GPS median position
ALT_TOL_M = 50       # sheet elevation vs GPS (GGA) median altitude
MIN_FIXES = 10


def _dist_m(lat1, lon1, lat2, lon2):
    dy = (lat1 - lat2) * 111_320
    dx = (lon1 - lon2) * 111_320 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(dx, dy)


def gps_health(st) -> dict:
    g = st.gps
    if g.empty:
        return dict(sentences=0)
    return dict(sentences=len(g), bad_checksum=int((~g.checksum_ok).sum()),
                rmc=int((g.kind == "RMC").sum()),
                rmc_no_fix=int(((g.kind == "RMC") & ~g.valid & g.checksum_ok).sum()))


def check_position(st, flags, start, end):
    g = st.gps
    if g.empty or not st.meta:
        return
    ok = g[g.checksum_ok & g.valid & g.lat.notna()]
    if len(ok) < MIN_FIXES:
        return
    lat, lon = float(ok.lat.median()), float(ok.lon.median())
    s_lat, s_lon = st.meta.get("lat"), st.meta.get("lon")
    if s_lat is None or pd.isna(s_lat) or pd.isna(s_lon):
        st.lat_used, st.lon_used = lat, lon          # no sheet position: use GPS
    else:
        dist = _dist_m(lat, lon, s_lat, s_lon)
        if dist > POS_TOL_M:
            st.lat_used, st.lon_used = lat, lon      # later sun-position checks use GPS
            lat_off = _dist_m(lat, s_lon, s_lat, s_lon)
            lon_off = _dist_m(s_lat, lon, s_lat, s_lon)
            which = []
            if lat_off > POS_TOL_M:
                which.append(f"lat {s_lat:g} -> {lat:.4f}")
            if lon_off > POS_TOL_M:
                which.append(f"lon {s_lon:g} -> {lon:.4f}")
            flags.append(Flag(
                st.id, "metadata", start, end, "station position wrong in stations.csv", "correct",
                f"The median of {len(ok)} checksum-valid GPS fixes is {dist / 1000:.1f} km from the "
                f"install sheet; in stations.csv correct {' and '.join(which)} (decimal degrees; GPS fixes scatter by only "
                f"{ok.lat.std() * 111_320:.0f} m)."))
    alt = g[g.checksum_ok & g.valid & g.alt.notna()].alt
    elev = st.meta.get("elevation_m")
    if len(alt) >= MIN_FIXES and elev is not None and not pd.isna(elev):
        if abs(alt.median() - elev) > ALT_TOL_M:
            flags.append(Flag(
                st.id, "metadata", start, end, "station elevation wrong in stations.csv", "correct",
                f"The median GPS altitude of {len(alt)} fixes is {alt.median():.0f} m against "
                f"{elev:g} m on the sheet; in stations.csv correct elevation_m to {alt.median():.0f} m."))
