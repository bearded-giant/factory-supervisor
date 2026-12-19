from rich.text import Text

P = {
    "base": "#1e1e2e",
    "mantle": "#181825",
    "crust": "#11111b",
    "s0": "#313244",
    "s1": "#45475a",
    "s2": "#585b70",
    "dim": "#6c7086",
    "sub": "#a6adc8",
    "text": "#cdd6f4",
    "blue": "#89b4fa",
    "green": "#a6e3a1",
    "yellow": "#f9e2af",
    "peach": "#fab387",
    "red": "#f38ba8",
    "mauve": "#cba6f7",
    "teal": "#94e2d5",
}

GLYPH = {
    "completed": ("✓", P["green"]),
    "claimed": ("●", P["yellow"]),
    "ready": ("○", P["blue"]),
    "waiting": ("·", P["dim"]),
    "blocked": ("!", P["red"]),
    "failed": ("✗", P["red"]),
    "canceled": ("✗", P["dim"]),
    "past": ("!", P["dim"]),
    "none": ("-", P["s2"]),
}

FLAG_COLOR = {"bad": P["red"], "warn": P["yellow"]}


def line(*cells) -> Text:
    t = Text()
    for s, w, style in cells:
        s = str(s)
        t.append(s.ljust(w) if w else s, style=style)
    return t


def head(*cells) -> Text:
    return line(*[(s, w, f"bold {P['sub']}") for s, w in cells])


def glyph(state: str, extra: str = "", w: int = 0) -> tuple:
    ch, color = GLYPH.get(state, GLYPH["none"])
    return (ch + extra, w, color)


def meter(pct: float, width: int = 40) -> Text:
    fill = max(0, min(width, round(width * pct / 100)))
    color = P["red"] if pct >= 80 else P["yellow"] if pct >= 60 else P["green"]
    return Text.assemble(("█" * fill, color), ("░" * (width - fill), P["s1"]))


CSS = f"""
Screen {{ background: {P['base']}; color: {P['text']}; }}
#tabs {{ height: 3; padding: 1 0; margin-bottom: 1; background: {P['crust']}; }}
#status {{ height: 3; padding: 1 0; margin-bottom: 1; background: {P['mantle']}; }}
#keys {{ height: 1; background: {P['crust']}; color: {P['sub']}; }}
#stage {{ height: 1fr; }}
.pane {{ border: round {P['s1']}; border-title-color: {P['sub']}; border-subtitle-color: {P['dim']};
        scrollbar-size: 1 1; scrollbar-background: {P['base']}; scrollbar-color: {P['s1']}; padding: 0 1; }}
.pane.-active {{ border: round {P['blue']}; border-title-color: {P['blue']}; border-subtitle-color: {P['sub']}; }}
.body {{ width: auto; min-width: 100%; height: auto; text-wrap: nowrap; text-overflow: clip; }}
.pane.-wrap .body {{ width: 1fr; text-wrap: wrap; }}
.findbar {{ dock: bottom; height: 1; background: {P['s0']}; }}
Input.findbar {{ border: none; height: 1; padding: 0 1; background: {P['s0']}; color: {P['yellow']}; }}
ModalScreen {{ align: center middle; background: {P['crust']} 55%; }}
.overlay {{ height: auto; max-height: 90%; border: round {P['mauve']}; border-title-color: {P['mauve']}; background: {P['mantle']}; padding: 1 2; }}
.overlay.-danger {{ border: round {P['red']}; border-title-color: {P['red']}; }}
Toast {{ background: {P['s0']}; color: {P['text']}; }}
"""
