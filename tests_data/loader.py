"""Read a data pack: stations.csv, data/<id>.csv and gps/<id>.nmea.

Nothing here judges the data. Unparseable values become NaN/NaT so the
checks can report them; each row keeps its file line number for evidence.
"""
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

TIME_COL = "timestamp_utc"


@dataclass
class Station:
    id: str
    meta: dict                 # the station's row from stations.csv ({} if absent)
    data: pd.DataFrame         # line, logged (Timestamp), one column per channel
    channels: list             # measurement column names, in file order
    gps: pd.DataFrame          # one row per NMEA sentence (see parse_nmea)
    problems: list = field(default_factory=list)  # load-time issues (text)


def nmea_checksum_ok(sentence: str) -> bool:
    """XOR of every character between '$' and '*' must equal the hex after '*'."""
    if not sentence.startswith("$") or "*" not in sentence:
        return False
    body, _, given = sentence[1:].partition("*")
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    return given.strip().upper() == f"{calc:02X}"


def _deg(value: str, hemi: str):
    """NMEA ddmm.mmmm / dddmm.mmmm to signed decimal degrees."""
    if not value or not hemi:
        return None
    v = float(value)
    deg = int(v // 100)
    out = deg + (v - deg * 100) / 60
    return -out if hemi in "SW" else out


def parse_nmea(path: Path) -> pd.DataFrame:
    """Each line is '<logger timestamp>,<NMEA sentence>'.

    Columns: line, logged, kind ('RMC'/'GGA'/other), checksum_ok, gps_time
    (RMC only: date+time from the sentence itself), valid (RMC status A /
    GGA fix quality > 0), lat, lon, alt (GGA only).
    """
    rows = []
    if not path.exists():
        return pd.DataFrame(rows, columns=["line", "logged", "kind", "checksum_ok",
                                           "gps_time", "valid", "lat", "lon", "alt"])
    for n, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not raw.strip():
            continue
        ts, _, sentence = raw.partition(",")
        sentence = sentence.strip()
        f = sentence.split("*")[0].split(",")
        kind = f[0][3:] if len(f[0]) >= 6 else f[0]   # $GPRMC / $GNRMC -> RMC
        rec = dict(line=n, logged=pd.to_datetime(ts, errors="coerce"), kind=kind,
                   checksum_ok=nmea_checksum_ok(sentence), gps_time=pd.NaT,
                   valid=False, lat=None, lon=None, alt=None)
        try:
            if kind == "RMC" and len(f) >= 10:
                rec["valid"] = f[2] == "A"
                if f[1] and f[9]:
                    rec["gps_time"] = pd.to_datetime(f[9] + f[1][:6], format="%d%m%y%H%M%S",
                                                     errors="coerce")
                if rec["valid"]:
                    rec["lat"], rec["lon"] = _deg(f[3], f[4]), _deg(f[5], f[6])
            elif kind == "GGA" and len(f) >= 10:
                rec["valid"] = f[6] not in ("", "0")
                if rec["valid"]:
                    rec["lat"], rec["lon"] = _deg(f[2], f[3]), _deg(f[4], f[5])
                    rec["alt"] = float(f[9]) if f[9] else None
        except ValueError:
            rec["valid"] = False      # malformed numbers: treat as unusable
        rows.append(rec)
    return pd.DataFrame(rows)


def load_pack(folder) -> dict:
    folder = Path(folder)
    meta = pd.read_csv(folder / "stations.csv", dtype=str)
    meta_by_id = {r["station_id"]: r for r in meta.to_dict("records")}
    ids = sorted(set(meta_by_id) | {p.stem for p in (folder / "data").glob("*.csv")})

    stations = {}
    for sid in ids:
        problems = []
        m = dict(meta_by_id.get(sid, {}))
        for k in ("lat", "lon", "elevation_m", "logger_interval_min"):
            if k in m:
                m[k] = pd.to_numeric(m[k], errors="coerce")
        if not m:
            problems.append("station has a data file but no row in stations.csv")

        csv = folder / "data" / f"{sid}.csv"
        if csv.exists():
            df = pd.read_csv(csv, dtype=str, keep_default_na=False)
            channels = [c for c in df.columns if c != TIME_COL]
            out = pd.DataFrame({"line": range(2, len(df) + 2),
                                "logged": pd.to_datetime(df[TIME_COL], format="%Y-%m-%d %H:%M",
                                                         errors="coerce")})
            for c in channels:
                out[c] = pd.to_numeric(df[c].replace("", None), errors="coerce")
        else:
            problems.append("station is in stations.csv but has no data file")
            channels = []
            out = pd.DataFrame({"line": pd.Series(dtype="int64"),
                                "logged": pd.Series(dtype="datetime64[ns]")})

        stations[sid] = Station(sid, m, out, channels, parse_nmea(folder / "gps" / f"{sid}.nmea"),
                                problems)
    return stations
