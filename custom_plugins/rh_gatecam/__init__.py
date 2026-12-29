"""RotorHazard plugin for the SlapRF GateCam phone app."""
import logging
import re
from collections import defaultdict, deque
from time import monotonic
from urllib.parse import urlsplit

import gevent
import requests
from Database import LapSource
from RHUI import UIField, UIFieldType
from eventmanager import Evt

from .reconcile import Reconciler

logger = logging.getLogger(__name__)


class GateCamPlugin:
    def __init__(self, rhapi):
        self.api = rhapi
        self.running = True
        self.generation = 0
        self.epoch = None
        self.stop_at = None
        self.stream = None
        self.url = None
        self.floor = monotonic()
        self.offset = None
        self.best_rtt = float("inf")
        self.sync_at = 0
        self.samples = defaultdict(lambda: deque(maxlen=2000))
        self.pending = set()
        self.core = Reconciler()
        self.last_error = None
        self.camera_state = None
        rhapi.ui.register_panel("gatecam", "GateCam verification", "settings")
        for name, label, kind, value in [
            ("gatecam_enabled", "Enable camera verification and lap correction", UIFieldType.CHECKBOX, False),
            ("gatecam_url", "Phone URL (http://phone-ip:18095)", UIFieldType.TEXT, ""),
            ("gatecam_refresh", "Pre-heat background refresh (seconds, 0 disables)", UIFieldType.NUMBER, 2),
            ("gatecam_min_peak", "Minimum RSSI for recovered laps", UIFieldType.NUMBER, 60),
            ("gatecam_margin", "RSSI pilot separation and peak rise", UIFieldType.NUMBER, 8),
            ("gatecam_min_lap", "Minimum recovered lap spacing (seconds)", UIFieldType.NUMBER, 2),
        ]:
            rhapi.fields.register_option(UIField(name, label, kind, value), "gatecam")
        rhapi.events.on(Evt.RACE_STAGE, self.prepare_heat)
        for event in (Evt.RACE_START, Evt.LAPS_CLEAR, Evt.LAPS_DISCARD, Evt.LAPS_SAVE):
            rhapi.events.on(event, self.reset)
        rhapi.events.on(Evt.RACE_LAP_RECORDED, self.on_lap)
        rhapi.events.on(Evt.RACE_STOP, self.on_stop)
        rhapi.events.on(Evt.SHUTDOWN, self.shutdown)
        self.workers = [gevent.spawn(self.sample_loop), gevent.spawn(self.poll_loop)]

    def enabled(self):
        return str(self.api.db.option("gatecam_enabled", False)).lower() in ("1", "true")

    def number(self, key, default, low, high):
        try:
            return max(low, min(high, float(self.api.db.option(key, default))))
        except (TypeError, ValueError):
            return default

    def reset(self, _args=None):
        self.generation += 1
        self.epoch = self.api.race.start_time_internal
        self.stop_at = None
        self.floor = monotonic()
        self.samples.clear()
        self.pending.clear()
        self.core = Reconciler(
            min_peak=self.number("gatecam_min_peak", 60, 1, 255),
            margin=self.number("gatecam_margin", 8, 1, 100),
            min_lap=self.number("gatecam_min_lap", 2, 0.5, 120))

    def prepare_heat(self, _args=None):
        self.reset()
        if self.enabled():
            seconds = int(self.number("gatecam_refresh", 2, 0, 30))
            if seconds:
                gevent.spawn(self.refresh_background, seconds)

    def refresh_background(self, seconds):
        url = str(self.api.db.option("gatecam_url", "")).strip().rstrip("/")
        try:
            response = requests.post(url + "/v1/gatecam/calibrate",
                                     json={"full": False, "seconds": seconds}, timeout=(0.4, 2))
            response.raise_for_status()
        except Exception as exc:
            self.report("Pre-heat refresh unavailable: " + str(exc))

    def on_lap(self, args):
        lap = args["lap"]
        if self.enabled() and lap.source == LapSource.REALTIME:
            self.pending.add((args["node_index"], lap.lap_time_stamp))

    def on_stop(self, _args=None):
        self.stop_at = monotonic()

    def race_active(self, now):
        return self.api.race.status == 1 or (
            self.api.race.status == 2 and self.stop_at is not None and now <= self.stop_at+5)

    def shutdown(self, _args=None):
        self.running = False
        for worker in self.workers:
            worker.kill(block=False)

    def sample_loop(self):
        while self.running:
            try:
                now = monotonic()
                if self.enabled() and self.race_active(now):
                    for seat, node in enumerate(self.api.interface.seats):
                        if node.frequency and self.api.race.pilots.get(seat, 0):
                            self.samples[seat].append((now, float(node.current_rssi)))
            except Exception:
                logger.exception("GateCam RSSI sampling failed")
            gevent.sleep(0.02)

    def report(self, message):
        logger.warning("GateCam: %s", message)
        self.api.ui.message_notify("GateCam: " + message)

    def poll_loop(self):
        while self.running:
            try:
                self.poll_once()
            except Exception as exc:
                # urllib3 embeds a different object address in each retry's
                # exception. Ignore that address when deduplicating outages.
                message = re.sub(r"0x[0-9a-fA-F]+", "<connection>", str(exc))
                if message != self.last_error:
                    self.report("Camera unavailable; laps kept for review. " + message)
                    self.last_error = message
            gevent.sleep(0.25)

    def camera_wait(self, reason):
        """Expected camera states are status transitions, not recurring errors."""
        if reason.startswith(("Settle phone:", "Learning background:", "Pre-heat background refresh:")) or reason == "Background calibration requested.":
            state = "calibrating"
            message = "Background calibration in progress. Follow the countdown on the phone; laps kept for review."
        elif reason.startswith(("Phone movement detected", "Camera moved or scene changed")):
            state = "movement"
            message = "Phone movement detected. Keep the phone mounted and still; laps kept for review."
        elif reason == "Camera settings changed during analysis." and self.camera_state == "calibrating":
            return
        else:
            state = reason
            message = reason + " Laps kept for review."
        if state != self.camera_state:
            logger.info("GateCam: %s", message)
            self.api.ui.message_notify("GateCam: " + message)
            self.camera_state = state

    def camera_ready(self):
        if self.camera_state is not None:
            self.api.ui.message_notify("GateCam: Camera ready; scanning resumed.")
            logger.info("GateCam: Camera ready; scanning resumed.")
            self.camera_state = None

    def poll_once(self):
        if not self.enabled():
            if self.url is not None:
                self.reset()
                self.url = None
            return
        url = str(self.api.db.option("gatecam_url", "")).strip().rstrip("/")
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.query or parsed.fragment:
            raise ValueError("Set the phone HTTP URL in Settings.")
        if self.url != url:
            self.reset()
            self.url, self.stream, self.offset = url, None, None
        generation = self.generation
        before = monotonic()
        response = requests.get(url + "/v1/gatecam/crossings", timeout=(0.4, 1.0))
        response.raise_for_status()
        data = response.json()
        after = monotonic()
        # A race can restart while the HTTP request yields to other greenlets.
        if generation != self.generation or not self.enabled():
            return
        stream = data.get("streamId")
        if not stream:
            if not data.get("ready"):
                self.camera_wait(data.get("reason") or "Waiting for camera analysis.")
            return
        if stream != self.stream:
            self.reset()
            self.stream, self.offset = stream, None
            self.best_rtt = float("inf")
        rtt = after-before
        if rtt > 0.15:
            raise ValueError("Phone round-trip time exceeds 150 ms.")
        if self.offset is None or after-self.sync_at > 10 or rtt < self.best_rtt:
            candidate = (before+after)/2 - data["sensorNowUs"]/1e6
            if self.offset is not None and abs(candidate-self.offset) > 0.1:
                self.reset()
            self.offset, self.best_rtt, self.sync_at = candidate, rtt, after
        if not data["ready"]:
            self.camera_wait(data.get("reason") or "Camera is not ready.")
            return
        self.last_error = None
        self.camera_ready()
        if not self.race_active(after):
            return
        epoch = self.api.race.start_time_internal
        if self.epoch != epoch:
            self.reset()
            return
        generation = self.generation
        events = [(e["id"], e["sensorUs"]/1e6+self.offset) for e in data["crossings"]
                  if max(epoch, self.floor) <= e["sensorUs"]/1e6+self.offset
                  and (self.stop_at is None or e["sensorUs"]/1e6+self.offset <= self.stop_at)]
        # Shrink analyzed coverage by the clock uncertainty before using absence.
        uncertainty = rtt/2 + 0.01
        coverage = [(c["startUs"]/1e6+self.offset+uncertainty,
                     c["endUs"]/1e6+self.offset-uncertainty) for c in data["coverage"]]
        laps = [(seat, epoch+lap["lap_time_stamp"]/1000,
                 (seat, lap["lap_time_stamp"]) in self.pending, lap.get("deleted", False))
                for seat, records in enumerate(self.api.race.laps_raw) for lap in records
                if epoch+lap["lap_time_stamp"]/1000 >= self.floor]
        decisions = self.core.step(after, events, coverage, laps,
                                   {s: list(self.samples.get(s, ())) for s, pilot in self.api.race.pilots.items() if pilot})
        for decision in decisions:
            if self.generation != generation or not self.race_active(after):
                return
            self.apply(decision, epoch)
        self.pending = {(seat, stamp) for seat, stamp in self.pending
                        if after-(epoch+stamp/1000) < 10}

    def apply(self, decision, epoch):
        seat = decision.seat
        stamp = (decision.timestamp-epoch)*1000
        self.pending = {(s, t) for s, t in self.pending
                        if s != seat or abs(t-stamp) >= 0.01}
        if decision.kind == "remove":
            records = self.api.race.laps_raw[seat]
            found = False
            for lap in records:
                if abs(lap["lap_time_stamp"]-stamp)<0.01 and not lap.get("deleted", False):
                    lap["deleted"] = True
                    found = True
            if found:
                previous = 0
                for lap in records:
                    if not lap.get("deleted", False):
                        lap["lap_time"] = lap["lap_time_stamp"]-previous
                        previous = lap["lap_time_stamp"]
                self.api.race.laps_replace(seat, records)
                self.api.ui.message_speak("No")
                self.report(f"Removed seat {seat+1} lap at {stamp/1000:.3f}s: no camera crossing.")
        elif decision.kind == "add":
            # Recheck current race data immediately before mutation.
            if not self.api.race.pilots.get(seat):
                return
            all_records = self.api.race.laps_raw
            # A radio lap can arrive after reconciliation. Reserve its crossing
            # for review, even when it belongs to another pilot or is deleted.
            if any(abs(lap["lap_time_stamp"]-stamp) <= 2*self.core.window*1000
                   for records in all_records for lap in records):
                self.report("Review crossing: a nearby radio lap already exists.")
                return
            records = all_records[seat]
            if any(abs(lap["lap_time_stamp"]-stamp)<self.core.min_lap*1000 for lap in records):
                return
            if hasattr(self.api.race, "lap_insert"):
                self.api.race.lap_insert(seat, stamp, peak=int(decision.peak))
            elif not records or stamp > max(lap["lap_time_stamp"] for lap in records):
                self.api.race.lap_add(seat, decision.timestamp, peak=int(decision.peak))
            else:
                self.report(f"Review seat {seat+1}: this RH version cannot insert an earlier lap.")
                return
            if not any(abs(lap["lap_time_stamp"]-stamp)<1 for lap in self.api.race.laps_raw[seat]):
                self.report(f"Review seat {seat+1}: RotorHazard did not accept the recovered lap.")
                return
            self.report(f"Recovered seat {seat+1} lap at RSSI peak {stamp/1000:.3f}s.")
        elif decision.kind == "review":
            self.report(f"Review crossing at {stamp/1000:.3f}s: {decision.reason}.")
        elif decision.kind == "verified":
            logger.info("GateCam verified seat %s lap %.3fs", seat+1, stamp/1000)


def initialize(rhapi):
    if not hasattr(rhapi.race, "laps_replace"):
        raise RuntimeError("GateCam requires RHAPI race.laps_replace support")
    return GateCamPlugin(rhapi)
