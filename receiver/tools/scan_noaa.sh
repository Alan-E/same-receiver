#!/bin/sh
# Scan the 7 NOAA Weather Radio channels and print signal over noise floor.
# Usage: scan_noaa.sh [gain]
GAIN=${1:-36.4}
rtl_power -f 162.375M:162.575M:2.5k -g "$GAIN" -i 10 -1 /tmp/noaa-scan.csv 2>/dev/null
python3 - <<'PY'
import csv, statistics
bins = []
for r in csv.reader(open("/tmp/noaa-scan.csv")):
    lo, step = float(r[2]), float(r[4])
    bins += [(lo + i * step, float(v)) for i, v in enumerate(r[6:])]
floor = statistics.median(v for _, v in bins)
print("noise floor %.1f dB" % floor)
for ch in (162.400, 162.425, 162.450, 162.475, 162.500, 162.525, 162.550):
    peak = max(v for f, v in bins if abs(f - ch * 1e6) <= 5000)
    print("%.3f MHz  %+.1f dB over floor" % (ch, peak - floor))
PY
