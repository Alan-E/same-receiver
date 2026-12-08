# Setting up the receiver

This guide takes you from an empty Linux box and an RTL-SDR dongle to a receiver that publishes NOAA Weather Radio alerts to MQTT. When you're done, continue with the Home Assistant side in the **ha-same-alerts** setup guide (`docs/setup.md` in that repo).

You don't need to know Python or SDR software. You do need to be comfortable typing commands into a Linux terminal over SSH.

> Not a certified weather radio receiver. Keep at least one other way to receive alerts (a weather radio, your phone's Wireless Emergency Alerts).

## Contents

1. [What you need](#1-what-you-need)
2. [How the pieces fit](#2-how-the-pieces-fit)
3. [Prepare the Linux host](#3-prepare-the-linux-host)
4. [Connect the dongle](#4-connect-the-dongle)
5. [Get the code and build the image](#5-get-the-code-and-build-the-image)
6. [Find your frequency](#6-find-your-frequency)
7. [Prepare MQTT](#7-prepare-mqtt)
8. [Install the service](#8-install-the-service)
9. [Check that it works](#9-check-that-it-works)
10. [Updating](#10-updating)
11. [Troubleshooting](#11-troubleshooting)

---

## 1. What you need

| Item | Notes |
|---|---|
| A computer that stays on | Any **x86_64 (Intel/AMD)** PC running Linux: a mini PC, an old laptop, a home server. Raspberry Pi and other ARM boards are **not supported yet**: the image downloads the x86_64 build of the `samedec` decoder. |
| Linux with Podman | Tested on **Fedora Server 44**. Any distribution with Podman 4.4 or later and systemd should work (Podman's "quadlet" files are used to run the container as a service). |
| RTL-SDR USB dongle | Tested with an **RTL-SDR Blog V4**. Other RTL2832U dongles supported by `rtl-sdr` should work. The dongle is used only for this; it can't be shared with another SDR program at the same time. |
| VHF antenna | NOAA Weather Radio is at 162.400–162.550 MHz. A quarter-wave whip for 162 MHz is about 46 cm (18 in). The telescopic dipole that comes with many dongles works if you extend each arm to about 46 cm. Put it as high as you can, near a window or outdoors. **Don't** go through a filter or LNA made for another band (ADS-B 1090 MHz, UAT 978 MHz); those block 162 MHz. |
| An MQTT broker | Usually the **Mosquitto broker** app (add-on) in Home Assistant. Any MQTT 3.1.1/5 broker works. |
| Network | Home Assistant must be able to reach the receiver on TCP port **8765** (to fetch the alert audio). The receiver must be able to reach the broker (usually port **1883**). |

You should be able to hear your local NOAA Weather Radio station from where the antenna is. If a regular weather radio in the same spot gets only static, this receiver won't do better.

## 2. How the pieces fit

```
antenna → RTL-SDR → rtl_fm → samedec ──► MQTT broker ──► Home Assistant (ha-same-alerts)
                                 │                               │
                                 └─► MP3 of the alert ◄── HTTP ──┘ (port 8765)
```

- `rtl_fm` tunes the radio; `samedec` decodes the SAME data bursts at the start of each alert.
- Every decoded alert is published to MQTT. The receiver doesn't filter anything; choosing counties and alert types happens in Home Assistant.
- The spoken part of the alert is saved as an MP3 and served on port 8765. Home Assistant fetches it from there and passes it on to your phone.
- Everything runs in one container, started by systemd at boot and restarted if it stops.

## 3. Prepare the Linux host

These steps are for Fedora. On other distributions, use the package manager they come with (`apt`, etc.).

Log in over SSH as a user that can use `sudo`.

**Install Podman and Git:**

```sh
sudo dnf install -y podman git
podman --version        # 4.4 or later
```

**Stop the TV-tuner driver from grabbing the dongle.** RTL-SDR dongles were originally TV tuners, and Linux loads a TV driver (`dvb_usb_rtl28xxu`) for them. While that driver holds the dongle, `rtl_fm` can't open it.

```sh
echo 'blacklist dvb_usb_rtl28xxu' | sudo tee /etc/modprobe.d/blacklist-rtl-sdr.conf
sudo modprobe -r dvb_usb_rtl28xxu 2>/dev/null || true
```

(If `modprobe -r` says the module is in use, reboot once.)

**Make folders for the receiver's data and settings:**

```sh
sudo mkdir -p /opt/same/data /opt/same/src
```

- `/opt/same/data` holds the MP3 clips and a queue of alerts not yet sent to the broker.
- `/opt/same/src` holds the source code.

## 4. Connect the dongle

Plug in the dongle and the antenna, then check that Linux sees it:

```sh
lsusb | grep -i -E 'rtl|realtek|2838'
```

You should see a line like `ID 0bda:2838 Realtek Semiconductor Corp. RTL2838 DVB-T`. If not, try another USB port or cable.

Check that the TV driver did **not** load:

```sh
lsmod | grep dvb_usb_rtl28xxu     # should print nothing
```

> If you unplug and replug the dongle later, restart the receiver afterwards (`sudo systemctl restart same-receiver`). A replug gives the dongle a new USB address, which a running container can't follow.

## 5. Get the code and build the image

```sh
cd /opt/same/src
sudo git clone https://github.com/Alan-E/same-receiver.git .
sudo podman build -t localhost/same-receiver:latest receiver/
```

The build downloads Fedora packages and the `samedec` decoder (checked against a fixed SHA-256 checksum) and takes a few minutes. It ends with a line like `Successfully tagged localhost/same-receiver:latest`.

Use `sudo podman` throughout: the service runs as root (it needs the USB device), and root has its own image store, separate from your user's.

## 6. Find your frequency

NOAA Weather Radio uses seven channels: 162.400, 162.425, 162.450, 162.475, 162.500, 162.525 and 162.550 MHz. You can look up your local transmitter on the NOAA Weather Radio pages at weather.gov (search "NOAA Weather Radio station listing"), or let the receiver scan:

```sh
sudo podman run --rm --device /dev/bus/usb localhost/same-receiver:latest scan_noaa 36.4
```

This takes about 15 seconds and prints something like:

```
noise floor -32.1 dB
162.400 MHz  +25.0 dB over floor
162.425 MHz  +0.3 dB over floor
162.450 MHz  +0.1 dB over floor
162.475 MHz  +5.2 dB over floor
...
```

Pick the channel with the highest number, ideally +15 dB or more. Several strong channels mean you can hear several transmitters; pick the one that serves your county (check the station listing; each transmitter lists the counties it covers).

If every channel is near 0 dB, the antenna isn't picking anything up: see [Troubleshooting](#11-troubleshooting).

`36.4` is the tuner gain used for the scan. If everything reads low, try `49.6`; if you're close to a transmitter, `20.7`.

## 7. Prepare MQTT

The receiver needs a broker address, a username and a password.

### If you use the Mosquitto broker app in Home Assistant (most people)

1. In Home Assistant, go to **Settings → People → Users** (turn on **Advanced mode** in your user profile if you don't see the Users tab) and **Add user**:
   - Display name: `SAME receiver`, username: `same`
   - Choose a password and write it down
   - Leave **Administrator** off. Turning on **Can only log in from the local network** is a good idea.

   The Mosquitto app accepts Home Assistant users as MQTT logins. (Alternatively, add a login under the app's **Configuration → Logins**.)
2. The broker address is your Home Assistant's IP address (for example `192.168.1.10`), port `1883`.
3. Check that the **MQTT** integration is set up in **Settings → Devices & services**. It normally is if you installed the Mosquitto app.

### If you run your own broker

Create a user for the receiver that may publish to `same/#` (or your own topic prefix, see `MQTT_TOPIC_PREFIX`). Home Assistant's MQTT connection must be able to read `same/#`. If Home Assistant gets its MQTT through a bridge from another broker, add `same/#` to the bridged topics, for example in Mosquitto's bridge config:

```
topic same/# in 1
topic same/+/set/# out 1
```

The second line carries the **Receiver gain** setting from Home Assistant back to the receiver. The bridge's user on this broker needs permission to write `same/+/set/#`, and the receiver's user to read it.

### Save the password for the receiver

The password goes in a file only root can read, not in the service file:

```sh
sudo bash -c 'umask 077; read -rsp "MQTT password: " pw; echo; printf %s "$pw" > /opt/same/mqtt_password'
sudo ls -l /opt/same/mqtt_password      # -rw------- 1 root root ...
```

Type the password when asked (nothing is shown while you type).

## 8. Install the service

Copy the example service file into place:

```sh
sudo cp /opt/same/src/receiver/deploy/same-receiver.container /etc/containers/systemd/
sudo nano /etc/containers/systemd/same-receiver.container
```

Change these lines to match your setup:

| Line | Set it to |
|---|---|
| `Environment=SAME_FREQ=162.400` | Your channel from step 6 |
| `Environment=MQTT_HOST=host.containers.internal` | Your broker's IP address, e.g. `192.168.1.10`. Keep `host.containers.internal` only if the broker runs on this same Linux box. |
| `Environment=MQTT_USER=same` | The MQTT username from step 7 |
| `Environment=SAME_CLIP_BASE_URL=http://receiver.example:8765/clips` | `http://<this box's IP address>:8765/clips`, e.g. `http://192.168.1.20:8765/clips`. This is the address Home Assistant uses to fetch the audio, so use an IP address (or name) Home Assistant can reach. Find this box's address with `hostname -I`. |
| `Environment=SAME_RECEIVER_ID=same` | Leave as `same` unless you run more than one receiver. Each receiver needs its own ID. |

Leave `SAME_GAIN=auto` for now. Save the file (in nano: Ctrl+O, Enter, Ctrl+X). All settings are listed in the [README](../README.md#settings-environment-variables).

**Alert recordings** are managed for you, but three optional settings control them (add the line to the `[Container]` section to change one):

| Line | Default | What it does |
|---|---|---|
| `Environment=SAME_CLIP_RETENTION_DAYS=30` | 30 days | Recordings older than this are deleted (`0` keeps them forever). Unfinished recordings left by a restart mid-alert are always removed after a day. |
| `Environment=SAME_CLIP_MAX_SECONDS=300` | 5 minutes | The longest one recording can run, in case the station's end-of-message is missed. Real alert messages are much shorter. `0` = no limit. |
| `Environment=SAME_CLIP_LOWPASS_HZ=4000` | 4000 Hz | Sounds above this are filtered out of recordings. The station's voice is below it; above it is only hiss, which is loud when the signal is weak. `0` = no filter. Recordings are saved as 48 kbps MP3 at 24 kHz (from 0.4.1), a format Amazon Echo devices can play. |

**Open the clip port in the firewall** so Home Assistant can fetch the audio (Fedora uses firewalld):

```sh
sudo firewall-cmd --permanent --add-port=8765/tcp
sudo firewall-cmd --reload
```

To allow only Home Assistant, use a rich rule instead (replace the address):

```sh
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="192.168.1.10" port port="8765" protocol="tcp" accept'
sudo firewall-cmd --reload
```

**Start it:**

```sh
sudo systemctl daemon-reload
sudo systemctl start same-receiver
```

There's no `enable` step: the `[Install]` section of a quadlet file makes it start at boot automatically.

## 9. Check that it works

**The log:**

```sh
sudo journalctl -u same-receiver -f
```

Within a few seconds you should see lines like:

```
same-receiver 0.4.1: id=same freq=162.4000M gain=auto source=rtl_fm
MQTT connected to 192.168.1.10:1883
```

Press Ctrl+C to stop watching. Problems to look for:

- `MQTT connect refused: Not authorized`: wrong username or password (step 7).
- `MQTT disconnected` repeating, or no "connected" line: wrong `MQTT_HOST`, or a firewall between the box and the broker.
- `usb_claim_interface error -6`: the TV driver still has the dongle (step 3), or another program is using it.
- `no audio for 15 s; restarting pipeline`: the dongle stopped sending samples. Once is fine; if it keeps happening, see Troubleshooting.

**The clip server:**

```sh
curl http://localhost:8765/healthz
```

It should answer `{"ok": true, "mqtt": true}` (`"mqtt": false` means it isn't connected to the broker). Then try the same from another computer with the box's IP address, to make sure the firewall lets it through.

**The MQTT messages** (optional; needs the Mosquitto client tools, `sudo dnf install -y mosquitto`):

```sh
mosquitto_sub -h <broker IP> -u same -P '<password>' -t 'same/#' -v
```

You should see `same/same/availability online` and a `same/same/status` JSON message, which repeats every 60 seconds. The status includes `audio_level_dbfs`; for reference, a working install with a good signal reads about −26 dBFS. If `audio_clipping_pct` is above 0, lower the gain (see below).

**Signal level and gain.** With `auto`, the dongle sets its own gain, which works for most people. If the status shows clipping, or decoding is unreliable, change the gain. A fixed gain can also help if alert recordings sound noisy or garbled; on one install, `40` gave cleaner audio than `auto`. The easy way is the **Receiver gain** setting in Home Assistant (on the receiver's device, once the integration is set up): it restarts the radio with the new gain and the receiver remembers it. Or set it in the service file, for example `Environment=SAME_GAIN=36.4` (a gain set from Home Assistant takes priority; to undo that, delete `/opt/same/data/settings.json`), then:

```sh
sudo systemctl daemon-reload
sudo systemctl restart same-receiver
```

**A real alert.** NOAA stations send a Required Weekly Test (RWT) once a week; the day and time are set by each local NWS office, so watch for it over a week. When it arrives, the log shows `published start RWT …` and, after the voice message ends, `published complete RWT … <clip URL>`. Until then, you can test the Home Assistant side with the test tool described in the ha-same-alerts setup guide.

Now set up Home Assistant: follow the **ha-same-alerts** setup guide.

## 10. Updating

```sh
cd /opt/same/src
sudo git pull
sudo podman build -t localhost/same-receiver:latest receiver/
sudo systemctl restart same-receiver
```

Your settings live in `/etc/containers/systemd/same-receiver.container` and aren't touched by an update. Check the README for new settings after each update.

To remove the receiver:

```sh
sudo systemctl stop same-receiver
sudo rm /etc/containers/systemd/same-receiver.container
sudo systemctl daemon-reload
sudo podman rmi localhost/same-receiver:latest
sudo rm -r /opt/same
```

## 11. Troubleshooting

| Symptom | What to check |
|---|---|
| `scan_noaa` shows every channel near 0 dB | Antenna not connected, wrong band, or behind a filter for another band. Try a different spot (near a window, higher up). Try gain `49.6`. Unplug and replug the dongle once. |
| Log says `usb_claim_interface error` or no device found | Step 3 (TV driver). Check `lsusb`. Make sure nothing else (another SDR container or program) is using the dongle: `sudo podman ps`. |
| Worked, then stopped after the dongle was moved or replugged | `sudo systemctl restart same-receiver`. |
| `no audio … restarting pipeline` over and over, then the receiver exits | The dongle is wedged. systemd restarts the container after 10 s. If it keeps failing, unplug and replug the dongle (then restart the service), try another USB port, or use a powered USB hub. Make sure the dongle isn't overheating. |
| `MQTT connect refused` | Username/password (step 7). Retype the password file. With the Mosquitto app, restart the app after adding a login under its Configuration. |
| No `MQTT connected` line at all | `MQTT_HOST`/`MQTT_PORT` wrong, or a firewall. From the box: `curl -v telnet://<broker IP>:1883` should say "Connected". |
| Home Assistant shows the alert but the audio doesn't play, and the HA log says `Clip fetch … failed` | Home Assistant can't reach port 8765 on the box: check `SAME_CLIP_BASE_URL` and the firewall (step 8). From another computer: `curl http://<box IP>:8765/healthz`. |
| Weekly test never shows up | Check the audio level in the status message. Listen to the station on a weather radio to confirm it transmits the test on the day you expect. Note the Home Assistant integration filters tests out by default; the **Last header received** sensor still updates. |
| `frequency … is outside the NOAA weather band` | `SAME_FREQ` typo. It's in MHz: `162.400`. |

More detail in the log: set `Environment=SAME_LOG_LEVEL=DEBUG`, then `daemon-reload` and restart. That also shows `rtl_fm`'s own output.

To see the service's status and recent restarts:

```sh
sudo systemctl status same-receiver
```
