"""Delayed audio pass-through.

Captures one audio device (the virtual cable the TV3 browser plays into) and
plays it on another device (your speakers / headset) a chosen number of
seconds later. The delay can be changed live, from milliseconds to minutes.

How a delay change sounds:
  * more delay  -> the audio pauses briefly (silence) until the buffer has grown
  * less delay  -> the audio skips forward
Both use a short fade so there is no click.
"""
import threading

import numpy as np
import sounddevice as sd


def list_devices():
    """[(index, label, kind)] with kind 'in' or 'out'. Label = 'Name  [HostAPI]'."""
    apis = sd.query_hostapis()
    result = []
    for i, d in enumerate(sd.query_devices()):
        label = f"{d['name']}  [{apis[d['hostapi']]['name']}]"
        if d['max_input_channels'] > 0:
            result.append((i, label, 'in'))
        if d['max_output_channels'] > 0:
            result.append((i, label, 'out'))
    return result


def find_device(spec, kind, prefer_api='MME'):
    """Find a device index from a saved label or a name fragment. None = system default."""
    if not spec:
        return None
    devs = [(i, label) for i, label, k in list_devices() if k == kind]
    for i, label in devs:
        if label == spec:
            return i
    matches = [(i, label) for i, label in devs if spec.lower() in label.lower()]
    for i, label in matches:
        if f'[{prefer_api}]' in label:
            return i
    if matches:
        return matches[0][0]
    raise LookupError(f'No {"input" if kind == "in" else "output"} device matches "{spec}"')


def _ramp(n, up):
    r = np.linspace(0.0, 1.0, n, dtype=np.float32) if up else np.linspace(1.0, 0.0, n, dtype=np.float32)
    return r[:, None]


class DelayEngine:
    def __init__(self, input_device, output_device, samplerate=48000, max_delay_s=300.0,
                 deadband_ms=25, blocksize=1024):
        din = sd.query_devices(input_device, 'input')
        dout = sd.query_devices(output_device, 'output')
        self.in_ch = max(1, min(2, din['max_input_channels']))
        self.out_ch = max(1, min(2, dout['max_output_channels']))
        self.sr = int(samplerate)
        self.max_delay = float(max_delay_s)
        self.size = int((self.max_delay + 5) * self.sr)
        self.buf = np.zeros((self.size, self.in_ch), np.float32)
        self.w = 0            # total frames written
        self.r = 0            # total frames read
        self.target = 0       # wanted buffer delay in frames
        self.lock = threading.Lock()
        self.deadband = int(deadband_ms / 1000 * self.sr)
        self.fade_n = int(0.006 * self.sr)
        self.playing = False
        self.holding = False
        self.gain = 1.0
        self.muted = False
        self.peak_in = 0.0
        self.peak_out = 0.0
        self.corrections = 0
        self.blocksize = blocksize
        self._in = sd.InputStream(device=input_device, samplerate=self.sr, channels=self.in_ch,
                                  dtype='float32', blocksize=blocksize, callback=self._in_cb)
        self._out = sd.OutputStream(device=output_device, samplerate=self.sr, channels=self.out_ch,
                                    dtype='float32', blocksize=blocksize, callback=self._out_cb)

    # ---------- public API ----------
    def start(self):
        self._in.start()
        self._out.start()

    def stop(self):
        for s in (self._in, self._out):
            try:
                s.stop()
                s.close()
            except Exception:
                pass

    @property
    def io_latency(self):
        """Seconds added by the sound card drivers (capture + playback)."""
        return float(self._in.latency) + float(self._out.latency)

    def set_delay(self, total_s):
        """Total delay you hear, including driver latency."""
        buffer_s = min(max(0.0, total_s - self.io_latency), self.max_delay)
        with self.lock:
            self.target = int(round(buffer_s * self.sr))

    def current_delay(self):
        with self.lock:
            return (self.w - self.r) / self.sr + self.io_latency

    def min_delay(self):
        return self.io_latency

    def take_peaks(self):
        p = (self.peak_in, self.peak_out)
        self.peak_in = self.peak_out = 0.0
        return p

    # ---------- ring buffer ----------
    def _write(self, data):
        n = len(data)
        start = self.w % self.size
        end = start + n
        if end <= self.size:
            self.buf[start:end] = data
        else:
            k = self.size - start
            self.buf[start:] = data[:k]
            self.buf[:n - k] = data[k:]
        self.w += n
        # Reader fell more than the buffer behind (should not happen): catch up.
        if self.w - self.r > self.size - 2 * self.blocksize:
            self.r = self.w - (self.size - 2 * self.blocksize)

    def _read(self, n):
        start = self.r % self.size
        end = start + n
        if end <= self.size:
            seg = self.buf[start:end].copy()
        else:
            k = self.size - start
            seg = np.concatenate((self.buf[start:], self.buf[:n - k]))
        self.r += n
        return seg

    # ---------- audio callbacks ----------
    def _in_cb(self, indata, frames, time_info, status):
        with self.lock:
            self._write(indata)
        pk = float(np.abs(indata).max()) if frames else 0.0
        if pk > self.peak_in:
            self.peak_in = pk

    def _out_cb(self, outdata, frames, time_info, status):
        out = np.zeros((frames, self.in_ch), np.float32)
        with self.lock:
            pos = 0
            avail = self.w - self.r
            diff = self.target - avail
            if diff > self.deadband or avail < frames or (self.holding and diff > 0):
                # Need MORE delay (or not enough audio yet): pause output, let buffer grow
                # until the target is reached exactly (may take several blocks).
                if self.playing:
                    n = min(self.fade_n, avail, frames)
                    if n > 0:
                        out[:n] = self._read(n) * _ramp(n, up=False)
                    pos = n
                    diff += n
                    self.playing = False
                    self.corrections += 1
                if avail < frames:
                    hold = frames - pos
                    self.holding = True
                else:
                    hold = min(frames - pos, max(0, diff))
                    self.holding = diff - hold > 0
                pos += hold  # silence (already zeros)
            elif diff < -self.deadband:
                # Need LESS delay: skip forward.
                if self.playing:
                    n = min(self.fade_n, frames)
                    out[:n] = self._read(n) * _ramp(n, up=False)
                    pos = n
                    self.playing = False
                avail = self.w - self.r
                skip = min(-diff, avail - (frames - pos))
                if skip > 0:
                    self.r += skip
                self.corrections += 1
            n = frames - pos
            if n > 0:
                if self.w - self.r >= n:
                    seg = self._read(n)
                    if not self.playing:
                        k = min(self.fade_n, n)
                        seg[:k] *= _ramp(k, up=True)
                        self.playing = True
                    out[pos:] = seg
                else:
                    self.playing = False

        if self.in_ch == self.out_ch:
            mapped = out
        elif self.in_ch == 1:
            mapped = np.repeat(out, self.out_ch, axis=1)
        else:
            mapped = out[:, :self.out_ch]
        g = 0.0 if self.muted else self.gain
        outdata[:] = mapped * g
        pk = float(np.abs(outdata).max()) if frames else 0.0
        if pk > self.peak_out:
            self.peak_out = pk
