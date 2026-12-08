#!/usr/bin/env python3
"""samedec child process: runs once per decoded SAME header.

samedec passes the decoded header in SAMEDEC_* environment variables and
streams the message audio on stdin until the end-of-message (NNNN). This
script must start reading stdin at once, or it blocks the decoder, so it
starts copying the audio to the MP3 encoder before anything else.

A recording stops at SAME_CLIP_MAX_SECONDS (default 300, 0 = no limit), in
case the end-of-message is missed. The rest of the audio is read and
discarded until samedec closes stdin, so the decoder is never blocked.

Frequencies above SAME_CLIP_LOWPASS_HZ (default 4000, 0 = off) are filtered
out of the clip. Weather radio voice audio sits below that, so above it there
is only receiver hiss, which is loud when the signal is weak.

It writes two JSON events into the spool directory for receiver.py to
publish: "start" right after the header, and "complete" once the clip is
saved.
"""
import datetime
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

CLIP_BITRATE_KBPS = 48
# 24 kHz output: Alexa's SSML <audio> tag only plays 48 kbps MP3s at 16, 22.05 or 24 kHz.
CLIP_SAMPLE_KHZ = 24
READ_BYTES = 65536


def feed(src, lame, limit_bytes, state):
    """Copy the alert audio to the encoder until EOF or the length limit, then drain."""
    sent = 0
    try:
        while True:
            chunk = src.read1(READ_BYTES) if hasattr(src, "read1") else src.read(READ_BYTES)
            if not chunk:
                break
            if limit_bytes and sent + len(chunk) >= limit_bytes:
                lame.stdin.write(chunk[:limit_bytes - sent])
                state["capped"] = True
                break
            lame.stdin.write(chunk)
            sent += len(chunk)
    except (BrokenPipeError, OSError):
        state["encoder_gone"] = True
    finally:
        try:
            lame.stdin.close()
        except OSError:
            pass
    # Keep reading so samedec never blocks on a full pipe.
    while src.read(READ_BYTES):
        pass


def iso(ts):
    if not ts:
        return None
    try:
        return datetime.datetime.fromtimestamp(int(ts), tz=datetime.timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def write_event(spool, seq, alert_id, payload):
    name = "%d-%s-%d.json" % (int(time.time() * 1000), alert_id, seq)
    tmp = spool / (name + ".tmp")
    tmp.write_text(json.dumps(payload))
    tmp.rename(spool / name)  # atomic: the receiver never sees a half-written file


def main():
    spool = Path(os.environ["SAME_SPOOL_DIR"])
    clips = Path(os.environ["SAME_CLIP_DIR"])
    rate = int(os.environ.get("SAMEDEC_RATE", "48000"))
    header = os.environ.get("SAMEDEC_MSG", "")

    now = time.time()
    header_hash = hashlib.sha1(header.encode()).hexdigest()
    alert_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now)) + "-" + header_hash[:8]
    part = clips / (alert_id + ".mp3.part")
    final = clips / (alert_id + ".mp3")

    try:
        max_s = float(os.environ.get("SAME_CLIP_MAX_SECONDS", "300"))
    except ValueError:
        max_s = 300.0
    limit_bytes = int(max_s * rate) * 2 if max_s > 0 else 0  # s16 mono
    try:
        lowpass_hz = float(os.environ.get("SAME_CLIP_LOWPASS_HZ", "4000"))
    except ValueError:
        lowpass_hz = 4000.0
    filter_args = ["--lowpass", "%g" % (lowpass_hz / 1000.0)] if lowpass_hz > 0 else []

    # Start the encoder and the copy thread first: samedec is waiting on us.
    lame = subprocess.Popen(
        ["lame", "--quiet", "-r", "-s", "%g" % (rate / 1000.0), "--bitwidth", "16",
         "--signed", "--little-endian", "-m", "m", "-b", str(CLIP_BITRATE_KBPS),
         "--resample", str(CLIP_SAMPLE_KHZ), *filter_args, "-", str(part)],
        stdin=subprocess.PIPE,
    )
    state = {}
    feeder = threading.Thread(target=feed, args=(sys.stdin.buffer, lame, limit_bytes, state), daemon=True)
    feeder.start()

    sig_num = os.environ.get("SAMEDEC_SIG_NUM", "")
    base = {
        "alert_id": alert_id,
        "header": header,
        "header_hash": header_hash,
        "originator_code": os.environ.get("SAMEDEC_ORG", ""),
        "originator": os.environ.get("SAMEDEC_ORIGINATOR", ""),
        "event_code": os.environ.get("SAMEDEC_EVT", ""),
        "event": os.environ.get("SAMEDEC_EVENT", ""),
        "significance": os.environ.get("SAMEDEC_SIGNIFICANCE", ""),
        "significance_level": int(sig_num) if sig_num.isdigit() else None,
        "locations": os.environ.get("SAMEDEC_LOCATIONS", "").split(),
        "issued": iso(os.environ.get("SAMEDEC_ISSUETIME")),
        "expires": iso(os.environ.get("SAMEDEC_PURGETIME")),
        "national": os.environ.get("SAMEDEC_IS_NATIONAL", "") == "Y",
        "received": datetime.datetime.fromtimestamp(now, tz=datetime.timezone.utc).isoformat(),
    }
    write_event(spool, 1, alert_id, dict(base, phase="start"))

    rc = lame.wait()
    clip_file = None
    duration = None
    if rc == 0 and part.exists() and part.stat().st_size > 0:
        part.rename(final)
        clip_file = final.name
        duration = round(final.stat().st_size * 8 / (CLIP_BITRATE_KBPS * 1000.0), 1)
    else:
        print("on_alert: lame exited %s, no clip saved" % rc, file=sys.stderr)
        part.unlink(missing_ok=True)

    if state.get("capped"):
        print("on_alert: recording stopped at the %g s limit" % max_s, file=sys.stderr)
    write_event(spool, 2, alert_id, dict(base, phase="complete", clip_file=clip_file,
                                         clip_duration=duration))
    feeder.join()  # drain until samedec closes stdin


if __name__ == "__main__":
    main()
