"""Shared helpers for the measurement checks (stages 4-5).

Every check works on a station's *clean* series: true-UTC index (after the
clock check), one row per timestamp, exact/conflicting duplicates dropped.
Comparisons with other stations always use the median of the others, so one
faulty neighbour cannot drag a reference.
"""
import numpy as np
import pandas as pd

LAPSE_C_PER_M = -0.0065          # standard atmosphere temperature lapse rate
G, RD = 9.80665, 287.05          # gravity, dry-air gas constant


def clean_frame(st) -> pd.DataFrame:
    d = st.data[st.data.t.notna()]
    d = d.drop_duplicates(subset=["t"] + st.channels, keep="first")   # exact copies: keep one
    d = d[~d.t.duplicated(keep=False)]                                # still clashing: drop all
    return d.set_index("t").sort_index()


def runs(mask: pd.Series, max_gap: int = 0, min_len: int = 1):
    """Contiguous True runs of a boolean Series (sorted DatetimeIndex).

    Runs separated by <= max_gap False rows are merged. Returns a list of
    (start, end, n_true) tuples.
    """
    m = mask.fillna(False).to_numpy(bool)
    idx = mask.index
    out, i, n = [], 0, len(m)
    while i < n:
        if not m[i]:
            i += 1
            continue
        j, last, count = i, i, 0
        while j < n and (m[j] or j - last <= max_gap):
            if m[j]:
                last, count = j, count + 1
            j += 1
        if count >= min_len:
            out.append((idx[i], idx[last], count))
        i = last + 1
    return out


def solar_elevation(t: pd.DatetimeIndex, lat: float, lon: float) -> np.ndarray:
    """Sun elevation in degrees (NOAA approximation, ~0.5 deg accurate)."""
    doy = t.dayofyear.to_numpy()
    hr = t.hour.to_numpy() + t.minute.to_numpy() / 60
    g = 2 * np.pi / 365 * (doy - 1 + (hr - 12) / 24)
    eqt = 229.18 * (0.000075 + 0.001868 * np.cos(g) - 0.032077 * np.sin(g)
                    - 0.014615 * np.cos(2 * g) - 0.040849 * np.sin(2 * g))
    decl = (0.006918 - 0.399912 * np.cos(g) + 0.070257 * np.sin(g) - 0.006758 * np.cos(2 * g)
            + 0.000907 * np.sin(2 * g) - 0.002697 * np.cos(3 * g) + 0.00148 * np.sin(3 * g))
    ha = np.radians((hr * 60 + eqt + 4 * lon) / 4 - 180)
    la = np.radians(lat)
    cz = np.sin(la) * np.sin(decl) + np.cos(la) * np.cos(decl) * np.cos(ha)
    return np.degrees(np.arcsin(np.clip(cz, -1, 1)))


def clear_sky_ghi(elev_deg: np.ndarray) -> np.ndarray:
    """Haurwitz clear-sky model: the most sunlight a cloudless sky gives at this sun height."""
    cz = np.sin(np.radians(np.clip(elev_deg, 0, 90)))
    with np.errstate(divide="ignore", over="ignore"):
        out = 1098 * cz * np.exp(-0.057 / np.where(cz > 0, cz, np.nan))
    return np.nan_to_num(out)


class Network:
    """Clean frames for all stations plus neighbour references."""

    def __init__(self, stations, masks=None):
        self.st = stations
        self.f = {sid: clean_frame(s) for sid, s in stations.items() if len(s.data)}
        self.ids = list(self.f)
        self.idx = pd.DatetimeIndex(sorted(set().union(*[f.index for f in self.f.values()])))
        self.masks = masks if masks is not None else {}   # (sid, channel) -> excluded bool Series

    # ---- position (GPS-corrected if the sheet was wrong) ----
    def latlon(self, sid):
        s = self.st[sid]
        return getattr(s, "lat_used", s.meta.get("lat")), getattr(s, "lon_used", s.meta.get("lon"))

    def elev(self, sid):
        return float(self.st[sid].meta.get("elevation_m", np.nan))

    def sun(self, sid):
        lat, lon = self.latlon(sid)
        return pd.Series(solar_elevation(self.f[sid].index, lat, lon), self.f[sid].index)

    # ---- series with already-excluded rows removed ----
    def series(self, sid, ch) -> pd.Series:
        if ch not in self.f[sid]:          # channel absent from this pack: all-missing series
            return pd.Series(np.nan, index=self.idx, dtype=float)
        s = self.f[sid][ch].reindex(self.idx)
        m = self.masks.get((sid, ch))
        if m is not None:
            s = s.mask(m.reindex(self.idx, fill_value=False))
        return s

    def exclude(self, sid, ch, a, b):
        m = self.masks.setdefault((sid, ch), pd.Series(False, index=self.idx))
        m.loc[a:b] = True

    def others(self, sid, ch, transform=None, leave_out=()) -> pd.DataFrame:
        cols = {}
        for o in self.ids:
            if o == sid or o in leave_out or ch not in self.f[o]:
                continue
            s = self.series(o, ch)
            cols[o] = transform(o, s) if transform else s
        return pd.DataFrame(cols, index=self.idx)

    def ref(self, sid, ch, transform=None, min_n=2, leave_out=()) -> pd.Series:
        o = self.others(sid, ch, transform, leave_out)
        if o.shape[1] == 0:                 # single-station pack: no reference exists
            return pd.Series(np.nan, index=self.idx)
        med = o.median(axis=1)
        return med.where(o.notna().sum(axis=1) >= min_n)

    # ---- elevation-aware references ----
    def temp_ref(self, sid, leave_out=()):
        z = self.elev(sid)
        return self.ref(sid, "temp_c", lambda o, s: s + LAPSE_C_PER_M * (z - self.elev(o)), leave_out=leave_out)

    def pressure_ref(self, sid, max_dz=800):
        """Other stations' pressure moved to this station's height (hypsometric equation).
        Stations much higher/lower are left out when enough closer ones exist."""
        z = self.elev(sid)
        near = [o for o in self.ids if o != sid and abs(self.elev(o) - z) <= max_dz]
        use = near if len(near) >= 2 else [o for o in self.ids if o != sid]
        cols = {}
        for o in use:
            if "pressure_hpa" not in self.f[o]:
                continue
            p = self.series(o, "pressure_hpa")
            t = self.series(o, "temp_c").clip(-40, 45).fillna(10) + 273.15
            tm = t + LAPSE_C_PER_M * (z - self.elev(o)) / 2      # mean temperature of the layer
            cols[o] = p * np.exp(-(z - self.elev(o)) * G / (RD * tm))
        o = pd.DataFrame(cols, index=self.idx)
        return o.median(axis=1).where(o.notna().sum(axis=1) >= 2)
