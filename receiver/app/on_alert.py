#!/usr/bin/env python3
"""samedec child process: runs once per decoded SAME header.

samedec passes the decoded header in SAMEDEC_* environment variables and
streams the message audio on stdin until the end-of-message (NNNN). This
script must start reading stdin at once, or it blocks the decoder, so the
MP3 encoder starts before anything else.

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
import time
from pathlib import Path

CLIP_BITRATE_KBPS = 48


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

    # Start the encoder first; it inherits our stdin (the alert audio).
    lame = subprocess.Popen(
        ["lame", "--quiet", "-r", "-s", "%g" % (rate / 1000.0), "--bitwidth", "16",
         "--signed", "--little-endian", "-m", "m", "-b", str(CLIP_BITRATE_KBPS),
         "-", str(part)],
        stdin=None,
    )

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

    write_event(spool, 2, alert_id, dict(base, phase="complete", clip_file=clip_file,
                                         clip_duration=duration))


if __name__ == "__main__":
    main()
