# Decisions

## 01. The Technician Visit
I would send the technician to **S03 (Valley Library)**.

**What to check first:**  
First, open the box and check the temperature sensor wire, connector, and radiation shield for any loose wires, water, or rust. Loose connections usually cause digital sensors to throw `-40` and `85` error values.

**What to do in the 1 hour:**
1. **First 15 mins:** Check the cables, terminals, and shield for damage or moisture.
2. **Next 30 mins:** Check the live temperature on the logger against a handheld thermometer. If it still jumps or freezes, replace the temperature probe with a spare one.
3. **Last 15 mins:** Wait for two 10-minute cycles to make sure normal readings are coming through before leaving.

**Why S03 and not the second-best station (S02)?**  
S03 has a real hardware problem that nobody noticed. The volunteer wrote "All good", but the data shows the temperature was stuck at `6.5 °C` for 80 hours in March and gave impossible `-40 °C` and `85 °C` readings as late as 8 April. Once that data is bad, we cannot fix it later in code.  
The second-best choice is **S02 (North Mesa School)**, where the pressure board was swapped without calibration. However, S02's pressure is just off by a steady `+6.7 hPa`, so we can easily fix it in software for now and calibrate it on the next visit. Same with S06 (wrong clock) and S07 (wrong wind units)—those can be fixed in code right now.

---

## 02. My Least Certain Call
The call I am least sure about is **not flagging S04's daytime temperature after 15 March** in `flags.csv`.

* **Evidence that it is a real problem:** On 15 March, volunteers painted the fence and post white. After that day, S04's daytime temperature (when sunlight is strong) became about `1.7 °C` warmer than nearby stations, while night temperatures stayed normal. White paint reflecting sunlight onto the sensor shield makes sense here.
* **Evidence against flagging it:** A `1.7 °C` shift is small compared to normal day-to-day weather differences between stations. When I lowered my checker's threshold to catch S04, it started giving false alarms on healthy stations like S01 and S06.
* **What one thing would settle it:** Taking a handheld, shaded thermometer to S04 on a sunny afternoon and comparing it with the station's temperature reading a few metres away from the white fence.

---

## 03. Where the AI Was Wrong
1. **False alarms from a bad temperature-bias check:**  
   In an early version of `check.py`, the AI wrote a temperature bias check that compared 5-day windows without checking the noise level or whether the bias was warming or cooling. It output flags like: *"S01 daytime readings run cooler than the neighbours by about 5.4 C at 800 W/m2... exclude the daytime values."*  
   I noticed this was wrong because S01 is at high elevation (`2913 m`), so being cooler is normal, and the maintenance log showed no shield issue at S01 or S06. I fixed it by checking for warming only and adding a proper noise check.
2. **Missing the S07 wind sensor swap:**  
   The AI's first `check_wind` function used a 12-hour window with a very strict `8 * mad(step)` threshold. Because of that, it completely missed S07's wind speed dropping after the anemometer swap on 26 March. I noticed because my earlier exploration script already showed S07's wind ratio dropped from `1.04` to `0.28` (basically `1 / 3.6`, meaning m/s instead of km/h). I widened the window to 48 hours and lowered the threshold to `4 * mad(step)` so it caught S07 cleanly.

---

## 04. Scaling to 500 Stations Next Year
If this script has to run on its own for 500 stations:
* **What I would change:** Instead of comparing each station to the median of all stations, I would only compare it to its **nearest 5–10 neighbours** at a similar elevation. I would also add priority levels (like High / Medium / Low) and run the script daily on new data instead of re-reading 6 weeks of files every time.
* **What I would drop:** I would stop sending `keep` flags (like real storms) to the alert list—just log them in the background. I would also drop weak daytime temperature-bias alerts unless the pattern stays consistent for at least two sunny weeks.
* **What I would refuse to automate:**  
  1. Deleting or overwriting the original raw CSV files.  
  2. Automatically applying calibration fixes (like multiplying wind by `3.6` or subtracting pressure) without a human checking it first, because a blind fix can hide a broken sensor.  
  3. Automatically sending a technician out—the code should rank the problems, and a person should decide where to send them.

---

## 05. By Hand: Solar Noon at S04 on 20 March 2025
* S04 longitude from `stations.csv` = `-105.146°` (West)
* The Earth rotates `15°` every hour (`360° / 24 hours`).
* Time difference from UTC (0°):  
  `105.146 / 15 = 7.01 hours` (about 7 hours and 1 minute behind UTC).
* Mean solar noon in UTC:  
  `12:00 + 7:01 = 19:01 UTC`
* On 20 March, the sun is about `7 to 8 minutes` slow (Equation of Time is around `-7.5 minutes`), so we add ~7.5 minutes:  
  `19:01 + 0:07.5 ≈ 19:08 UTC`

**Why this is useful here:**  
It gives us a simple way to check if a station's clock is right even without GPS. On a sunny day, the highest sunlight (`ghi_wm2`) should happen right around `19:08 UTC`. If the sunlight peak suddenly happens at `13:10 UTC` (like at S06 after the battery swap), we immediately know the clock is 6 hours behind UTC.