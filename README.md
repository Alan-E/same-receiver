# same-receiver (in development)

Off-air NOAA Weather Radio SAME alert receiver. RTL-SDR → `rtl_fm` → `samedec`; publishes every decoded alert to MQTT and saves the alert's voice audio as an MP3 served over HTTP.

It is the reference receiver for the **ha-same-alerts** Home Assistant integration (separate repo), which does the filtering by county and event and the notifications. Any receiver that publishes the same MQTT messages works with that integration; the message format (schema version 1) is specified in ha-same-alerts `docs/mqtt-schema.md`.

- **receiver/**: the container app.
- **tools/**: `gen_same.py` generates synthetic SAME audio for testing the decoder.

Not a certified weather radio receiver. Keep at least one other way to receive alerts.

## Setup

**New here? Follow the step-by-step [setup guide](docs/setup.md)**: hardware, Linux host, frequency scan, MQTT, the service, checks and troubleshooting. Both guides (receiver and Home Assistant) are also in one printable PDF: [docs/SAME-Setup-Guides.pdf](docs/SAME-Setup-Guides.pdf). The sections below are reference.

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
| `SAME_GAIN` | `auto` | RTL-SDR tuner gain in dB, or `auto`. A gain set from Home Assistant replaces it (saved in `<SAME_DATA_DIR>/settings.json`; delete that file to go back to this setting) |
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
| `SAME_CLIP_MAX_SECONDS` | `300` | Longest recording per alert, in case the end-of-message is missed (0 = no limit) |
| `SAME_CLIP_LOWPASS_HZ` | `4000` | Filter hiss above this frequency out of recordings (0 = no filter). Recordings are 48 kbps MP3 at 24 kHz, the format Amazon Echo devices can play (0.4.1+) |
| `SAME_DATA_DIR` | `/data` | Clips and spool |
| `SAME_TEST_INPUT` | | Raw s16le 48 kHz mono file to decode instead of the radio |
| `SAME_LOG_LEVEL` | `INFO` | `DEBUG` shows rtl_fm output |
| `SAME_STALL_TIMEOUT` | `15` | Seconds without audio before the watchdog restarts rtl_fm and samedec (0 = off) |
| `SAME_MAX_STALLS` | `5` | Stalls in a row before the receiver exits so systemd/Podman restarts the container (0 = never) |

### MQTT topics

| Topic | Retained | Payload |
|---|---|---|
| `same/<id>/availability` | yes | `online` / `offline` (last will) |
| `same/<id>/status` | yes | JSON: `schema_version`, frequency, audio level (dBFS), clipping %, last header, restarts, watchdog stalls, last audio time, uptime |
| `same/<id>/alert` | no, QoS 1 | JSON per alert, twice: `phase: start` right after the header, `phase: complete` with `clip_url` after the end-of-message |

Alert JSON fields: `schema_version` (1), `type` (`alert`), `alert_id`, `phase`, `header`, `header_hash`, `originator_code`, `originator`, `event_code`, `event`, `significance` (T/S/E/A/W), `significance_level` (0 Test … 4 Warning), `locations` (FIPS list), `issued`, `expires`, `national`, `received`, `receiver_id`, `frequency_mhz`, `clip_url`, `clip_duration`.

Unfinished recordings (`.mp3.part`, left if the receiver stops mid-alert) are removed after a day.

Alerts are written to a spool directory first and only deleted after the broker acknowledges them, so nothing is lost while the broker is down.

### Run

See `receiver/deploy/same-receiver.container` for a Podman quadlet. Build:

```sh
podman build -t localhost/same-receiver:latest receiver/
```

Credits: decoding by [samedec / sameold](https://github.com/cbs228/sameold) (MIT/Apache-2.0).

## License

MIT, see [LICENSE](LICENSE). The container image downloads [samedec](https://github.com/cbs228/sameold) (MIT/Apache-2.0) at build time.
