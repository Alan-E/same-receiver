# ha-same-alerts (private, in development)

Off-air NOAA Weather Radio SAME alerts for Home Assistant.

- **receiver/**: container app. RTL-SDR → `rtl_fm` → `samedec`; publishes each alert to MQTT and saves the alert's voice audio as an MP3.
- **custom_components/same_alerts/**: HACS integration. Filter by FIPS county code and event type, entities for active alerts, audio clip links. A blueprint sends phone notifications (Watch = normal, Warning = critical).
- **tools/**: `scan_noaa.sh` finds your local NOAA frequency; `gen_same.py` generates synthetic SAME alerts for testing.

The NOAA frequency is user-configurable.

Not a certified weather radio receiver. Keep at least one other way to receive alerts.

Credits: decoding by [samedec / sameold](https://github.com/cbs228/sameold) (MIT/Apache-2.0).
