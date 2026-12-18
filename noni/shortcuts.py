"""Keyboard shortcuts: the actions, how a key press is named, and the user's key map."""
import sys

# Keyboard shortcuts: (action, label, default keys). A key is a Tk keysym, optionally with
# "Control-", "Alt-" or "Shift-" in front ("space", "0", "KP_0", "Control-s").
SHORTCUTS = [
    ("play", "Play / stop", ["space"]),
    ("record", "Record", ["r", "KP_Multiply"]),
    ("rtz", "Return to zero", ["0", "KP_0"]),
    ("rew", "Rewind", ["Left"]),
    ("ff", "Fast forward", ["Right"]),
    ("loop", "Loop A–B on / off", ["l"]),
    ("punch", "Auto punch A–B on / off", ["p"]),
    ("metro", "Click on / off", ["c"]),
    ("tap", "Tap tempo", ["t"]),
    ("set_a", "Set locator A", []),
    ("set_b", "Set locator B", []),
    ("goto_a", "Go to A", []),
    ("goto_b", "Go to B", []),
    ("eco", "ECO on / off", []),
    ("mono", "MONO on / off", []),
    ("tape_bypass", "Tape character bypass on / off", []),
    ("undo", "Undo last take", []),
    ("new", "New session", ["Control-n"]),
    ("open", "Open session", ["Control-o"]),
    ("save", "Save session", ["Control-s"]),
    ("export", "Export mixdown", ["Control-e"]),
]
KEY_NAMES = {"space": "Space", "Left": "←", "Right": "→", "Up": "↑", "Down": "↓", "Return": "Enter",
             "KP_Enter": "Num Enter", "KP_Multiply": "Num *", "KP_Add": "Num +", "KP_Subtract": "Num −",
             "KP_Divide": "Num /", "KP_Decimal": "Num .", "Prior": "Page Up", "Next": "Page Down",
             "BackSpace": "Backspace", "Escape": "Esc"}
# Windows reports numpad keys with the keysym of the character ("0", "asterisk"…): they are
# told apart by their virtual-key code
WIN_NUMPAD = {**{96 + i: f"KP_{i}" for i in range(10)}, 106: "KP_Multiply", 107: "KP_Add",
              109: "KP_Subtract", 110: "KP_Decimal", 111: "KP_Divide"}
KP_ALIASES = {"KP_Insert": "KP_0", "KP_End": "KP_1", "KP_Down": "KP_2", "KP_Next": "KP_3", "KP_Left": "KP_4",
              "KP_Begin": "KP_5", "KP_Right": "KP_6", "KP_Home": "KP_7", "KP_Up": "KP_8", "KP_Prior": "KP_9",
              "KP_Delete": "KP_Decimal"}  # numpad keys with Num Lock off (other systems)
MODIFIER_KEYS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock", "Num_Lock",
                 "Win_L", "Win_R", "Meta_L", "Meta_R", "App", "ISO_Level3_Shift"}


def key_label(k):
    parts = k.split("-")
    mods, sym = parts[:-1], parts[-1]
    if sym.startswith("KP_") and sym[3:].isdigit():
        name = "Num " + sym[3:]
    else:
        name = KEY_NAMES.get(sym, sym.upper() if len(sym) == 1 else sym)
    return "+".join([{"Control": "Ctrl"}.get(m, m) for m in mods] + [name])


def key_from_event(ev):
    """The shortcut string for a key press (None for a modifier key alone)."""
    sym = ev.keysym
    if sym in MODIFIER_KEYS or not sym:
        return None
    if sys.platform == "win32" and ev.keycode in WIN_NUMPAD:
        sym = WIN_NUMPAD[ev.keycode]
    sym = KP_ALIASES.get(sym, sym)
    alt = 0x20000 if sys.platform == "win32" else 0x8
    mods = [m for m, bit in (("Control", 0x4), ("Alt", alt), ("Shift", 0x1)) if ev.state & bit]
    if len(sym) == 1 and sym.isalpha():
        sym = sym.lower()
    return "-".join(mods + [sym])


class Keymap:
    """{action: [keys]}: the defaults with the user's own choices on top. No Tk here, so the
    rules (one action per key, at most two keys per action) can be tested on their own."""
    MAX_KEYS = 2
    LABELS = {a: lab for a, lab, _d in SHORTCUTS}

    def __init__(self, saved=None):
        self.reset()
        mine = set()
        for a, keys in (saved or {}).items():
            if a in self.keys and isinstance(keys, list):
                self.keys[a] = [k for k in keys if isinstance(k, str)][:self.MAX_KEYS]
                mine.add(a)
        # the user's choices win: a default key they gave to another action (say, one added
        # in a later version) is taken off the action that has it by default
        taken = {k for a in mine for k in self.keys[a]}
        for a, keys in self.keys.items():
            if a not in mine:
                self.keys[a] = [k for k in keys if k not in taken]
        self._index()

    def reset(self):
        self.keys = {a: list(keys) for a, _l, keys in SHORTCUTS}
        self._index()

    def _index(self):
        self._by_key = {k: a for a, keys in self.keys.items() for k in keys}

    def get(self, action):
        return self.keys.get(action, [])

    def hint(self, action):
        """The first key of an action, as shown in the menus ('' if it has none)."""
        keys = self.get(action)
        return key_label(keys[0]) if keys else ""

    def action_for(self, key):
        """(action, key matched) for a key press, or (None, key). A key with Shift that has no
        shortcut of its own falls back to the plain key (R with Caps Lock or Shift is still R)."""
        action = self._by_key.get(key)
        if action is None and key.startswith("Shift-"):
            key = key[len("Shift-"):]
            action = self._by_key.get(key)
        return action, key

    def assign(self, action, col, key):
        """Puts key in column col of action. Returns the action it was taken from, if any."""
        taken = None
        for other, ks in self.keys.items():
            if key in ks and other != action:
                ks.remove(key)
                taken = other
        keys = list(self.keys.get(action, []))
        if col < len(keys):
            keys[col] = key  # replaces the key in that column
        else:
            keys.append(key)
        self.keys[action] = list(dict.fromkeys(keys))[:self.MAX_KEYS]
        self._index()
        return taken

    def clear(self, action, col):
        """Removes the key in column col. True if there was one."""
        keys = self.keys.get(action, [])
        if col >= len(keys):
            return False
        keys.pop(col)
        self._index()
        return True

    def to_config(self):
        return {a: list(k) for a, k in self.keys.items()}
