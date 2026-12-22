"""Streaming P-wave picker for one seismometer channel.

Data arrives in packets of any length. Every filter carries its state between
packets, so results do not depend on how the stream was cut up.
"""
from dataclasses import dataclass, field

import numpy as np
from scipy.signal import butter, lfilter, sosfilt, sosfilt_zi

STA_S, LTA_S = 0.5, 10.0
TRIGGER_ON, TRIGGER_OFF, ONSET_RATIO = 5.0, 1.5, 2.0
WARMUP_S = 20.0
CONFIRM_S = 0.4          # data needed after a trigger to tell it from a spike
PD_WINDOW_S = 4.0        # length of P wave used for magnitude
PD_BIN_S = 0.25
REARM_S = 30.0
CLIP_FRACTION = 0.7


@dataclass
class ChannelPick:
    kind: str                       # "acc" or "vel"
    time: float                     # P onset, epoch seconds
    noise_pd: float                 # displacement noise before the pick, m
    window: float = 0.0             # seconds of P wave measured so far
    clipped: bool = False
    bins: np.ndarray = field(
        default_factory=lambda: np.zeros(round(PD_WINDOW_S / PD_BIN_S)))

    vbins: np.ndarray = field(
        default_factory=lambda: np.zeros(round(PD_WINDOW_S / PD_BIN_S)))

    def period(self, max_window):
        """Dominant period in seconds, from peak displacement over velocity."""
        n = int(min(max_window, self.window) / PD_BIN_S + 1e-6)
        pv = self.vbins[:n].max() if n else 0
        return float(2 * np.pi * self.bins[:n].max() / pv) if pv > 0 else None

    def pv(self):
        """Peak ground velocity in the P wave so far, m/s."""
        return float(self.vbins.max())

    def pd(self, max_window):
        """Peak displacement in the first max_window seconds, or None."""
        w = min(max_window, self.window)
        n = int(w / PD_BIN_S + 1e-6)
        return float(self.bins[:n].max()) if n else None


class ChannelPicker:
    def __init__(self, fs, kind, clip_level=None):
        if kind not in ("acc", "vel"):
            raise ValueError(f"unknown sensor kind {kind!r}")
        self.fs, self.kind, self.clip_level = float(fs), kind, clip_level
        self.hp = butter(2, 0.075, "highpass", fs=fs, output="sos")
        self.bp = butter(2, [1.0, min(15.0, 0.4 * fs)], "bandpass",
                         fs=fs, output="sos")
        self.next_time = None
        self._reset()

    def _reset(self):
        self.n_seen = 0
        self.z = None
        self.armed = True
        self.trigger = None         # pending, unconfirmed trigger
        self.pick = None            # pick still collecting displacement
        self.last_pick_time = -np.inf
        keep = int(2 * self.fs)
        self.tail_ratio = np.zeros(keep)
        self.tail_y = np.zeros(keep)
        self.tail_d = np.zeros(keep)
        self.tail_v = np.zeros(keep)

    def _averages(self, cf, name, seconds):
        a = 1.0 / (seconds * self.fs)
        out, self.z[name] = lfilter([a], [1, a - 1], cf, zi=self.z[name])
        return out

    def _highpass(self, x, name):
        out, self.z[name] = sosfilt(self.hp, x, zi=self.z[name])
        return out

    def _integrate(self, x, name):
        out, self.z[name] = lfilter([1 / self.fs], [1, -1], x, zi=self.z[name])
        return out

    def process(self, t0, x, raw_peak=0.0):
        """Feed samples in SI units starting at t0. Returns newly made picks."""
        x = np.asarray(x, dtype=float)
        if self.next_time is not None:
            offset = round((self.next_time - t0) * self.fs)
            if offset > 0:                      # overlap: drop repeated samples
                x = x[offset:]
                t0 += offset / self.fs
            elif offset < -1:                   # gap: filter state is invalid
                self._reset()
        if not len(x):
            return []
        if not np.isfinite(x).all():
            self._reset()
            self.next_time = t0 + len(x) / self.fs
            return []
        self.next_time = t0 + len(x) / self.fs

        if self.z is None:
            zero = np.zeros((self.hp.shape[0], 2))
            self.z = {"hp0": sosfilt_zi(self.hp) * x[0], "bp": sosfilt_zi(self.bp) * x[0],
                      "hp1": zero, "hp2": zero,
                      "int1": np.zeros(1), "int2": np.zeros(1)}
            first = True
        else:
            first = False

        y, self.z["bp"] = sosfilt(self.bp, x, zi=self.z["bp"])
        v = self._highpass(x, "hp0")
        if self.kind == "acc":
            v = self._highpass(self._integrate(v, "int1"), "hp1")
        d = self._highpass(self._integrate(v, "int2"), "hp2")

        cf = y * y
        if first:
            level = cf.mean()
            self.z["sta"] = np.array([level * (1 - 1 / (STA_S * self.fs))])
            self.z["lta"] = np.array([level * (1 - 1 / (LTA_S * self.fs))])
            self.z["dn"] = np.array([0.0])
        sta = self._averages(cf, "sta", STA_S)
        lta = self._averages(cf, "lta", LTA_S)
        dn = self._averages(d * d, "dn", LTA_S)
        ratio = np.divide(sta, lta, out=np.zeros_like(sta), where=lta > 1e-30)

        # Work on arrays that also hold the last 2 s of the previous packet.
        keep = len(self.tail_ratio)
        R = np.concatenate([self.tail_ratio, ratio])
        Y = np.concatenate([self.tail_y, y])
        D = np.concatenate([self.tail_d, d])
        V = np.concatenate([self.tail_v, v])
        base = t0 - keep / self.fs              # time of index 0
        clipped = self.clip_level is not None and raw_peak > self.clip_level

        picks = []
        i = keep                                # first new sample
        warm = int(WARMUP_S * self.fs) - self.n_seen
        while True:
            if self.trigger is None:
                if not self.armed:
                    quiet = np.nonzero(R[i:] < TRIGGER_OFF)[0]
                    late = int((self.last_pick_time + REARM_S - base) * self.fs) - i
                    j = quiet[0] if len(quiet) else len(R)
                    j = min(j, max(late, 0))
                    # Stay off while displacement is still being measured.
                    if self.pick is not None:
                        j = len(R)
                    if i + j >= len(R):
                        break
                    i += j
                    self.armed = True
                start = max(i, keep + max(warm, 0))
                hits = np.nonzero(R[start:] >= TRIGGER_ON)[0]
                if not len(hits):
                    break
                hit = start + hits[0]
                before = np.nonzero(R[max(hit - int(self.fs), 0):hit] < ONSET_RATIO)[0]
                onset = max(hit - int(self.fs), 0) + before[-1] if len(before) else hit
                # Noise levels from just before the energy arrived.
                q = max(onset - keep, 0)
                self.trigger = (float(base + hit / self.fs), float(base + onset / self.fs),
                                float(np.sqrt(lta[q])), float(np.sqrt(dn[q])))
                i = hit
            t_hit, t_onset, noise, noise_d = self.trigger
            a = round((t_hit + 0.15 - base) * self.fs)
            b = round((t_hit + CONFIRM_S - base) * self.fs)
            if b > len(R):
                break                           # wait for the next packet
            self.trigger = None
            self.armed = False
            self.last_pick_time = t_hit
            # A spike leaves only faint filter ringing; a real wave keeps going.
            sustained = np.sqrt(np.mean(Y[max(a, 0):b] ** 2))
            jolt = np.abs(Y[max(a - int(0.3 * self.fs), 0):max(a, 1)]).max()
            if sustained > 2.5 * noise and sustained > 0.1 * jolt:
                self.pick = ChannelPick(self.kind, t_onset, noise_d)
                self._measure(self.pick, D, V, base)
                picks.append(self.pick)
                i = min(b, len(R))
            else:
                i = min(b, len(R))

        if self.pick is not None:
            if not picks:
                self._measure(self.pick, D, V, base)
            self.pick.clipped |= clipped
            if self.pick.window >= PD_WINDOW_S:
                self.pick = None
        self.n_seen += len(x)
        self.tail_ratio, self.tail_y, self.tail_d = R[-keep:], Y[-keep:], D[-keep:]
        self.tail_v = V[-keep:]
        return picks

    def _measure(self, pick, D, V, base):
        """Fold new displacement samples into the pick's peak bins."""
        start = round((pick.time - base) * self.fs)
        idx = np.arange(max(start, 0), len(D))
        bins = ((idx - start) / self.fs / PD_BIN_S).astype(int)
        ok = bins < len(pick.bins)
        np.maximum.at(pick.bins, bins[ok], np.abs(D[idx[ok]]))
        np.maximum.at(pick.vbins, bins[ok], np.abs(V[idx[ok]]))
        pick.window = min((len(D) - start) / self.fs, PD_WINDOW_S)
