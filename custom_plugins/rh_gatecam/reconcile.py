"""Camera/RF reconciliation. All timestamps here use RH monotonic seconds."""
from dataclasses import dataclass
from math import isfinite


@dataclass
class Decision:
    kind: str
    seat: int = -1
    timestamp: float = 0
    peak: float = 0
    reason: str = ""


class Reconciler:
    def __init__(self, window=0.3, grace=2.0, min_peak=60, margin=8, min_lap=2):
        self.window = window
        self.grace = grace
        self.min_peak = min_peak
        self.margin = margin
        self.min_lap = min_lap
        self.used = {}  # camera IDs -> timestamps
        self.checked = {}  # (seat, timestamp) -> timestamps

    def step(self, now, events, coverage, laps, samples):
        """laps: (seat, absolute seconds, needs_verification, deleted).

        samples: {seat: [(absolute seconds, RSSI)]}. Decisions are idempotent
        per race. The caller resets this object on every race/phone restart.
        """
        decisions = []
        w = self.window
        self.used = {k: t for k, t in self.used.items() if now-t < 40}
        self.checked = {k: t for k, t in self.checked.items() if now-t < 40}
        for event_id, ts in sorted(events, key=lambda e: e[1]):
            if event_id in self.used or now-ts < self.grace:
                continue
            if now-ts > 8:
                self.used[event_id] = ts
                decisions.append(Decision("review", timestamp=ts, reason="Camera evidence arrived too late"))
                continue
            nearby = [lap for lap in laps if abs(lap[1]-ts) <= w]
            if nearby:
                self.used[event_id] = ts
                # Never use one optical track to validate two radio laps.
                ambiguous = len(nearby) != 1 or any(
                    other_id != event_id and abs(other_ts-ts) <= 2*w
                    for other_id, other_ts in events)
                for seat, lap_ts, _, deleted in nearby:
                    self.checked[(seat, lap_ts)] = lap_ts
                    decisions.append(Decision("review" if ambiguous or deleted else "verified",
                                              seat, lap_ts, reason="Overlapping evidence" if ambiguous else ""))
                continue
            if any(other_id != event_id and abs(other_ts-ts) <= 2*w for other_id, other_ts in events):
                self.used[event_id] = ts
                decisions.append(Decision("review", timestamp=ts, reason="Overlapping camera crossings"))
                continue
            candidates = []
            levels = {}
            complete = bool(samples)
            for seat, trace in samples.items():
                span = sorted((t, r) for t, r in trace if abs(t-ts) <= 2*w+1e-9)
                # Missing competing pilot data must never make another pilot win.
                if (len(span) < 4 or any(not isfinite(r) for _, r in span)
                        or span[0][0] > ts-2*w+0.08
                        or span[-1][0] < ts+2*w-0.08
                        or any(b[0]-a[0] > 0.1 for a, b in zip(span, span[1:]))):
                    complete = False
                    continue
                local = [(t, r) for t, r in span if abs(t-ts) <= w]
                before = [r for t, r in span if t < ts-w]
                after = [r for t, r in span if t > ts+w]
                if len(local) < 4 or not before or not after:
                    complete = False
                    continue
                peak_t, peak = max(local, key=lambda p: p[1])
                levels[seat] = peak
                # Require approach AND departure, not a one-sided rise or fall.
                if (peak < self.min_peak or peak-max(min(before), min(after)) < self.margin
                        or peak_t == local[0][0] or peak_t == local[-1][0]):
                    continue
                candidates.append((peak, seat, peak_t))
            self.used[event_id] = ts
            # Receiver strength alone cannot distinguish two plausible passes.
            if not complete or len(candidates) != 1:
                decisions.append(Decision("review", timestamp=ts, reason="RSSI cannot identify one pilot"))
                continue
            peak, seat, peak_t = candidates[0]
            if any(other != seat and peak-level < self.margin for other, level in levels.items()):
                decisions.append(Decision("review", timestamp=ts, reason="Competing pilot signal is too strong"))
                continue
            if any(s == seat and abs(t-peak_t) < self.min_lap for s, t, _, _ in laps):
                decisions.append(Decision("review", seat, ts, reason="Too close to another lap"))
                continue
            decisions.append(Decision("add", seat, peak_t, peak))
            # Reserve this peak during this batch as well as subsequent polls.
            laps = list(laps) + [(seat, peak_t, False, False)]
            self.checked[(seat, peak_t)] = peak_t

        for seat, ts, verify, deleted in laps:
            key = (seat, ts)
            if deleted or not verify or key in self.checked or now-ts < self.grace:
                continue
            if any(abs(event_ts-ts) <= w for _, event_ts in events):
                # Close/consumed evidence is ambiguous, never proof of absence.
                self.checked[key] = ts
                decisions.append(Decision("review", seat, ts, reason="Camera evidence already matched"))
            elif now-ts > 8:
                self.checked[key] = ts
                decisions.append(Decision("review", seat, ts, reason="No complete camera coverage"))
            elif any(start <= ts-w and end >= ts+w for start, end in coverage):
                self.checked[key] = ts
                decisions.append(Decision("remove", seat, ts, reason="No forward gate crossing"))
        return decisions
