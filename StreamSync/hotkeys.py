"""System-wide hotkeys on Windows (work while the video or browser is focused).

Key strings look like "F8", "Ctrl+Alt+Left", "Ctrl+Shift+K", "Alt+NumAdd".
"""
import ctypes
import ctypes.wintypes as wt
import threading

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MODS = {'alt': 0x1, 'ctrl': 0x2, 'control': 0x2, 'shift': 0x4, 'win': 0x8}
MOD_NOREPEAT = 0x4000
VK = {'left': 0x25, 'up': 0x26, 'right': 0x27, 'down': 0x28, 'space': 0x20, 'enter': 0x0D,
      'pageup': 0x21, 'pagedown': 0x22, 'home': 0x24, 'end': 0x23, 'insert': 0x2D, 'delete': 0x2E,
      'pause': 0x13, 'numadd': 0x6B, 'numsub': 0x6D, 'nummul': 0x6A, 'numdiv': 0x6F,
      'comma': 0xBC, 'period': 0xBE, 'minus': 0xBD, 'plus': 0xBB}
VK.update({f'f{i}': 0x6F + i for i in range(1, 25)})
VK.update({f'num{i}': 0x60 + i for i in range(10)})


def parse(combo):
    mods, vk = 0, None
    for part in combo.replace(' ', '').split('+'):
        p = part.lower()
        if p in MODS:
            mods |= MODS[p]
        elif p in VK:
            vk = VK[p]
        elif len(p) == 1 and p.isalnum():
            vk = ord(p.upper())
        else:
            raise ValueError(f'Unknown key "{part}" in "{combo}"')
    if vk is None:
        raise ValueError(f'No key in "{combo}"')
    return mods | MOD_NOREPEAT, vk


class HotkeyListener(threading.Thread):
    """bindings: {action_name: "Ctrl+Alt+Left"}; callback(action_name) runs on this thread."""

    def __init__(self, bindings, callback):
        super().__init__(daemon=True)
        self.bindings = bindings
        self.callback = callback
        self.failed = []          # [(action, combo, reason)]
        self.ready = threading.Event()
        self.tid = None

    def run(self):
        self.tid = kernel32.GetCurrentThreadId()
        ids = {}
        for n, (action, combo) in enumerate(self.bindings.items(), start=1):
            if not combo:
                continue
            try:
                mods, vk = parse(combo)
            except ValueError as e:
                self.failed.append((action, combo, str(e)))
                continue
            if user32.RegisterHotKey(None, n, mods, vk):
                ids[n] = action
            else:
                self.failed.append((action, combo, 'already used by another program'))
        self.ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in ids:
                try:
                    self.callback(ids[msg.wParam])
                except Exception:
                    pass
        for n in ids:
            user32.UnregisterHotKey(None, n)

    def stop(self):
        if self.tid:
            user32.PostThreadMessageW(self.tid, WM_QUIT, 0, 0)
