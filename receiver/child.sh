#!/bin/sh
# samedec child: dump env, save the alert audio as MP3
ts=$(date +%s)
env | grep '^SAMEDEC_' | sort > /out/alert-$ts.env
lame --quiet -r -s 48 --bitwidth 16 --signed --little-endian -m m -b 48 - /out/alert-$ts.mp3
