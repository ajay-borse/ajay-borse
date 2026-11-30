"""Which checks could not run, and why.

A missing column or too few neighbouring stations must never look like a
clean result, so every check that is skipped is listed in the console output.
"""
EXPECTED = ["temp_c", "rh_pct", "pressure_hpa", "wind_kmh", "wind_dir_deg", "rain_mm", "ghi_wm2"]
MIN_NEIGHBOURS = 2

# check -> (channels this station needs, channel the neighbours need, or None)
CHECKS = {
    "humidity saturation":           (["rh_pct"], "rh_pct"),
    "pressure step vs neighbours":   (["pressure_hpa"], "pressure_hpa"),
    "wind units / sensor change":    (["wind_kmh"], "wind_kmh"),
    "temperature bias in sunshine":  (["temp_c", "ghi_wm2"], "temp_c"),
    "rain gauge blocked / released": (["rain_mm"], "rain_mm"),
    "impossible sunlight":           (["ghi_wm2"], None),
    "sunlight sensor covered":       (["ghi_wm2"], "ghi_wm2"),
}


def _usable(st, ch):
    return ch in st.channels and st.data[ch].notna().any()


def unavailable(stations) -> list:
    """List of (station_id, what could not be checked, why)."""
    out = []
    for sid, st in stations.items():
        if len(st.data) == 0:
            out.append((sid, "everything", "no data file in the pack"))
            continue
        missing = [c for c in EXPECTED if not _usable(st, c)]
        if missing:
            out.append((sid, f"limits / stuck / spike checks on {', '.join(missing)}", "column missing or empty"))
        trusted = st.gps[(st.gps.kind == "RMC") & st.gps.checksum_ok & st.gps.valid] if len(st.gps) else st.gps
        if len(trusted) == 0:
            out.append((sid, "logger clock against GPS", "no checksum-valid GPS fixes"))
            out.append((sid, "station position against GPS", "no checksum-valid GPS fixes"))
        for check, (own, nb) in CHECKS.items():
            lack = [c for c in own if not _usable(st, c)]
            if lack:
                out.append((sid, check, f"no {', '.join(lack)}"))
                continue
            if nb:
                n = sum(1 for o, s in stations.items() if o != sid and _usable(s, nb))
                if n < MIN_NEIGHBOURS:
                    out.append((sid, check, f"only {n} other station(s) with {nb}; need {MIN_NEIGHBOURS}"))
    return out
