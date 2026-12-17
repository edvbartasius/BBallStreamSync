"""StreamSync: HD video from one stream + TV3 commentary audio, kept in sync.

Run with StreamSync.bat (or: .venv\\Scripts\\pythonw.exe streamsync.py).
See README.md for setup.
"""
import copy
import json
import os
import queue
import shutil
import subprocess
import sys
import time
import tkinter as tk
import traceback
import webbrowser
import winreg
from tkinter import filedialog, messagebox, simpledialog, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from hotkeys import HotkeyListener  # noqa: E402
from sync_logic import LagTracker  # noqa: E402
from video_player import VideoController, find_mpv  # noqa: E402

CONFIG_PATH = os.path.join(HERE, 'config.json')

DEFAULT_PROFILE = {
    'tv3_url': 'https://play.tv3.lt/lives/tv3-lt,live-2831094',
    'video_url': '',
    'referer': '',
    'user_agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'headers': [],
    'player': 'mpv',
    'start_behind_segments': 10,
    'cache_secs': 120,
    'delay_s': 30.0,
}

DEFAULT_CONFIG = {
    'active_profile': 'TV3 + HD video',
    'profiles': {'TV3 + HD video': DEFAULT_PROFILE},
    'browser': 'auto',   # 'auto', a label from the list in the app, 'System default', or a full .exe path
    'mpv_path': '',
    'vlc_path': '',
    'audio': {'input': 'CABLE Output', 'output': '', 'host_api': 'MME',
              'samplerate': 48000, 'max_delay_s': 300, 'volume': 1.0},
    'auto_restart': True,
    'stall_restart_s': 30,
    'lock_to_video': True,
    'nudge_small_s': 0.1,
    'nudge_big_s': 1.0,
    'hotkeys': {
        'mark_tv3': 'F8',
        'mark_video': 'F9',
        'audio_earlier_small': 'Ctrl+Alt+Left',
        'audio_later_small': 'Ctrl+Alt+Right',
        'audio_earlier_big': 'Ctrl+Alt+Down',
        'audio_later_big': 'Ctrl+Alt+Up',
        'cycle_listen': 'Ctrl+Alt+L',
        'toggle_lock': 'Ctrl+Alt+K',
        'restart_video': 'Ctrl+Alt+R',
    },
}

LISTEN_MODES = [('tv3', 'TV3 audio'), ('video', 'Video audio'), ('both', 'Both (for echo check)')]


def _merge(defaults, data):
    out = copy.deepcopy(defaults)
    for k, v in data.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k != 'profiles':
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config():
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding='utf-8') as f:
            cfg = _merge(DEFAULT_CONFIG, json.load(f))
    else:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
    for name, p in list(cfg['profiles'].items()):
        cfg['profiles'][name] = _merge(DEFAULT_PROFILE, p)
    if cfg['active_profile'] not in cfg['profiles']:
        cfg['active_profile'] = next(iter(cfg['profiles']))
    return cfg


def save_config(cfg):
    tmp = CONFIG_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CONFIG_PATH)


def resolve_browser(name):
    if not name or name.lower() == 'default':
        return None
    if os.path.isfile(name):
        return name
    found = shutil.which(name)
    if found:
        return found
    exe = name if name.lower().endswith('.exe') else name + '.exe'
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, rf'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}') as k:
                path = winreg.QueryValue(k, None)
                if path and os.path.isfile(path.strip('"')):
                    return path.strip('"')
        except OSError:
            pass
    return None


# (label, App Paths name, usual install locations)
KNOWN_BROWSERS = [
    ('Firefox', 'firefox', [r'%ProgramFiles%\Mozilla Firefox\firefox.exe']),
    ('Brave', 'brave', [r'%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe',
                        r'%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe']),
    ('Chrome', 'chrome', [r'%ProgramFiles%\Google\Chrome\Application\chrome.exe',
                          r'%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe']),
    ('Edge', 'msedge', [r'%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe']),
    ('Opera', 'opera', [r'%LOCALAPPDATA%\Programs\Opera\opera.exe']),
    ('Vivaldi', 'vivaldi', [r'%LOCALAPPDATA%\Vivaldi\Application\vivaldi.exe']),
    ('LibreWolf', 'librewolf', [r'%ProgramFiles%\LibreWolf\librewolf.exe']),
]
BROWSER_DEFAULT = 'System default'
BROWSER_PICK = 'Choose .exe…'


def detect_browsers():
    """{label: exe path} for the browsers installed on this PC."""
    found = {}
    for label, name, paths in KNOWN_BROWSERS:
        exe = resolve_browser(name)
        if not exe:
            exe = next((os.path.expandvars(p) for p in paths if os.path.isfile(os.path.expandvars(p))), None)
        if exe:
            found[label] = exe
    return found


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.q = queue.Queue()
        self.engine = None
        self.video = VideoController(lambda e: self.q.put(('video', e)), HERE)
        self.tracker = LagTracker()
        self.delay = float(self.profile()['delay_s'])
        self.marks = {}
        self.listen = 'tv3'
        self.vstate = {}
        self.hotkeys = None
        self.audio_mod = None

        root.title('StreamSync: TV3 audio + HD video')
        root.minsize(760, 640)
        self._build()
        self._load_profile_into_ui()
        self._refresh_devices()
        self._start_hotkeys()
        root.protocol('WM_DELETE_WINDOW', self.on_close)
        root.report_callback_exception = self._tk_error
        root.after(100, self._tick)
        if not find_mpv(self.cfg['mpv_path']):
            self.log('mpv not found: run setup.ps1 (or: winget install shinchiro.mpv). VLC works too, '
                     'but cannot follow freezes automatically.')

    # ------------------------------------------------------------------ helpers
    def profile(self):
        return self.cfg['profiles'][self.cfg['active_profile']]

    def log(self, text):
        stamp = time.strftime('%H:%M:%S')
        self.logbox.configure(state='normal')
        self.logbox.insert('end', f'{stamp}  {text}\n')
        lines = int(self.logbox.index('end-1c').split('.')[0])
        if lines > 500:
            self.logbox.delete('1.0', f'{lines - 500}.0')
        self.logbox.see('end')
        self.logbox.configure(state='disabled')

    def _tk_error(self, exc, val, tb):
        self.log('ERROR: ' + ''.join(traceback.format_exception_only(exc, val)).strip())
        with open(os.path.join(HERE, 'error.log'), 'a', encoding='utf-8') as f:
            f.write(''.join(traceback.format_exception(exc, val, tb)) + '\n')

    def osd(self, text, ms=1500):
        if self.video.running() and self.video.settings and self.video.settings.get('player') == 'mpv':
            self.video.send('show-text', text, ms)

    # ------------------------------------------------------------------ UI
    def _build(self):
        pad = {'padx': 6, 'pady': 3}
        main = ttk.Frame(self.root, padding=8)
        main.pack(fill='both', expand=True)
        main.columnconfigure(0, weight=1)

        # --- profile
        pf = ttk.LabelFrame(main, text='Profile')
        pf.grid(row=0, column=0, sticky='ew', **pad)
        self.profile_var = tk.StringVar()
        self.profile_box = ttk.Combobox(pf, textvariable=self.profile_var, state='readonly', width=34)
        self.profile_box.grid(row=0, column=0, **pad)
        self.profile_box.bind('<<ComboboxSelected>>', lambda e: self.switch_profile(self.profile_var.get()))
        ttk.Button(pf, text='Save', command=self.save_profile).grid(row=0, column=1, **pad)
        ttk.Button(pf, text='New / copy…', command=self.new_profile).grid(row=0, column=2, **pad)
        ttk.Button(pf, text='Delete', command=self.delete_profile).grid(row=0, column=3, **pad)
        ttk.Button(pf, text='Open config.json', command=lambda: os.startfile(CONFIG_PATH)).grid(row=0, column=4, **pad)

        # --- sources
        sf = ttk.LabelFrame(main, text='Sources')
        sf.grid(row=1, column=0, sticky='ew', **pad)
        sf.columnconfigure(1, weight=1)
        self.v = {k: tk.StringVar() for k in ('tv3_url', 'video_url', 'referer', 'user_agent', 'headers',
                                               'player', 'start_behind_segments', 'cache_secs')}
        r = 0
        ttk.Label(sf, text='TV3 page').grid(row=r, column=0, sticky='w', **pad)
        ttk.Entry(sf, textvariable=self.v['tv3_url']).grid(row=r, column=1, sticky='ew', **pad)
        bf = ttk.Frame(sf)
        bf.grid(row=r, column=2, sticky='e')
        self.browsers = detect_browsers()
        saved = self.cfg['browser']
        values = list(self.browsers) + [BROWSER_DEFAULT]
        if saved not in values and os.path.isfile(saved):
            values.append(saved)
        if saved not in values:  # 'auto' or a browser that is gone
            saved = next(iter(self.browsers), BROWSER_DEFAULT)
        self.browser_var = tk.StringVar(value=saved)
        self.browser_box = ttk.Combobox(bf, textvariable=self.browser_var, values=values + [BROWSER_PICK],
                                        state='readonly', width=14)
        self.browser_box.pack(side='left', padx=(0, 4))
        self.browser_box.bind('<<ComboboxSelected>>', lambda e: self._browser_chosen())
        ttk.Button(bf, text='Open TV3', command=self.open_tv3).pack(side='left', padx=(0, 6))
        r += 1
        ttk.Label(sf, text='Video stream (.m3u8)').grid(row=r, column=0, sticky='w', **pad)
        ttk.Entry(sf, textvariable=self.v['video_url']).grid(row=r, column=1, sticky='ew', **pad)
        ttk.Button(sf, text='Paste', command=lambda: self._paste('video_url')).grid(row=r, column=2, **pad)
        r += 1
        ttk.Label(sf, text='Referer').grid(row=r, column=0, sticky='w', **pad)
        ttk.Entry(sf, textvariable=self.v['referer']).grid(row=r, column=1, sticky='ew', **pad)
        ttk.Button(sf, text='Paste', command=lambda: self._paste('referer')).grid(row=r, column=2, **pad)
        r += 1
        ttk.Label(sf, text='User-Agent').grid(row=r, column=0, sticky='w', **pad)
        ttk.Entry(sf, textvariable=self.v['user_agent']).grid(row=r, column=1, columnspan=2, sticky='ew', **pad)
        r += 1
        ttk.Label(sf, text='Extra headers').grid(row=r, column=0, sticky='w', **pad)
        ttk.Entry(sf, textvariable=self.v['headers']).grid(row=r, column=1, columnspan=2, sticky='ew', **pad)
        r += 1
        opts = ttk.Frame(sf)
        opts.grid(row=r, column=0, columnspan=3, sticky='w')
        ttk.Label(opts, text='Player').pack(side='left', padx=6)
        ttk.Combobox(opts, textvariable=self.v['player'], values=['mpv', 'vlc'], width=5,
                     state='readonly').pack(side='left')
        ttk.Label(opts, text='Start behind live (segments)').pack(side='left', padx=(14, 4))
        ttk.Spinbox(opts, textvariable=self.v['start_behind_segments'], from_=3, to=60, width=4).pack(side='left')
        ttk.Label(opts, text='Max buffer (s)').pack(side='left', padx=(14, 4))
        ttk.Spinbox(opts, textvariable=self.v['cache_secs'], from_=10, to=600, width=5).pack(side='left')
        self.autorestart_var = tk.BooleanVar(value=self.cfg['auto_restart'])
        ttk.Checkbutton(opts, text='Auto-reconnect', variable=self.autorestart_var).pack(side='left', padx=14)
        r += 1
        vb = ttk.Frame(sf)
        vb.grid(row=r, column=0, columnspan=3, sticky='ew')
        ttk.Button(vb, text='▶ Start video', command=self.start_video).pack(side='left', padx=6, pady=4)
        ttk.Button(vb, text='⟳ Restart video', command=self.restart_video).pack(side='left', padx=2)
        ttk.Button(vb, text='■ Stop video', command=self.stop_video).pack(side='left', padx=2)
        ttk.Button(vb, text='Player log', command=self._open_player_log).pack(side='left', padx=2)
        self.video_status = ttk.Label(vb, text='Video: stopped')
        self.video_status.pack(side='left', padx=12)

        # --- audio
        af = ttk.LabelFrame(main, text='TV3 audio (delayed)')
        af.grid(row=2, column=0, sticky='ew', **pad)
        af.columnconfigure(1, weight=1)
        self.in_var = tk.StringVar()
        self.out_var = tk.StringVar()
        ttk.Label(af, text='Capture from').grid(row=0, column=0, sticky='w', **pad)
        self.in_box = ttk.Combobox(af, textvariable=self.in_var, state='readonly')
        self.in_box.grid(row=0, column=1, sticky='ew', **pad)
        ttk.Button(af, text='Refresh', command=self._refresh_devices).grid(row=0, column=2, **pad)
        ttk.Label(af, text='Play to').grid(row=1, column=0, sticky='w', **pad)
        self.out_box = ttk.Combobox(af, textvariable=self.out_var, state='readonly')
        self.out_box.grid(row=1, column=1, sticky='ew', **pad)
        ab = ttk.Frame(af)
        ab.grid(row=2, column=0, columnspan=3, sticky='ew')
        self.audio_btn = ttk.Button(ab, text='▶ Start audio', command=self.toggle_audio)
        self.audio_btn.pack(side='left', padx=6, pady=4)
        ttk.Label(ab, text='Volume').pack(side='left', padx=(10, 2))
        self.vol_var = tk.DoubleVar(value=self.cfg['audio'].get('volume', 1.0))
        ttk.Scale(ab, from_=0, to=2, variable=self.vol_var, length=120,
                  command=lambda _=None: self._apply_volume()).pack(side='left')
        ttk.Label(ab, text='In').pack(side='left', padx=(12, 2))
        self.meter_in = ttk.Progressbar(ab, length=90, maximum=100)
        self.meter_in.pack(side='left')
        ttk.Label(ab, text='Out').pack(side='left', padx=(8, 2))
        self.meter_out = ttk.Progressbar(ab, length=90, maximum=100)
        self.meter_out.pack(side='left')
        self.audio_status = ttk.Label(ab, text='Audio: stopped')
        self.audio_status.pack(side='left', padx=12)

        # --- sync
        yf = ttk.LabelFrame(main, text='Sync: how much later the TV3 audio plays')
        yf.grid(row=3, column=0, sticky='ew', **pad)
        self.delay_label = ttk.Label(yf, text='', font=('Segoe UI', 22, 'bold'))
        self.delay_label.grid(row=0, column=0, rowspan=2, padx=12, pady=4)
        nb = ttk.Frame(yf)
        nb.grid(row=0, column=1, sticky='w')
        for txt, d in (('−1 s', -1), ('−0.1', -0.1), ('−0.02', -0.02), ('+0.02', 0.02), ('+0.1', 0.1), ('+1 s', 1)):
            ttk.Button(nb, text=txt, width=6, command=lambda d=d: self.nudge(d)).pack(side='left', padx=2, pady=2)
        self.set_entry = ttk.Entry(nb, width=8)
        self.set_entry.pack(side='left', padx=(10, 2))
        self.set_entry.bind('<Return>', lambda e: self._set_from_entry())
        ttk.Button(nb, text='Set', width=5, command=self._set_from_entry).pack(side='left')
        mb = ttk.Frame(yf)
        mb.grid(row=1, column=1, sticky='w')
        ttk.Button(mb, text='Mark TV3 picture (F8)', command=lambda: self.mark('tv3')).pack(side='left', padx=2, pady=2)
        ttk.Button(mb, text='Mark video picture (F9)', command=lambda: self.mark('video')).pack(side='left', padx=2)
        self.lock_var = tk.BooleanVar(value=self.cfg['lock_to_video'])
        ttk.Checkbutton(mb, text='Follow video freezes (mpv)', variable=self.lock_var,
                        command=self._lock_changed).pack(side='left', padx=12)
        lb = ttk.Frame(yf)
        lb.grid(row=2, column=0, columnspan=2, sticky='w', padx=6)
        ttk.Label(lb, text='Listen to:').pack(side='left')
        self.listen_var = tk.StringVar(value='tv3')
        for key, label in LISTEN_MODES:
            ttk.Radiobutton(lb, text=label, value=key, variable=self.listen_var,
                            command=lambda: self.set_listen(self.listen_var.get())).pack(side='left', padx=4)
        self.sync_info = ttk.Label(yf, text='', foreground='#555')
        self.sync_info.grid(row=3, column=0, columnspan=2, sticky='w', padx=8, pady=(0, 4))

        # --- hotkeys help + log
        hk = self.cfg['hotkeys']
        help_text = (f"Hotkeys (work everywhere): {hk['mark_tv3']} / {hk['mark_video']} mark the same moment on "
                     f"TV3 / video  ·  {hk['audio_earlier_small']} {hk['audio_later_small']} ±"
                     f"{self.cfg['nudge_small_s']} s  ·  {hk['audio_earlier_big']} {hk['audio_later_big']} ±"
                     f"{self.cfg['nudge_big_s']} s  ·  {hk['cycle_listen']} listen  ·  {hk['toggle_lock']} "
                     f"follow  ·  {hk['restart_video']} restart video")
        ttk.Label(main, text=help_text, wraplength=740, foreground='#444').grid(row=4, column=0, sticky='w', **pad)
        lf = ttk.Frame(main)
        lf.grid(row=5, column=0, sticky='nsew', **pad)
        main.rowconfigure(5, weight=1)
        self.logbox = tk.Text(lf, height=9, state='disabled', wrap='word', font=('Consolas', 9))
        sb = ttk.Scrollbar(lf, command=self.logbox.yview)
        self.logbox.configure(yscrollcommand=sb.set)
        self.logbox.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')

    def _paste(self, key):
        try:
            self.v[key].set(self.root.clipboard_get().strip())
        except tk.TclError:
            pass

    def _open_player_log(self):
        p = os.path.join(HERE, 'player.log')
        if os.path.exists(p):
            os.startfile(p)

    # ------------------------------------------------------------------ profiles
    def _load_profile_into_ui(self):
        names = list(self.cfg['profiles'])
        self.profile_box['values'] = names
        self.profile_var.set(self.cfg['active_profile'])
        p = self.profile()
        for k in self.v:
            val = p.get(k, '')
            if k == 'headers':
                val = ' | '.join(val)
            self.v[k].set(str(val))
        self.delay = float(p['delay_s'])
        if self.engine:
            self.engine.set_delay(self.delay)
        self._refresh_delay_label()

    def _collect_profile(self):
        def num(key, default):
            try:
                return int(float(self.v[key].get()))
            except ValueError:
                return default
        return {
            'tv3_url': self.v['tv3_url'].get().strip(),
            'video_url': self.v['video_url'].get().strip(),
            'referer': self.v['referer'].get().strip(),
            'user_agent': self.v['user_agent'].get().strip(),
            'headers': [h.strip() for h in self.v['headers'].get().split('|') if h.strip()],
            'player': self.v['player'].get() or 'mpv',
            'start_behind_segments': num('start_behind_segments', 10),
            'cache_secs': num('cache_secs', 120),
            'delay_s': round(self.delay, 3),
        }

    def _store_ui_state(self):
        self.cfg['profiles'][self.cfg['active_profile']] = self._collect_profile()
        self.cfg['audio']['input'] = self.in_var.get()
        self.cfg['audio']['output'] = '' if self.out_var.get().startswith('(system') else self.out_var.get()
        self.cfg['audio']['volume'] = round(self.vol_var.get(), 2)
        self.cfg['auto_restart'] = self.autorestart_var.get()
        self.cfg['lock_to_video'] = self.lock_var.get()
        self.cfg['browser'] = self.browser_var.get()

    def save_profile(self):
        self._store_ui_state()
        save_config(self.cfg)
        self.log(f'Saved profile "{self.cfg["active_profile"]}"')

    def switch_profile(self, name):
        if name == self.cfg['active_profile']:
            return
        self._store_ui_state()
        self.cfg['active_profile'] = name
        self._load_profile_into_ui()
        self.tracker.reset()
        save_config(self.cfg)
        self.log(f'Switched to profile "{name}" (delay {self.delay:.2f} s). Restart the video to use its URL.')

    def new_profile(self):
        name = simpledialog.askstring('New profile', 'Name (copies the current settings):', parent=self.root)
        if not name:
            return
        self._store_ui_state()
        self.cfg['profiles'][name] = copy.deepcopy(self._collect_profile())
        self.cfg['active_profile'] = name
        self._load_profile_into_ui()
        save_config(self.cfg)

    def delete_profile(self):
        if len(self.cfg['profiles']) <= 1:
            return
        name = self.cfg['active_profile']
        if not messagebox.askyesno('Delete profile', f'Delete profile "{name}"?', parent=self.root):
            return
        del self.cfg['profiles'][name]
        self.cfg['active_profile'] = next(iter(self.cfg['profiles']))
        self._load_profile_into_ui()
        save_config(self.cfg)

    # ------------------------------------------------------------------ TV3 + video
    def open_tv3(self):
        url = self.v['tv3_url'].get().strip()
        if not url:
            return
        choice = self.browser_var.get()
        exe = None
        if choice in self.browsers:
            exe = self.browsers[choice]
        elif choice != BROWSER_DEFAULT and os.path.isfile(choice):
            exe = choice
        if exe:
            subprocess.Popen([exe, url])
            self.log(f'Opened TV3 in {os.path.basename(exe)}. Its sound must go to "CABLE Input" (see README).')
        else:
            webbrowser.open(url)
            self.log('Opened TV3 in the default browser.')

    def _browser_chosen(self):
        if self.browser_var.get() == BROWSER_PICK:
            path = filedialog.askopenfilename(title='Browser for TV3', filetypes=[('Programs', '*.exe')],
                                              parent=self.root)
            if path:
                path = os.path.normpath(path)
                self.browser_box['values'] = list(self.browser_box['values'][:-1]) + [path, BROWSER_PICK]
                self.browser_var.set(path)
            else:
                self.browser_var.set(self.cfg['browser'] if self.cfg['browser'] != 'auto' else BROWSER_DEFAULT)
        self.cfg['browser'] = self.browser_var.get()

    def _video_settings(self):
        p = self._collect_profile()
        p.update({'url': p['video_url'], 'mpv_path': self.cfg['mpv_path'], 'vlc_path': self.cfg['vlc_path'],
                  'auto_restart': self.autorestart_var.get(), 'stall_restart_s': self.cfg['stall_restart_s'],
                  'title': f'StreamSync video: {self.cfg["active_profile"]}'})
        return p

    def start_video(self):
        s = self._video_settings()
        if not s['url']:
            messagebox.showinfo('No video URL', 'Paste the stream address (.m3u8) first. README.md shows how '
                                'to find it in the browser developer tools (F12 → Network → filter "m3u8").',
                                parent=self.root)
            return
        if self.tracker.v_f is not None:
            self.tracker.note_restart()
        self._store_ui_state()
        save_config(self.cfg)
        self.video.start(s)

    def restart_video(self):
        if not self.video.settings:
            return self.start_video()
        self.video.settings = self._video_settings()
        self.video.restart()

    def stop_video(self):
        self.video.stop()
        self.vstate = {}

    def on_video_event(self, ev):
        t = ev['type']
        if t == 'status':
            self.vstate = ev
            if ev.get('pos') is not None:
                stalled = bool(ev['buffering'] or ev['paused'])
                new, msg = self.tracker.update(ev['now'], float(ev['pos']), stalled, self.delay)
                if msg:
                    self.log(msg)
                if self.lock_var.get():
                    if new is not None:
                        self.set_delay(new, manual=False)
                else:
                    self.tracker.calibrate(self.delay, manual=False)
        elif t == 'started':
            self.vstate = {}
            self.log(f'Video player started ({ev["player"]}).')
            self.set_listen(self.listen, quiet=True)
        elif t == 'restarting':
            self.tracker.note_restart()
            if ev.get('why') == 'auto':
                self.log('Reconnecting video…')
        elif t == 'exited':
            self.vstate = {}
            if not ev.get('user_stop'):
                why = f' ({ev["reason"]})' if ev.get('reason') else ''
                self.log(f'Video player closed{why}, exit code {ev["code"]}.')
                if ev.get('log'):
                    self.log('Player said: ' + ev['log'].replace('\n', ' / ')[-400:])
        elif t == 'error':
            self.log('Video error: ' + ev['text'])
            messagebox.showerror('Video', ev['text'], parent=self.root)

    # ------------------------------------------------------------------ audio
    def _refresh_devices(self):
        try:
            from audio_delay import list_devices
        except Exception as e:
            self.log(f'Audio library missing ({e}). Run setup.ps1.')
            return
        devs = list_devices()
        api = self.cfg['audio']['host_api']
        ins = [label for _, label, k in devs if k == 'in']
        outs = [label for _, label, k in devs if k == 'out']
        # Show the preferred host API first, others after
        ins.sort(key=lambda s: f'[{api}]' not in s)
        outs.sort(key=lambda s: f'[{api}]' not in s)
        self.in_box['values'] = ins
        self.out_box['values'] = ['(system default output)'] + outs
        want_in = self.in_var.get() or self.cfg['audio']['input']
        pick = next((s for s in ins if s == want_in), None) or \
            next((s for s in ins if want_in and want_in.lower() in s.lower()), '')
        self.in_var.set(pick)
        want_out = self.out_var.get() or self.cfg['audio']['output']
        self.out_var.set(next((s for s in outs if s == want_out), '(system default output)'))
        if not pick:
            self.log('No "CABLE Output" device found. Install VB-CABLE (see README) and press Refresh.')

    def toggle_audio(self):
        if self.engine:
            self.engine.stop()
            self.engine = None
            self.audio_btn.configure(text='▶ Start audio')
            self.log('Audio stopped.')
            return
        try:
            from audio_delay import DelayEngine, find_device
            import sounddevice as sd
        except Exception as e:
            messagebox.showerror('Audio', f'Audio libraries missing: {e}\nRun setup.ps1.', parent=self.root)
            return
        a = self.cfg['audio']
        try:
            inp = find_device(self.in_var.get(), 'in', a['host_api'])
            if inp is None:
                raise LookupError('Choose the device TV3 plays into ("CABLE Output").')
            outspec = '' if self.out_var.get().startswith('(system') else self.out_var.get()
            out = find_device(outspec, 'out', a['host_api'])
            rates = [a['samplerate'], int(sd.query_devices(inp, 'input')['default_samplerate'])]
            last = None
            for sr in dict.fromkeys(rates):
                try:
                    eng = DelayEngine(inp, out, samplerate=sr, max_delay_s=a['max_delay_s'])
                    break
                except Exception as e:
                    last = e
            else:
                raise last
            eng.gain = self.vol_var.get()
            eng.set_delay(self.delay)
            eng.start()
        except Exception as e:
            messagebox.showerror('Audio', str(e), parent=self.root)
            return
        self.engine = eng
        self.set_listen(self.listen, quiet=True)
        self.audio_btn.configure(text='■ Stop audio')
        self.log(f'Audio running at {eng.sr} Hz, driver latency {eng.io_latency * 1000:.0f} ms (already '
                 f'included in the delay). Filling buffer for {self.delay:.1f} s…')

    def _apply_volume(self):
        if self.engine:
            self.engine.gain = self.vol_var.get()

    def set_listen(self, mode, quiet=False):
        self.listen = mode
        self.listen_var.set(mode)
        if self.engine:
            self.engine.muted = (mode == 'video')
        self.video.send('set_property', 'mute', mode == 'tv3')
        if not quiet:
            label = dict(LISTEN_MODES)[mode]
            self.log(f'Listening to: {label}')
            self.osd(f'Listening: {label}')

    def cycle_listen(self):
        keys = [k for k, _ in LISTEN_MODES]
        self.set_listen(keys[(keys.index(self.listen) + 1) % len(keys)])

    # ------------------------------------------------------------------ sync
    def set_delay(self, d, manual=True):
        lo = self.engine.min_delay() if self.engine else 0.0
        hi = float(self.cfg['audio']['max_delay_s'])
        d = max(lo, min(float(d), hi))
        self.delay = d
        if self.engine:
            self.engine.set_delay(d)
        if manual:
            self.tracker.calibrate(d)
            self.osd(f'TV3 audio delay {d:.2f} s')
        self._refresh_delay_label()

    def nudge(self, dd):
        self.set_delay(self.delay + dd)
        self.log(f'Audio {"later" if dd > 0 else "earlier"} by {abs(dd):g} s: delay {self.delay:.2f} s')

    def _set_from_entry(self):
        try:
            self.set_delay(float(self.set_entry.get().replace(',', '.')))
            self.log(f'Delay set to {self.delay:.2f} s')
        except ValueError:
            pass

    def mark(self, which):
        now = time.monotonic()
        other = 'video' if which == 'tv3' else 'tv3'
        if other in self.marks and now - self.marks[other] < 600:
            gap = (now - self.marks['tv3']) if which == 'video' else (self.marks['video'] - now)
            self.marks = {}
            if gap < 0:
                self.log(f'The video is AHEAD of TV3 by {-gap:.2f} s. Audio can only be delayed, so pause '
                         f'the video for {-gap:.0f} s (with "Follow video freezes" on), then mark again.')
                self.osd('Video is ahead of TV3: pause the video briefly')
                return
            self.set_delay(gap)
            self.log(f'Measured gap {gap:.2f} s: delay set. Fine-tune with the nudge keys.')
        else:
            self.marks = {which: now}
            names = {'tv3': ('TV3', 'F8'), 'video': ('video', 'F9')}
            self.log(f'Marked moment on {names[which][0]}: now press {names[other][1]} when the SAME moment '
                     f'(game clock, whistle, shot) appears on {names[other][0]}.')
            self.osd(f'Marked {names[which][0]}: waiting for {names[other][0]}')

    def _lock_changed(self):
        self.tracker.calibrate(self.delay, manual=False)
        self.log('Following video freezes: ' + ('ON' if self.lock_var.get() else 'OFF'))

    def _refresh_delay_label(self):
        self.delay_label.configure(text=f'{self.delay:7.2f} s')

    # ------------------------------------------------------------------ hotkeys + loop
    def _start_hotkeys(self):
        self.hotkeys = HotkeyListener(self.cfg['hotkeys'], lambda name: self.q.put(('hotkey', name)))
        self.hotkeys.start()
        self.hotkeys.ready.wait(2)
        for action, combo, why in self.hotkeys.failed:
            self.log(f'Hotkey {combo} for {action} not available: {why}. Change it in config.json.')

    def on_hotkey(self, name):
        s, b = self.cfg['nudge_small_s'], self.cfg['nudge_big_s']
        actions = {
            'mark_tv3': lambda: self.mark('tv3'),
            'mark_video': lambda: self.mark('video'),
            'audio_earlier_small': lambda: self.nudge(-s),
            'audio_later_small': lambda: self.nudge(s),
            'audio_earlier_big': lambda: self.nudge(-b),
            'audio_later_big': lambda: self.nudge(b),
            'cycle_listen': self.cycle_listen,
            'toggle_lock': lambda: (self.lock_var.set(not self.lock_var.get()), self._lock_changed()),
            'restart_video': self.restart_video,
        }
        if name in actions:
            actions[name]()

    def _tick(self):
        try:
            while True:
                kind, ev = self.q.get_nowait()
                if kind == 'hotkey':
                    self.on_hotkey(ev)
                else:
                    self.on_video_event(ev)
        except queue.Empty:
            pass
        self._update_status()
        self.root.after(80, self._tick)

    def _update_status(self):
        # audio
        if self.engine:
            pin, pout = self.engine.take_peaks()
            self.meter_in['value'] = min(100, pin * 100)
            self.meter_out['value'] = min(100, pout * 100)
            cur = self.engine.current_delay()
            if pin < 1e-4 and self.engine.w > self.engine.sr * 2:
                txt = 'No sound coming in: is TV3 playing into CABLE Input?'
            elif cur < self.delay - 0.2:
                txt = f'Filling buffer… {cur:.1f} / {self.delay:.1f} s'
            else:
                txt = f'Playing, {cur:.2f} s behind TV3'
            self.audio_status.configure(text=txt)
        else:
            self.meter_in['value'] = self.meter_out['value'] = 0
            self.audio_status.configure(text='Audio: stopped')
        # video
        if not self.video.running():
            self.video_status.configure(text='Video: stopped', foreground='')
        elif not self.vstate:
            self.video_status.configure(text='Video: connecting…', foreground='')
        else:
            cache = self.vstate.get('cache')
            cushion = f', {cache:.0f} s buffered' if isinstance(cache, (int, float)) else ''
            if self.vstate.get('buffering'):
                self.video_status.configure(text='Video: FROZEN (buffering), audio waits' + cushion,
                                            foreground='#c00')
            elif self.vstate.get('paused'):
                self.video_status.configure(text='Video: paused, audio waits' + cushion, foreground='#a60')
            else:
                self.video_status.configure(text='Video: playing' + cushion, foreground='#070')
        moved = self.tracker.moved_since_sync()
        info = []
        if abs(moved) >= 0.05:
            info.append(f'video fell behind {moved:+.2f} s since your last sync (delay follows it)')
        if self.marks:
            info.append('waiting for second mark…')
        self.sync_info.configure(text='  ·  '.join(info) or 'Higher number = TV3 audio plays later.')

    def on_close(self):
        try:
            self._store_ui_state()
            save_config(self.cfg)
        except Exception:
            pass
        if self.hotkeys:
            self.hotkeys.stop()
        self.video.stop()
        if self.engine:
            self.engine.stop()
        self.root.destroy()


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    try:
        App(root)
    except Exception:
        messagebox.showerror('StreamSync', traceback.format_exc())
        raise
    root.mainloop()


if __name__ == '__main__':
    main()
