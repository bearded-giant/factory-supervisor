ACTIONS = {
    "window_1": ("1", "Windows", "go to window 1 (window_2 to window_10 follow)"),
    "window_prev": ("[", "Windows", "previous window"),
    "window_next": ("]", "Windows", "next window"),
    "window_new": ("c", "Windows", "new window"),
    "window_rename": (",", "Windows", "rename window"),
    "window_close": ("&", "Windows", "close window"),
    "pane_next": ("tab", "Panes", "next pane"),
    "pane_prev": ("shift+tab", "Panes", "previous pane"),
    "pane_left": ("H", "Panes", "pane to the left"),
    "pane_down": ("J", "Panes", "pane below"),
    "pane_up": ("K", "Panes", "pane above"),
    "pane_right": ("L", "Panes", "pane to the right"),
    "pane_zoom": ("z", "Panes", "zoom pane to the whole window, and back"),
    "pane_split_right": ("|", "Panes", "split: new pane to the right"),
    "pane_split_down": ("-", "Panes", "split: new pane below"),
    "pane_close": ("x", "Panes", "close pane"),
    "pane_source": ("s", "Panes", "change what the pane shows"),
    "pane_grow": (">", "Panes", "grow pane"),
    "pane_shrink": ("<", "Panes", "shrink pane"),
    "layout_save": ("ctrl+s", "Panes", "save windows to windows.toml"),
    "cursor_down": ("j down", "Move", "row down"),
    "cursor_up": ("k up", "Move", "row up"),
    "cursor_left": ("h left", "Move", "cell to the left, where a row holds several"),
    "cursor_right": ("l right", "Move", "cell to the right, where a row holds several"),
    "top": ("g", "Move", "first row"),
    "bottom": ("G", "Move", "last row"),
    "page_down": ("ctrl+d pagedown", "Move", "half page down"),
    "page_up": ("ctrl+u pageup", "Move", "half page up"),
    "select": ("enter", "Move", "make the row the selection every pane follows"),
    "pick_piece": ("p", "Move", "pick a piece by name"),
    "clear": ("escape", "Move", "clear find, then text selection, then zoom"),
    "find": ("/ ctrl+f", "Find", "find in pane"),
    "find_next": ("n", "Find", "next match"),
    "find_prev": ("N", "Find", "previous match"),
    "filter": ("f", "Find", "show matching rows only"),
    "copy": ("y ctrl+c", "Copy", "copy mouse selection, else the row"),
    "copy_pane": ("Y", "Copy", "copy everything in the pane"),
    "copy_command": ("C", "Copy", "copy the row's command, else the pane's"),
    "copy_id": ("i", "Copy", "copy the row's id: task, piece, run or pull"),
    "raw": ("v", "Copy", "show the row's raw JSON"),
    "open": ("o", "Copy", "open the row in the browser"),
    "refresh": ("r", "Data", "refresh pane"),
    "refresh_all": ("R", "Data", "refresh every pane"),
    "pause": ("space", "Data", "hold pane still, and resume"),
    "follow": ("F", "Data", "follow the newest line, and stop"),
    "wrap": ("w", "Data", "wrap long lines, and stop"),
    "switch_toggle": ("t", "Act", "turn the switch under the cursor on or off"),
    "factory_pause": ("P", "Act", "pause or resume the whole factory"),
    "task_unblock": ("u", "Act", "unblock the cursor's task, with a reply"),
    "task_reopen": ("U", "Act", "reopen the cursor's failed task, with a reply"),
    "task_reply": ("a", "Act", "reply on the cursor's task, no state change"),
    "task_cancel": ("X", "Act", "cancel the cursor's task, with a reason"),
    "hard_stop": ("ctrl+x", "Act", "stop every live run and turn the factory off"),
    "help": ("?", "App", "this key list"),
    "palette": (":", "App", "run any action by name"),
    "reload": ("ctrl+r", "App", "reload config"),
    "quit": ("q", "App", "quit"),
}


def default_keys() -> dict:
    keys = {action: spec[0].split() for action, spec in ACTIONS.items()}
    for n in range(2, 11):
        keys[f"window_{n}"] = [str(n % 10)]
    return keys


def resolve_keys(overrides: dict) -> dict:
    keys = default_keys()
    for action, value in overrides.items():
        if action not in keys:
            raise ValueError(f"[keys] names an action that does not exist: {action}")
        if not isinstance(value, (str, list)) or not all(isinstance(k, str) for k in ([value] if isinstance(value, str) else value)):
            raise ValueError(f"[keys] {action} must be a key name or a list of key names")
        keys[action] = [k for k in ([value] if isinstance(value, str) else value) if k]
    owner = {}
    for action, bound in keys.items():
        for key in bound:
            if key in owner:
                raise ValueError(f"key {key!r} is bound to both {owner[key]} and {action}")
            owner[key] = action
    return keys


def key_map(keys: dict) -> dict:
    return {key: action for action, bound in keys.items() for key in bound}
