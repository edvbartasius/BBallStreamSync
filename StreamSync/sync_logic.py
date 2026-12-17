"""Keeps the TV3 audio delay locked to the video when the video freezes.

mpv reports the stream's real timestamps (we start it with
--rebase-start-time=no). Let v = wall_clock - video_timestamp:

  * while the video plays normally, v stays constant
  * while it is frozen / buffering / paused, v grows 1 s per second
  * after a reconnect, v changes by however much further behind (or ahead)
    the player landed

The audio delay needed is always  k + v  for a constant k that is set when
you sync (tap marks or nudges). So the delay follows every freeze by itself.
"""


class LagTracker:
    def __init__(self, noise=0.08, max_jump=15.0, max_restart_jump=120.0):
        self.noise = noise                      # ignore timestamp jitter below this (s)
        self.max_jump = max_jump                # bigger mid-play jumps = timestamp reset, ignore
        self.max_restart_jump = max_restart_jump
        self.reset()

    def reset(self):
        self.k = None
        self.v_f = None      # filtered v (what the delay follows)
        self.v_raw = None
        self.t = None
        self.v_sync = None
        self.restarted = False

    def note_restart(self):
        self.restarted = True

    def calibrate(self, delay, manual=True):
        """The delay was set by hand: remember it relative to the current video lag."""
        if self.v_f is not None:
            self.k = delay - self.v_f
            if manual:
                self.v_sync = self.v_f

    def moved_since_sync(self):
        """Seconds the video has fallen behind (+) since the last manual sync."""
        if self.v_f is None or self.v_sync is None:
            return 0.0
        return self.v_f - self.v_sync

    def update(self, now, pos, stalled, delay):
        """Feed one sample. Returns (new_delay_or_None, message_or_None)."""
        v = now - pos
        if self.v_f is None:
            self.v_f = self.v_raw = self.v_sync = v
            self.t = now
            self.k = delay - v
            self.restarted = False
            return None, None

        dwall = now - self.t
        dv = v - self.v_raw
        msg = None
        if self.restarted:
            self.restarted = False
            self.v_f = v
            if abs(dv) <= self.max_restart_jump:
                if abs(dv) >= 0.05:
                    msg = f'Video reconnected: audio delay moved {dv:+.2f} s to match'
            else:
                self.k = delay - v
                self.v_sync = v
                msg = 'Video reconnected with new timestamps: check sync (F8 / F9)'
        elif -1.0 <= dv <= dwall + 1.0:
            # normal playback, or a freeze/pause in progress
            if stalled or abs(v - self.v_f) >= self.noise:
                self.v_f = v
        elif abs(dv) <= self.max_jump:
            self.v_f = v
            msg = f'Video skipped {-dv:+.2f} s: audio delay adjusted'
        else:
            self.v_f = self.v_sync = v
            self.k = delay - v
            msg = f'Video timestamps jumped ({-dv:+.1f} s): ignored, check sync (F8 / F9)'
        self.v_raw = v
        self.t = now
        new = self.k + self.v_f
        return (new if abs(new - delay) > 1e-6 else None), msg
