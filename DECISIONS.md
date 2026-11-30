# Decisions: Spring Weather Network QC

## 01. The Visit
**Target station:** S03 - Valley Library

* The temperature sensor has a real hardware problem. It showed `-40 °C` and `85 °C` error values as late as 8 April.
* In March it was stuck at `6.5 °C` for 80 hours.
* The volunteer wrote "All good", but the data says it is not.
* First, the technician should check the sensor wire, connector and radiation shield for loose wires, water or rust.
* Then compare the logger with a handheld thermometer. If it still jumps or freezes, change the probe.

**Why S03 and not the second best (S02)?**

* S02 has a pressure board swapped without calibration, but it is off by a steady `+6.7 hPa`.
* We can fix S02 in code now and calibrate on the next visit.
* S06 (wrong clock) and S07 (wrong wind units) can also be fixed in code.
* Bad temperature data from S03 cannot be fixed later in code.

## 02. Least Certain Call
**The call:** I did not flag S04's daytime temperature after 15 March.

* **For flagging:** Volunteers painted the fence white on 15 March. After that, S04 daytime temperature was about `1.7 °C` warmer than nearby stations. Night temperature stayed normal.
* **Against flagging:** `1.7 °C` is small. When I made my checker more sensitive, it gave false alarms on S01 and S06.
* **What would settle it:** Take a shaded handheld thermometer to S04 on a sunny afternoon and compare it with the station reading.

## 03. Where the AI Was Wrong
**First: false alarm on S01**

* The AI's temperature check said S01 was cooler than neighbours by about `5.4 °C` and told me to exclude the daytime values.
* This was wrong. S01 is at `2913 m`, so cooler is normal.
* I changed the check to look for warming only and added a noise check.

**Second: missed the S07 wind swap**

* The AI's wind check used a 12-hour window and a very strict threshold, so it missed the drop after the 26 March swap.
* My earlier script showed the wind ratio fall from `1.04` to `0.28` (about `1 / 3.6`, so m/s instead of km/h).
* I changed to a 48-hour window and a lower threshold, and it caught S07.

## 04. Next Year (500 Stations)
**What to change**

* Do not compare each station with the median of all stations.
* Compare it only with its nearest 5-10 neighbours at similar height.
* Add High / Medium / Low priority and run daily on new data.

**What to drop**

* Drop the `keep` flags (like real storms) from the alert list. Just log them.
* Across 500 stations they make many useless rows that hide broken sensors.
* Drop weak daytime temperature alerts unless they last at least two sunny weeks.

**What to refuse to automate**

* Deleting or overwriting the raw CSV files.
* Applying fixes (like wind × `3.6` or subtracting pressure) without a human check.
* Sending a technician. The code ranks problems, and a person decides.

## 05. By Hand: Solar Noon at S04 (20 March 2025)

* S04 longitude is `-105.146°` (West).
* Earth turns `15°` per hour, so `105.146 / 15 = 7.01 hours`.
* Mean solar noon in UTC is `12:00 + 7:01 = 19:01 UTC`.
* On 20 March the Equation of Time is about `-7.5 minutes`, so add 7.5 min.
* Solar noon is about **19:08 UTC**.

**Why this is useful:** The highest sunlight (`ghi_wm2`) should come near `19:08 UTC`. If the peak comes at `13:10 UTC` (like S06 after the battery swap), the clock is 6 hours behind.