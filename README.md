**Ajay Borse**  
- **College Mail:** <1272250586@mitwpu.edu.in>  
- **Personal Mail:** <borseajay266@gmail.com>  
- **Video Link:** <https://drive.google.com/file/d/1VUfR_bGA6-xpCoJYX_vAg8NT4a0O7U8u/view?usp=sharing>  
- **Run:** `python check.py <path-to-pack-folder>`

# Weather network checker

Reads a weather data pack (`stations.csv`, `data/<id>.csv`, `gps/<id>.nmea`) and writes
`flags.csv` into the folder you run it from. Each row in `flags.csv` names a station, a channel
and a time range, says what is wrong, and gives an action (`exclude`, `correct` or `keep`) with
one sentence of evidence. The checker only reads the pack. It never changes the original files,
and every `correct` row says how to fix the value.

## How to run

Needs Python 3 with pandas and NumPy, both free (tested with Python 3.14).

```bash
pip install pandas numpy
python check.py <path-to-pack-folder>
```

The pack folder is the one that contains `stations.csv`. `check.py` works from any folder, so
`flags.csv` lands wherever you run the command. Example:

```bash
python check.py "C:\Users\DELL\Downloads\ridgeline_data_pack (2)"
```

The console prints the total number of flags written and a summary table of actions (`correct`,
`exclude`, `keep`) per station. If any individual check hits an unexpected error on an unseen
pack, it prints a warning to `stderr` and continues so the rest of the checks still finish.

Synthetic test pack (the real data is not needed):

```bash
python make_test_pack.py
python check.py fake_pack
```

The real data pack and `fake_pack/` are not in this repository (see `.gitignore`).

## How it works

The checks run in this order. Each stage works on the cleaned output of the stage before it,
and excluded readings are masked as `NaN` so the same fault is not flagged twice. No station
ID, date, or fault size from this pack is hardcoded. Every step, factor, and start time is
measured from the data each time it runs. The maintenance log is not read.

### 1. Logger clock & file structure (`read_gps`, `row_offsets`, `fix_time`)
- **NMEA checksums:** Only `$GPRMC` (status `A`) and `$GPGGA` sentences that pass their XOR
  checksum are used.
- **Clock offset:** Compares logger timestamps against GPS UTC time, rounded to whole minutes.
  Offsets under 5 minutes are ignored as normal logger jitter. Where the clock jumps or drifts,
  the affected rows are shifted back to true UTC → `correct` on `all` (e.g., "add 6.00 h to
  every timestamp in this period"). All later checks use the corrected timestamps.
- **Duplicate rows:** Exact or differing repeated timestamps after sorting → `exclude` the
  extra copy and keep the first copy. The note states whether the values are identical.
- **Gaps:** Missing 10-minute intervals of 3 or more rows in a row → `exclude` on `all`.

### 2. Single-station checks (`check_limits`, `check_sentinels`, `check_stuck`)
- **Physical limits:** Values outside physically possible bounds (e.g., `rh_pct` outside
  `0–100%`, `temp_c` outside `-60` to `60 °C`, negative rain) → `exclude` across the faulty
  window.
- **Sensor error codes (sentinels):** Exact known digital fault values (`-40`, `85`, `125`,
  `-127` for temperature when more than `10 °C` away from neighbouring readings; `-9999`,
  `-999`, `9999`, `999.9` on any channel) → `exclude`.
- **Stuck sensor:** Identical repeated readings for 6+ hours → `exclude`.
  - Calm wind (`0 km/h`) is only flagged if it lasts 12+ hours while other stations average
    `>= 5 km/h`.
  - Humidity at `100%` is checked against neighbours: if neighbours are also `>= 90%`, it is
    marked `keep` (real fog/rain); otherwise, 6+ hours stuck at `100%` → `exclude`.

### 3. Comparing with other stations (`check_pressure`, `check_wind`, `check_rain`, `check_temp_bias`)
Each station is compared against the **median of the other stations** (requires at least 4
stations in the pack):

- **Pressure step (`check_pressure`):** Finds persistent level jumps (`>= 1.5 hPa` and
  `>= 8 × MAD`) in the station's residual against neighbours, refines the exact split point with
  least squares, and checks both sides against the standard-atmosphere pressure for the
  station's elevation to identify which side is wrong → `correct` with the exact offset to add.
- **Wind speed scale change (`check_wind`):** Tracks the log-ratio of each station's rolling
  wind speed against the network median over a 48-hour window (`>= 1.5×` change and
  `>= 4 × MAD`), refines the split point, and checks if the factor matches a common unit mix-up
  (`3.6` for m/s, `1.609` for mph, `1.852` for knots) → `correct` with the multiplier.
- **Rain gauge (`check_rain`):**
  - **Blocked + dump:** Looks for 12-hour spells where neighbours record `>= 8 mm` while the
    station records `<= 15%` of that, followed by a burst of `>= 5 mm` in 10 minutes while
    neighbours are dry (`<= 0.2 mm`) → `exclude` the whole blocked-to-dump window.
  - **Standalone burst or under-catch:** Flagged separately as `exclude`.
- **Sun-dependent temperature bias (`check_temp_bias`):** Regresses daytime (`GHI > 300 W/m²`)
  temperature residuals against sunlight after removing the nighttime baseline, then uses a
  global least-squares split with a MAD noise check to catch sustained daytime warming →
  `exclude`.

### 4. Metadata & real weather (`check_positions`, `check_storms`)
- **Station position & elevation:** Compares `stations.csv` against median GPS fixes. A
  position error `> 1 km` or elevation error `> 100 m` → `correct` on `metadata`.
- **Real heavy rain (`check_storms`):** Days with `>= 15 mm` where at least 3 other stations
  also recorded `>= 8 mm` → `keep` (confirmed real storm).

## What the tests show, and what they do not

`make_test_pack.py` generates a synthetic pack (`fake_pack/`) with planted faults so `check.py`
can be tested independently of the real dataset. Running `check.py fake_pack` confirms the
pipeline runs end-to-end without hardcoded station IDs or dates.

**Limitations:** Passing on this pack and `fake_pack` does not guarantee zero false alarms on
every unseen network. Networks with much higher noise, fewer than 4 stations, or very gradual
sensor drift may need adjusted thresholds.

## What I did not get to

- **Maintenance log not used:** All flags come strictly from the sensor and GPS data.
- **Subtle daytime warm bias (S04 after 15 March):** Kept the noise threshold strict in
  `check_temp_bias` to avoid false alarms on healthy stations (S01, S06), so S04's mild
  `+1.7 °C` post-paint warming is discussed in `DECISIONS.md` instead of auto-flagged.
- **Not checked:**
  - wind direction against neighbouring stations;
  - slow, gradual sensor drift (only step changes and flatlines are detected);
  - humidity bias against neighbours other than saturation/out-of-range;
  - writing out a separate cleaned copy of the CSV files.
- **Minimum network size:** Cross-station checks require at least 4 stations; on smaller
  packs, only single-station and GPS checks run.

## Files

```
check.py              entry point and all data quality checks
flags.csv             generated flags for the Ridgeline data pack
report.html           one-page printable A4 health report for the coordinator
DECISIONS.md          engineering decisions, AI critique, and hand calculation
make_test_pack.py     generates a synthetic pack (fake_pack/) for testing
plots/                station diagnostic plots (S01.png - S08.png)
ai_logs/              unedited exports of AI chats used during the assignment
```
