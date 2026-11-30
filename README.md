Ajay Borse
<borseajay266@gmail.com>
<your-unlisted-video-link>
Run: python check.py <pack_folder>

# Ridgeline Weather Network — Data Quality Checker

Automated quality-control tool for volunteer weather-station data packs (`stations.csv`, `data/*.csv`, `gps/*.nmea`). It writes `flags.csv` into the current working directory and works on any pack in the same format without hardcoding station names or dates.

## Setup & Usage
```bash
pip install pandas numpy
python check.py /path/to/data_pack
