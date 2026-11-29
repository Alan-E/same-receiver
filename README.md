# ha-same-alerts (private, in development)

Off-air NOAA Weather Radio SAME alerts for Home Assistant.

- **receiver/**: container app. RTL-SDR → `rtl_fm` → `samedec`; publishes every decoded alert to MQTT and saves the alert's voice audio as an MP3 served over HTTP.
- **custom_components/same_alerts/**: HACS integration (not written yet). Filter by FIPS county code and event type, entities for active alerts, audio clip links. A blueprint sends phone notifications (Watch = normal, Warning = critical).
- **tools/**: `gen_same.py` generates synthetic SAME alerts for testing.

Not a certified weather radio receiver. Keep at least one other way to receive alerts.

## Receiver

### Find your frequency

NOAA Weather Radio uses seven channels (162.400–162.550 MHz). Run the scan inside the image and pick the strongest:

```sh
podman run --rm --device /dev/bus/usb localhost/same-receiver:latest scan_noaa 36.4
```

### Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `SAME_FREQ` | *required* | NOAA frequency, e.g. `162.400` (MHz) |
| `SAME_GAIN` | `auto` | RTL-SDR tuner gain in dB, or `auto` |
| `SAME_PPM` | `0` | Frequency correction |
| `SAME_DEVICE` | `0` | RTL-SDR device index or serial |
| `SAME_RECEIVER_ID` | `same` | Used in MQTT topics; one per receiver |
| `MQTT_HOST` | *required* | Broker host |
| `MQTT_PORT` | `1883` | Broker port |
| `MQTT_USER` | | Broker user |
| `MQTT_PASSWORD_FILE` | | File holding the broker password (preferred) |
| `MQTT_PASSWORD` | | Broker password, if no file |
| `MQTT_TOPIC_PREFIX` | `same` | Topic prefix |
| `SAME_HTTP_PORT` | `8765` | Clip server port |
| `SAME_CLIP_BASE_URL` | `http://<hostname>:8765/clips` | URL Home Assistant uses to fetch clips |
| `SAME_CLIP_RETENTION_DAYS` | `30` | Delete clips older than this (0 = keep) |
| `SAME_DATA_DIR` | `/data` | Clips and spool |
| `SAME_TEST_INPUT` | | Raw s16le 48 kHz mono file to decode instead of the radio |
| `SAME_LOG_LEVEL` | `INFO` | `DEBUG` shows rtl_fm output |

### MQTT topics

| Topic | Retained | Payload |
|---|---|---|
| `same/<id>/availability` | yes | `online` / `offline` (last will) |
| `same/<id>/status` | yes | JSON: frequency, audio level (dBFS), clipping %, last header, restarts, uptime |
| `same/<id>/alert` | no, QoS 1 | JSON per alert, twice: `phase: start` right after the header, `phase: complete` with `clip_url` after the end-of-message |

Alert JSON fields: `alert_id`, `phase`, `header`, `header_hash`, `originator_code`, `originator`, `event_code`, `event`, `significance` (T/S/E/A/W), `significance_level` (0 Test … 4 Warning), `locations` (FIPS list), `issued`, `expires`, `national`, `received`, `receiver_id`, `frequency_mhz`, `clip_url`, `clip_duration`.

Alerts are written to a spool directory first and only deleted after the broker acknowledges them, so nothing is lost while the broker is down.

### Run

See `receiver/deploy/same-receiver.container` for a Podman quadlet. Build:

```sh
podman build -t localhost/same-receiver:latest receiver/
```

Credits: decoding by [samedec / sameold](https://github.com/cbs228/sameold) (MIT/Apache-2.0).
