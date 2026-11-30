"""python -m checker <pack folder>   ->   writes ./flags.csv"""
import sys
import warnings
from pathlib import Path

import pandas as pd

from .flags import write_flags
from .gps_meta import check_position, gps_health
from .coverage import unavailable
from .loader import load_pack
from .network import Network
from .single import run_single_station
from .cross import run_cross_station
from .structure import check_structure, fix_clock


def run(pack, out="flags.csv"):
    stations = load_pack(pack)
    flags = []

    # 1. clock first: every later check works on true UTC
    intervals = {sid: fix_clock(st, flags) for sid, st in stations.items()}

    # 2. the network's expected period: first to last true timestamp across all stations
    all_t = pd.concat([st.data.t for st in stations.values() if "t" in st.data]).dropna()
    start, end = all_t.min(), all_t.max()

    for sid, st in stations.items():
        check_structure(st, start, end, intervals[sid], flags)
        check_position(st, flags, start, end)

    # 3. measurement checks on clean, true-UTC series
    net = Network(stations)
    with warnings.catch_warnings():
        # a station with no neighbours (or a fully excluded stretch) gives empty
        # references; those comparisons are skipped, the warning adds nothing
        warnings.filterwarnings("ignore", message="Mean of empty slice", category=RuntimeWarning)
        run_single_station(net, flags)
        run_cross_station(net, flags)

    write_flags(flags, out)

    print(f"Checked {len(stations)} stations, {start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M} UTC.")
    for sid, st in stations.items():
        h = gps_health(st)
        extra = f"; {'; '.join(st.problems)}" if st.problems else ""
        print(f"  {sid}: {len(st.data)} rows, GPS {h.get('sentences', 0)} sentences, "
              f"{h.get('bad_checksum', 0)} failed checksum (ignored), "
              f"{h.get('rmc_no_fix', 0)} RMC without fix{extra}")
    skipped = unavailable(stations)
    if skipped:
        print("Checks NOT run (absence of a flag here does not mean the data is fine):")
        for sid, what, why in skipped:
            print(f"  {sid}: {what}: {why}")
    print(f"Wrote {len(flags)} flags to {Path(out).resolve()}")
    run.skipped = skipped
    return flags


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        sys.exit("usage: python -m checker <pack folder>")
    if not (Path(argv[0]) / "stations.csv").exists():
        sys.exit(f"{argv[0]} does not look like a data pack (no stations.csv)")
    run(argv[0])


if __name__ == "__main__":
    main()
