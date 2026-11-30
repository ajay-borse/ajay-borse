"""The flags.csv row format required by the brief."""
import csv
from dataclasses import dataclass, asdict

import pandas as pd

COLUMNS = ["station_id", "channel", "start_utc", "end_utc", "issue", "action", "note"]
ACTIONS = {"exclude", "correct", "keep"}


def fmt(t) -> str:
    return "" if t is None or pd.isna(t) else pd.Timestamp(t).strftime("%Y-%m-%d %H:%M")


@dataclass
class Flag:
    station_id: str
    channel: str
    start_utc: object
    end_utc: object
    issue: str
    action: str
    note: str

    def __post_init__(self):
        if self.action not in ACTIONS:
            raise ValueError(f"bad action {self.action!r}")

    def row(self) -> dict:
        r = asdict(self)
        r["start_utc"], r["end_utc"] = fmt(self.start_utc), fmt(self.end_utc)
        return r


def write_flags(flags, path) -> None:
    rows = sorted((f.row() for f in flags), key=lambda r: (r["station_id"], r["start_utc"], r["channel"]))
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
