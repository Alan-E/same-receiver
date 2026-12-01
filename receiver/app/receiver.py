#!/usr/bin/env python3
"""SAME weather radio receiver.

Pipeline: rtl_fm (or a test file) -> level meter -> samedec -> on_alert.py.
- on_alert.py drops JSON events into a spool directory; this process
  publishes them to MQTT and deletes each one only after the broker has
  acknowledged it, so alerts survive broker outages and restarts.
- Alert clips are served over HTTP at /clips/<alert_id>.mp3.
- Receiver health (audio level, last header, restarts) is published as a
  retained status message.
- A watchdog restarts the pipeline when no audio arrives for
  SAME_STALL_TIMEOUT seconds (a wedged dongle can stop sending samples
  without rtl_fm exiting), and exits after repeated stalls so the container
  is restarted with a fresh USB handle.

No filtering happens here: every decoded header is published. Filtering
by county and event belongs to the Home Assistant integration.
"""
import array
import datetime
import json
import logging
import math
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import paho.mqtt.client as mqtt

VERSION = "0.3.1"
# MQTT message format version; see the spec in the ha-same-alerts repo.
SCHEMA_VERSION = 1
RATE = 48000
CHUNK_BYTES = RATE // 20 * 2  # 50 ms of s16 mono
LEVEL_WINDOW_S = 10
STATUS_INTERVAL_S = 60
CLIP_NAME = re.compile(r"^[0-9TZ]+-[0-9a-f]{8}\.mp3$")
HEALTHY_RUN_S = 300       # a pipeline that ran this long resets the stall streak
PART_MAX_AGE_S = 86400    # unfinished .part clips older than this are removed

log = logging.getLogger("same-receiver")


def env(name, default=None, required=False):
    value = os.environ.get(name, "").strip()
    if not value:
        if required:
            sys.exit("missing required setting %s" % name)
        return default
    return value


def utcnow():
    return datetime.datetime.now(tz=datetime.timezone.utc).isoformat()


def normalize_freq(raw):
    """Accept 162.400, 162.400M or 162400000; return rtl_fm form '162.400M'."""
    s = raw.upper().rstrip("M").replace("MHZ", "")
    mhz = float(s)
    if mhz > 1e5:  # given in Hz
        mhz /= 1e6
    if not 162.3 <= mhz <= 162.6:
        log.warning("frequency %.4f MHz is outside the NOAA weather band (162.400-162.550)", mhz)
    return "%.4fM" % mhz, mhz


class Config:
    def __init__(self):
        self.test_input = env("SAME_TEST_INPUT")
        freq = env("SAME_FREQ", required=not self.test_input) or "162.400"
        self.freq_arg, self.freq_mhz = normalize_freq(freq)
        self.gain = env("SAME_GAIN", "auto")
        self.ppm = env("SAME_PPM", "0")
        self.device = env("SAME_DEVICE", "0")
        self.receiver_id = re.sub(r"[^a-z0-9_]", "_", env("SAME_RECEIVER_ID", "same").lower())
        self.mqtt_host = env("MQTT_HOST", required=True)
        self.mqtt_port = int(env("MQTT_PORT", "1883"))
        self.mqtt_user = env("MQTT_USER")
        pw_file = env("MQTT_PASSWORD_FILE")
        self.mqtt_password = Path(pw_file).read_text().strip() if pw_file else env("MQTT_PASSWORD")
        self.prefix = env("MQTT_TOPIC_PREFIX", "same").rstrip("/")
        data = Path(env("SAME_DATA_DIR", "/data"))
        self.clip_dir = data / "clips"
        self.spool_dir = data / "spool"
        self.http_port = int(env("SAME_HTTP_PORT", "8765"))
        self.clip_base_url = env("SAME_CLIP_BASE_URL",
                                 "http://%s:%d/clips" % (socket.getfqdn(), self.http_port)).rstrip("/")
        self.retention_days = float(env("SAME_CLIP_RETENTION_DAYS", "30"))
        self.stall_timeout = float(env("SAME_STALL_TIMEOUT", "15"))  # 0 = watchdog off
        self.max_stalls = int(env("SAME_MAX_STALLS", "5"))           # in a row, then exit

    def topic(self, leaf):
        return "%s/%s/%s" % (self.prefix, self.receiver_id, leaf)


class Receiver:
    def __init__(self, cfg):
        self.cfg = cfg
        self.stop = threading.Event()
        self.started = time.time()
        self.restarts = 0
        self.stalls = 0
        self.stall_streak = 0
        self.exit_code = 0
        self.pumping = False
        self.last_audio = self.pump_started = time.monotonic()
        self.last_audio_at = None
        self.last_header = None
        self.last_header_at = None
        self.last_eom_at = None
        self.level_dbfs = None
        self.clip_pct = None
        self.lock = threading.Lock()
        self.procs = []

        cfg.clip_dir.mkdir(parents=True, exist_ok=True)
        cfg.spool_dir.mkdir(parents=True, exist_ok=True)

        self.mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                client_id="same-receiver-%s" % cfg.receiver_id)
        if cfg.mqtt_user:
            self.mqtt.username_pw_set(cfg.mqtt_user, cfg.mqtt_password)
        self.mqtt.will_set(cfg.topic("availability"), "offline", qos=1, retain=True)
        self.mqtt.on_connect = self._on_connect
        self.mqtt.on_disconnect = self._on_disconnect
        self.mqtt.reconnect_delay_set(1, 60)

    # ---- MQTT -------------------------------------------------------------
    def _on_connect(self, client, userdata, flags, reason, properties):
        if reason.is_failure:
            log.error("MQTT connect refused: %s", reason)
            return
        log.info("MQTT connected to %s:%d", self.cfg.mqtt_host, self.cfg.mqtt_port)
        client.publish(self.cfg.topic("availability"), "online", qos=1, retain=True)
        self.publish_status()

    def _on_disconnect(self, client, userdata, flags, reason, properties):
        if not self.stop.is_set():
            log.warning("MQTT disconnected: %s", reason)

    def publish_status(self):
        with self.lock:
            status = {
                "schema_version": SCHEMA_VERSION,
                "receiver_id": self.cfg.receiver_id,
                "version": VERSION,
                "frequency_mhz": self.cfg.freq_mhz,
                "source": "file" if self.cfg.test_input else "rtl_fm",
                "gain": self.cfg.gain,
                "audio_level_dbfs": self.level_dbfs,
                "audio_clipping_pct": self.clip_pct,
                "last_header": self.last_header,
                "last_header_at": self.last_header_at,
                "last_eom_at": self.last_eom_at,
                "pipeline_restarts": self.restarts,
                "pipeline_stalls": self.stalls,
                "last_audio_at": self.last_audio_at,
                "uptime_s": int(time.time() - self.started),
                "clip_base_url": self.cfg.clip_base_url,
                "updated": utcnow(),
            }
        self.mqtt.publish(self.cfg.topic("status"), json.dumps(status), qos=0, retain=True)

    # ---- spool -> MQTT ----------------------------------------------------
    def spool_loop(self):
        while not self.stop.is_set():
            if self.mqtt.is_connected():
                for path in sorted(self.cfg.spool_dir.glob("*.json")):
                    if not self._publish_event(path):
                        break
            self.stop.wait(0.5)

    def _publish_event(self, path):
        try:
            event = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            log.error("bad spool file %s: %s; moving aside", path.name, exc)
            path.rename(path.with_suffix(".bad"))
            return True
        event["schema_version"] = SCHEMA_VERSION
        event["type"] = "alert"
        event["receiver_id"] = self.cfg.receiver_id
        event["frequency_mhz"] = self.cfg.freq_mhz
        clip = event.pop("clip_file", None)
        event["clip_url"] = "%s/%s" % (self.cfg.clip_base_url, clip) if clip else None
        info = self.mqtt.publish(self.cfg.topic("alert"), json.dumps(event), qos=1, retain=False)
        try:
            info.wait_for_publish(timeout=10)
        except RuntimeError:
            return False
        if not info.is_published():
            return False
        log.info("published %s %s %s %s", event.get("phase"), event.get("event_code"),
                 " ".join(event.get("locations", [])), event.get("clip_url") or "")
        path.unlink(missing_ok=True)
        return True

    # ---- radio pipeline ---------------------------------------------------
    def source_cmd(self):
        cmd = ["rtl_fm", "-d", self.cfg.device, "-f", self.cfg.freq_arg, "-M", "fm",
               "-s", str(RATE), "-o", "4", "-E", "dc", "-F", "9", "-p", self.cfg.ppm]
        if self.cfg.gain.lower() != "auto":
            cmd += ["-g", self.cfg.gain]
        return cmd

    def run_pipeline(self):
        """Run one rtl_fm -> meter -> samedec chain until any part exits."""
        child_env = dict(os.environ, SAME_SPOOL_DIR=str(self.cfg.spool_dir),
                         SAME_CLIP_DIR=str(self.cfg.clip_dir))
        if self.cfg.test_input:
            src = subprocess.Popen(["cat", self.cfg.test_input], stdout=subprocess.PIPE)
        else:
            src = subprocess.Popen(self.source_cmd(), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=False)
            threading.Thread(target=self._log_stream, args=(src.stderr, "rtl_fm"), daemon=True).start()
        dec = subprocess.Popen(
            ["samedec", "-r", str(RATE), "--", sys.executable, str(Path(__file__).with_name("on_alert.py"))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=child_env)
        self.procs = [src, dec]
        threading.Thread(target=self._read_decoder, args=(dec.stdout,), daemon=True).start()
        self._pump(src.stdout, dec.stdin)  # returns when the source ends
        if self.cfg.test_input:
            # Let samedec flush the last message, then idle like a quiet channel.
            try:
                dec.stdin.close()
            except OSError:
                pass
            dec.wait()
            log.info("test input finished; idling")
            self.stop.wait()
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
        for p in self.procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        # Close pipes now, so a killed samedec doesn't leave a broken-pipe flush for GC to report.
        for p in self.procs:
            for stream in (p.stdin, p.stdout, p.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    def _pump(self, src, dst):
        self.last_audio = self.pump_started = time.monotonic()
        self.pumping = True  # the watchdog only acts while audio should be flowing
        try:
            self._pump_loop(src, dst)
        finally:
            self.pumping = False

    def _pump_loop(self, src, dst):
        sq_sum = 0.0
        n = 0
        clipped = 0
        window_start = time.time()
        last_stamp = 0.0
        while not self.stop.is_set():
            data = src.read(CHUNK_BYTES)
            if not data:
                log.warning("audio source ended")
                return
            samples = array.array("h", data[: len(data) // 2 * 2])
            sq_sum += sum(s * s for s in samples)
            clipped += sum(1 for s in samples if s >= 32700 or s <= -32700)
            n += len(samples)
            try:
                dst.write(data)
            except (BrokenPipeError, OSError):
                log.warning("samedec input closed")
                return
            # Counts as audio only once samedec took it and it is not digital silence.
            if any(samples):
                now = time.monotonic()
                self.last_audio = now
                if now - last_stamp >= 1:
                    last_stamp = now
                    with self.lock:
                        self.last_audio_at = utcnow()
            if time.time() - window_start >= LEVEL_WINDOW_S and n:
                rms = math.sqrt(sq_sum / n) / 32768.0
                with self.lock:
                    self.level_dbfs = round(20 * math.log10(rms), 1) if rms > 0 else -120.0
                    self.clip_pct = round(100.0 * clipped / n, 2)
                sq_sum, n, clipped, window_start = 0.0, 0, 0, time.time()

    def _read_decoder(self, stream):
        for raw in stream:
            line = raw.decode("ascii", "replace").strip()
            if not line:
                continue
            log.info("samedec: %s", line)
            with self.lock:
                if line.startswith("ZCZC"):
                    self.last_header = line
                    self.last_header_at = utcnow()
                elif line.startswith("NNNN"):
                    self.last_eom_at = utcnow()

    @staticmethod
    def _log_stream(stream, name):
        for raw in stream:
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                log.debug("%s: %s", name, line)

    def watchdog_loop(self):
        """Kill a pipeline that stopped delivering audio; pipeline_loop restarts it."""
        timeout = self.cfg.stall_timeout
        if timeout <= 0 or self.cfg.test_input:
            return
        while not self.stop.wait(1):
            if not self.pumping:
                continue
            now = time.monotonic()
            silent = now - self.last_audio
            if silent < timeout:
                if self.stall_streak and now - self.pump_started > HEALTHY_RUN_S:
                    with self.lock:
                        self.stall_streak = 0
                continue
            with self.lock:
                self.stalls += 1
                self.stall_streak += 1
                streak = self.stall_streak
            log.error("no audio for %.0f s; restarting pipeline (stall %d in a row)", silent, streak)
            for p in self.procs:
                if p.poll() is None:
                    p.kill()
            self.last_audio = time.monotonic()
            if self.cfg.max_stalls > 0 and streak >= self.cfg.max_stalls:
                log.error("%d stalls in a row; exiting so the container restarts", streak)
                self.exit_code = 1
                self.stop.set()

    def pipeline_loop(self):
        backoff = 2
        while not self.stop.is_set():
            started = time.time()
            try:
                self.run_pipeline()
            except Exception:
                log.exception("pipeline error")
            if self.stop.is_set():
                break
            with self.lock:
                self.restarts += 1
            if time.time() - started > HEALTHY_RUN_S:
                backoff = 2
            log.warning("pipeline stopped; restarting in %d s", backoff)
            self.stop.wait(backoff)
            backoff = min(backoff * 2, 60)

    # ---- housekeeping -----------------------------------------------------
    def housekeeping_loop(self):
        last_purge = 0
        while not self.stop.wait(STATUS_INTERVAL_S):
            if self.mqtt.is_connected():
                self.publish_status()
            if time.time() - last_purge > 3600:
                self.purge_clips()
                last_purge = time.time()

    def purge_clips(self):
        now = time.time()
        # Unfinished recordings (receiver stopped mid-alert) are never renamed to .mp3.
        for part in self.cfg.clip_dir.glob("*.mp3.part"):
            if part.stat().st_mtime < now - PART_MAX_AGE_S:
                log.info("removing unfinished clip %s", part.name)
                part.unlink(missing_ok=True)
        if self.cfg.retention_days <= 0:
            return
        cutoff = now - self.cfg.retention_days * 86400
        for clip in self.cfg.clip_dir.glob("*.mp3"):
            if clip.stat().st_mtime < cutoff:
                log.info("purging old clip %s", clip.name)
                clip.unlink(missing_ok=True)

    # ---- HTTP -------------------------------------------------------------
    def http_server(self):
        clip_dir = self.cfg.clip_dir
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "same-receiver/" + VERSION

            def do_GET(self):
                if self.path == "/healthz":
                    body = json.dumps({"ok": True, "mqtt": receiver.mqtt.is_connected()}).encode()
                    return self._send(200, "application/json", body)
                if self.path.startswith("/clips/"):
                    name = self.path[len("/clips/"):]
                    path = clip_dir / name
                    if CLIP_NAME.match(name) and path.is_file():
                        return self._send(200, "audio/mpeg", path.read_bytes())
                self._send(404, "text/plain", b"not found\n")

            def _send(self, code, ctype, body):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt, *args):
                log.debug("http %s - %s", self.address_string(), fmt % args)

        srv = ThreadingHTTPServer(("0.0.0.0", self.cfg.http_port), Handler)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    # ---- main -------------------------------------------------------------
    def run(self):
        log.info("same-receiver %s: id=%s freq=%s gain=%s source=%s", VERSION, self.cfg.receiver_id,
                 self.cfg.freq_arg, self.cfg.gain, self.cfg.test_input or "rtl_fm")
        self.mqtt.connect_async(self.cfg.mqtt_host, self.cfg.mqtt_port, keepalive=60)
        self.mqtt.loop_start()
        srv = self.http_server()
        for target in (self.spool_loop, self.housekeeping_loop, self.watchdog_loop):
            threading.Thread(target=target, daemon=True).start()
        pipeline = threading.Thread(target=self.pipeline_loop, daemon=True)
        pipeline.start()
        self.stop.wait()
        log.info("shutting down")
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
        srv.shutdown()
        if self.mqtt.is_connected():
            self.mqtt.publish(self.cfg.topic("availability"), "offline", qos=1, retain=True).wait_for_publish(5)
        self.mqtt.disconnect()
        self.mqtt.loop_stop()


def main():
    logging.basicConfig(level=os.environ.get("SAME_LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    receiver = Receiver(Config())
    signal.signal(signal.SIGTERM, lambda *_: receiver.stop.set())
    signal.signal(signal.SIGINT, lambda *_: receiver.stop.set())
    receiver.run()
    sys.exit(receiver.exit_code)


if __name__ == "__main__":
    main()
