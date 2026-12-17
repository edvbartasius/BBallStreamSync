"""Launches and watches the video player (mpv preferred, VLC as fallback).

With mpv the controller talks to the player over its IPC pipe 4x per second
(position, frozen/buffering state, how much is buffered) and can send
commands (mute, on-screen messages). With VLC it can only launch it.
"""
import glob
import itertools
import json
import os
import queue
import shutil
import subprocess
import threading
import time

_counter = itertools.count(1)


def find_mpv(configured=''):
    cands = [configured] if configured else []
    cands.append(shutil.which('mpv') or '')
    la = os.environ.get('LOCALAPPDATA', '')
    cands.append(os.path.join(la, 'Microsoft', 'WinGet', 'Links', 'mpv.exe'))
    cands += glob.glob(os.path.join(la, 'Microsoft', 'WinGet', 'Packages', 'shinchiro.mpv*', '**', 'mpv.exe'),
                       recursive=True)
    cands += [r'C:\Program Files\mpv\mpv.exe', os.path.join(la, 'Programs', 'mpv', 'mpv.exe')]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def find_vlc(configured=''):
    for c in [configured, shutil.which('vlc') or '', r'C:\Program Files\VideoLAN\VLC\vlc.exe',
              r'C:\Program Files (x86)\VideoLAN\VLC\vlc.exe']:
        if c and os.path.isfile(c):
            return c
    return None


class MpvIPC:
    """Minimal synchronous JSON IPC client over mpv's Windows named pipe."""

    def __init__(self, pipe_path, proc, timeout=15.0):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.f = open(pipe_path, 'r+b', buffering=0)
                break
            except OSError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise ConnectionError('Could not connect to mpv')
                time.sleep(0.1)
        self.buf = b''
        self.req = 0
        self.command(['disable_event', 'all'])

    def _readline(self):
        while b'\n' not in self.buf:
            chunk = self.f.read(65536)
            if not chunk:
                raise ConnectionError('mpv closed the pipe')
            self.buf += chunk
        line, self.buf = self.buf.split(b'\n', 1)
        return line

    def command(self, args):
        self.req += 1
        rid = self.req
        self.f.write(json.dumps({'command': args, 'request_id': rid}).encode() + b'\n')
        while True:
            obj = json.loads(self._readline() or b'{}')
            if obj.get('request_id') == rid:
                return obj.get('data') if obj.get('error') == 'success' else None

    def close(self):
        try:
            self.f.close()
        except Exception:
            pass


class VideoController:
    """Runs one player at a time. Events go to on_event(dict) (called from a worker thread)."""

    def __init__(self, on_event, log_dir):
        self.on_event = on_event
        self.log_dir = log_dir
        self.cmds = queue.Queue()
        self.proc = None
        self.thread = None
        self.stop_flag = threading.Event()
        self.settings = None

    # ---------- public ----------
    def start(self, settings):
        """settings: dict with player, mpv_path, vlc_path, url, referer, user_agent, headers(list),
        start_behind_segments, cache_secs, auto_restart, stall_restart_s, title."""
        self.stop()
        self.settings = dict(settings)
        self.stop_flag = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(self.stop_flag,), daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_flag.set()
        self._kill()
        if self.thread and self.thread.is_alive() and threading.current_thread() is not self.thread:
            self.thread.join(timeout=3)
        self.thread = None

    def restart(self):
        if self.settings:
            self.start(self.settings)
            self.on_event({'type': 'restarting', 'why': 'manual'})

    def send(self, *args):
        self.cmds.put(list(args))

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    # ---------- internals ----------
    def _kill(self):
        p = self.proc
        if p and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=3)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def _build_cmd(self, s, pipe):
        url = s['url']
        if s['player'] == 'mpv':
            exe = find_mpv(s.get('mpv_path', ''))
            if not exe:
                raise FileNotFoundError('mpv not found. Install it with:  winget install shinchiro.mpv')
            cache = int(s.get('cache_secs', 120))
            cmd = [exe, url,
                   f'--input-ipc-server={pipe}',
                   '--force-window=immediate', '--idle=no', '--keep-open=no',
                   f'--title={s.get("title", "StreamSync video")}',
                   '--ytdl=no',
                   '--rebase-start-time=no',            # real timestamps -> survives reconnects
                   '--cache=yes', f'--cache-secs={cache}', f'--demuxer-readahead-secs={cache}',
                   '--demuxer-max-bytes=1GiB', '--demuxer-max-back-bytes=256MiB',
                   '--cache-pause-wait=2',
                   f'--demuxer-lavf-o=live_start_index=-{int(s.get("start_behind_segments", 10))}',
                   '--network-timeout=20',
                   '--mute=yes',
                   '--osd-level=1']
            if s.get('referer'):
                cmd.append(f'--referrer={s["referer"]}')
            if s.get('user_agent'):
                cmd.append(f'--user-agent={s["user_agent"]}')
            for h in s.get('headers', []):
                cmd.append(f'--http-header-fields-append={h}')
            return cmd
        exe = find_vlc(s.get('vlc_path', ''))
        if not exe:
            raise FileNotFoundError('VLC not found')
        cmd = [exe, url, f'--network-caching={int(s.get("cache_secs", 120)) * 1000}', '--no-audio',
               '--no-video-title-show']
        if s.get('referer'):
            cmd.append(f'--http-referrer={s["referer"]}')
        if s.get('user_agent'):
            cmd.append(f'--http-user-agent={s["user_agent"]}')
        return cmd

    def _run(self, stop_flag):
        s = self.settings
        first = True
        while not stop_flag.is_set():
            if not first:
                self.on_event({'type': 'restarting', 'why': 'auto'})
            first = False
            pipe = rf'\\.\pipe\streamsync-mpv-{os.getpid()}-{next(_counter)}'
            log_path = os.path.join(self.log_dir, 'player.log')
            try:
                cmd = self._build_cmd(s, pipe)
                logf = open(log_path, 'w', encoding='utf-8', errors='replace')
                self.proc = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT,
                                             stdin=subprocess.DEVNULL,
                                             creationflags=subprocess.CREATE_NO_WINDOW)
            except Exception as e:
                self.on_event({'type': 'error', 'text': str(e)})
                return
            self.on_event({'type': 'started', 'player': s['player']})
            reason = ''
            if s['player'] == 'mpv':
                reason = self._watch_mpv(pipe, stop_flag)
            while self.proc.poll() is None and not stop_flag.is_set():
                time.sleep(0.25)
            self._kill()
            logf.close()
            tail = ''
            try:
                with open(log_path, encoding='utf-8', errors='replace') as f:
                    tail = ''.join(f.readlines()[-6:]).strip()
            except Exception:
                pass
            self.on_event({'type': 'exited', 'code': self.proc.returncode, 'reason': reason,
                           'log': tail, 'user_stop': stop_flag.is_set()})
            if stop_flag.is_set() or not s.get('auto_restart', True):
                return
            # wait a bit before reconnecting
            for _ in range(12):
                if stop_flag.is_set():
                    return
                time.sleep(0.25)

    def _watch_mpv(self, pipe, stop_flag):
        try:
            ipc = MpvIPC(pipe, self.proc)
        except Exception as e:
            return f'IPC: {e}'
        s = self.settings
        stall_since = None
        try:
            while self.proc.poll() is None and not stop_flag.is_set():
                while not self.cmds.empty():
                    ipc.command(self.cmds.get_nowait())
                t0 = time.monotonic()
                pos = ipc.command(['get_property', 'time-pos'])
                t1 = time.monotonic()
                pfc = bool(ipc.command(['get_property', 'paused-for-cache']))
                paused = bool(ipc.command(['get_property', 'pause']))
                cache = ipc.command(['get_property', 'demuxer-cache-duration'])
                now = (t0 + t1) / 2
                self.on_event({'type': 'status', 'now': now, 'pos': pos, 'buffering': pfc,
                               'paused': paused, 'cache': cache})
                if pfc:
                    stall_since = stall_since or now
                    limit = float(s.get('stall_restart_s', 30))
                    if s.get('auto_restart', True) and limit > 0 and now - stall_since > limit:
                        self._kill()
                        return f'frozen for over {int(limit)} s'
                else:
                    stall_since = None
                time.sleep(0.25)
        except (ConnectionError, OSError, ValueError):
            pass
        finally:
            ipc.close()
        return ''
