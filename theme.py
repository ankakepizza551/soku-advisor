"""画面の色・フォント・ttk のスタイル。どのウィンドウもこれを使う。"""

import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

BG          = "#0c0e14"
SURFACE     = "#151922"
SURFACE_ALT = "#1c2230"
BORDER      = "#2d3548"
ACCENT      = "#7eb6ff"
ACCENT_DIM  = "#4a7eb8"
TEXT        = "#eef2f8"
TEXT_DIM    = "#93a0b8"
TEXT_MUTED  = "#667085"
INPUT_BG    = "#0f131c"
P1_COLOR    = "#6eb5ff"
P2_COLOR    = "#ff8a8a"
GREEN       = "#5ecf8f"
RED         = "#ff7070"
ORANGE      = "#f0b45a"

_FONT_FAMILY: str | None = None


def _pick_font_family(root: tk.Tk) -> str:
    global _FONT_FAMILY
    if _FONT_FAMILY:
        return _FONT_FAMILY
    families = set(tkfont.families(root))
    for name in ("Yu Gothic UI", "Meiryo UI", "Segoe UI Variable Text", "Segoe UI", "MS UI Gothic"):
        if name in families:
            _FONT_FAMILY = name
            return name
    _FONT_FAMILY = "TkDefaultFont"
    return _FONT_FAMILY


def _init_fonts(root: tk.Tk) -> None:
    family = _pick_font_family(root)
    root._ui_fonts = {
        "title":    tkfont.Font(root=root, family=family, size=20, weight="bold"),
        "subtitle": tkfont.Font(root=root, family=family, size=10),
        "section":  tkfont.Font(root=root, family=family, size=12, weight="bold"),
        "body":     tkfont.Font(root=root, family=family, size=11),
        "small":    tkfont.Font(root=root, family=family, size=10),
        "caption":  tkfont.Font(root=root, family=family, size=9),
        "mono":     tkfont.Font(root=root, family=family, size=10),
        "status":   tkfont.Font(root=root, family=family, size=11, weight="bold"),
        "btn":      tkfont.Font(root=root, family=family, size=11, weight="bold"),
    }


def _font(widget: tk.Misc, key: str) -> tkfont.Font:
    return widget._root()._ui_fonts[key]


def listbox_style(widget: tk.Misc) -> dict:
    """tk.Listbox は ttk のスタイルが効かないので、同じ見た目になる指定を渡す"""
    return dict(
        bg=INPUT_BG, fg=TEXT, selectbackground=ACCENT_DIM, selectforeground=TEXT,
        relief="flat", bd=0, highlightthickness=1, highlightbackground=BORDER,
        highlightcolor=BORDER, font=_font(widget, "small"),
    )


def _configure_style(root: tk.Tk) -> None:
    _init_fonts(root)
    style = ttk.Style(root)
    style.theme_use("clam")

    style.configure(".", background=SURFACE, foreground=TEXT, font=_font(root, "body"))
    style.configure("App.TFrame", background=BG)
    style.configure("Card.TFrame", background=SURFACE)
    style.configure("CardInner.TFrame", background=SURFACE)
    style.configure("Header.TFrame", background=BG)
    style.configure("StatusBar.TFrame", background=SURFACE_ALT)

    style.configure("Title.TLabel", background=BG, foreground=TEXT, font=_font(root, "title"))
    style.configure("Subtitle.TLabel", background=BG, foreground=TEXT_DIM, font=_font(root, "subtitle"))
    style.configure("Section.TLabel", background=SURFACE, foreground=ACCENT, font=_font(root, "section"))
    style.configure("Body.TLabel", background=SURFACE, foreground=TEXT, font=_font(root, "body"))
    style.configure("Dim.TLabel", background=SURFACE, foreground=TEXT_DIM, font=_font(root, "small"))
    style.configure("Caption.TLabel", background=SURFACE, foreground=TEXT_MUTED, font=_font(root, "caption"))
    style.configure("Rec.TLabel", background=SURFACE, foreground=TEXT_DIM, font=_font(root, "body"))
    style.configure("RecActive.TLabel", background=SURFACE, foreground=RED, font=_font(root, "status"))
    style.configure("Field.TLabel", background=SURFACE, foreground=TEXT_DIM,
                    font=_font(root, "small"), width=10, anchor="w")

    style.configure("TButton", background=SURFACE_ALT, foreground=TEXT,
                    bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                    relief="flat", padding=(18, 10), font=_font(root, "body"))
    style.map("TButton",
              background=[("active", BORDER), ("pressed", ACCENT_DIM)],
              foreground=[("pressed", TEXT)])

    style.configure("Accent.TButton", background=ACCENT, foreground=BG,
                    font=_font(root, "btn"), padding=(20, 11))
    style.map("Accent.TButton",
              background=[("active", "#9ccaff"), ("disabled", BORDER)],
              foreground=[("disabled", TEXT_MUTED)])

    style.configure("Danger.TButton", background=RED, foreground=BG,
                    font=_font(root, "btn"), padding=(20, 11))
    style.map("Danger.TButton",
              background=[("active", "#ff9999"), ("disabled", BORDER)])

    style.configure("Ghost.TButton", background=SURFACE, foreground=TEXT_DIM,
                    padding=(10, 6), font=_font(root, "small"))
    style.map("Ghost.TButton", background=[("active", SURFACE_ALT)])

    style.configure("Tab.TButton", background=BG, foreground=TEXT_DIM,
                    bordercolor=BORDER, lightcolor=BG, darkcolor=BG,
                    padding=(6, 9), font=_font(root, "body"))
    style.map("Tab.TButton", background=[("active", SURFACE_ALT)])
    style.configure("TabOn.TButton", background=SURFACE_ALT, foreground=ACCENT,
                    bordercolor=ACCENT_DIM, lightcolor=SURFACE_ALT, darkcolor=SURFACE_ALT,
                    padding=(6, 9), font=_font(root, "btn"))
    style.map("TabOn.TButton", background=[("active", SURFACE_ALT)])

    style.configure("Browse.TButton", background=SURFACE_ALT, foreground=ACCENT,
                    bordercolor=ACCENT_DIM, lightcolor=ACCENT_DIM, darkcolor=ACCENT_DIM,
                    padding=(16, 8), font=_font(root, "small"), width=9)
    style.map("Browse.TButton",
              background=[("active", "#263248"), ("pressed", ACCENT_DIM)],
              foreground=[("active", "#9ccaff"), ("pressed", BG)])

    style.configure("Secondary.TButton", background=SURFACE_ALT, foreground=TEXT,
                    bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                    padding=(14, 8), font=_font(root, "body"))
    style.map("Secondary.TButton", background=[("active", BORDER)])

    style.configure("TEntry", fieldbackground=INPUT_BG, foreground=TEXT,
                    insertcolor=ACCENT, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, padding=(8, 6),
                    font=_font(root, "body"))
    style.configure("TCombobox", fieldbackground=INPUT_BG, foreground=TEXT,
                    background=INPUT_BG, arrowsize=16, padding=(8, 6),
                    font=_font(root, "body"))
    style.map("TCombobox",
              fieldbackground=[("readonly", INPUT_BG)],
              foreground=[("readonly", TEXT)])

    style.configure("TRadiobutton", background=SURFACE, foreground=TEXT,
                    font=_font(root, "body"), padding=(0, 6))
    style.configure("TCheckbutton", background=SURFACE, foreground=TEXT_DIM,
                    font=_font(root, "small"), padding=(0, 6))

    style.configure("TProgressbar", troughcolor=INPUT_BG, background=ACCENT,
                    bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER, thickness=6)
    style.configure("TSeparator", background=BORDER)

    for name, color in (("Ok", GREEN), ("Warn", ORANGE), ("Err", RED), ("Idle", TEXT_DIM)):
        style.configure(f"Status{name}.TLabel", background=SURFACE_ALT,
                        foreground=color, font=_font(root, "status"))

    style.configure("AdminOk.TLabel", background=SURFACE, foreground=GREEN, font=_font(root, "caption"))
