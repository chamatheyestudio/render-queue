"""
Blender look for Render Queue: colours from Blender's default dark theme, the Inter font Blender uses,
rounded widgets drawn as images (Tk has no rounded corners of its own), and Properties style panels.
"""
import glob
import os
import sys
import tkinter as tk
from tkinter import font as tkfont, ttk

import engine as E

# Blender's default dark theme, with a purple highlight in place of Blender's blue
GAP = "#161616"        # lines between areas
TOP = "#232323"        # top bar, status bar, popups
BG = "#303030"         # area background
PANEL = "#3a3a3a"      # panels inside the side area
LIST = "#282828"       # list background
ALT = "#2c2c2c"        # every other list row
FIELD = "#1d1d1d"      # text fields
NUM = "#545454"        # number fields and buttons
NUM_HOVER = "#656565"
LINE = "#4a4a4a"
FG = "#e6e6e6"
LABEL = "#bdbdbd"
MUTED = "#8f8f8f"
ACCENT = "#7b5fc9"
ACCENT_HOVER = "#8a70d4"
ACCENT_DIM = "#4d3d80"
ACCENT_TEXT = "#b7a3f0"
OK = "#6cc06c"
BAD = "#e05555"
BAD_HOVER = "#ea6b6b"
WARN = "#e0b040"
SEL = ACCENT_DIM


def prepare_process():
    """Call before the window opens: sharp text on high DPI Windows screens, and load Blender's font."""
    if E.IS_WIN:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    folder = os.path.join(E.resource_dir(), "fonts")
    files = sorted(glob.glob(os.path.join(folder, "*.otf")))
    if not files:
        return
    try:
        if E.IS_WIN:
            import ctypes
            for f in files:
                ctypes.windll.gdi32.AddFontResourceExW(f, 0x10, 0)  # private to this app
        elif E.IS_MAC:
            import ctypes
            import ctypes.util
            cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
            ct = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreText"))
            cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
            cf.CFURLCreateFromFileSystemRepresentation.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long,
                                                                   ctypes.c_bool]
            ct.CTFontManagerRegisterFontsForURL.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            for f in files:
                b = f.encode("utf-8")
                url = cf.CFURLCreateFromFileSystemRepresentation(None, b, len(b), False)
                ct.CTFontManagerRegisterFontsForURL(url, 1, None)
        else:
            dest = os.path.expanduser("~/.local/share/fonts")
            if not glob.glob(os.path.join(dest, "Inter-*.otf")):
                os.makedirs(dest, exist_ok=True)
                import shutil
                for f in files:
                    shutil.copy(f, dest)
    except Exception:
        pass


def _hex(c):
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


def _mix(a, b, t):
    """t = how much of colour a."""
    ra, ga, ba = _hex(a)
    rb, gb, bb = _hex(b)
    return "#%02x%02x%02x" % (round(ra * t + rb * (1 - t)), round(ga * t + gb * (1 - t)), round(ba * t + bb * (1 - t)))


class Painter:
    def __init__(self, root, scale):
        self.root = root
        self.s = scale
        self.keep = []

    def px(self, v):
        return max(1, int(round(v * self.s)))

    def box(self, fill, w, h, r, edge=None, under=None, check=False, pad_right=0):
        """A rounded box with soft edges. Corners outside the shape are transparent."""
        w, h, r, pad_right = self.px(w), self.px(h), self.px(r), self.px(pad_right) if pad_right else 0
        img = tk.PhotoImage(master=self.root, width=w + pad_right, height=h)
        rows, clear = [], []
        under = under or fill
        sw = 1.7 * self.s
        pts = [(0.27 * w, 0.52 * h), (0.43 * w, 0.68 * h), (0.74 * w, 0.32 * h)]
        for y in range(h):
            row = []
            for x in range(w + pad_right):
                if x >= w:
                    row.append(under)
                    clear.append((x, y))
                    continue
                px, py = x + 0.5, y + 0.5
                qx = abs(px - w / 2.0) - (w / 2.0 - r)
                qy = abs(py - h / 2.0) - (h / 2.0 - r)
                d = (max(qx, 0) ** 2 + max(qy, 0) ** 2) ** 0.5 + min(max(qx, qy), 0) - r
                a = min(1.0, max(0.0, 0.5 - d))
                col = fill
                if edge:
                    col = _mix(fill, edge, min(1.0, max(0.0, 0.5 - (d + self.s))))
                if check:
                    dist = min(self._seg(px, py, pts[0], pts[1]), self._seg(px, py, pts[1], pts[2]))
                    ca = min(1.0, max(0.0, sw / 2 - dist + 0.5))
                    col = _mix("#ffffff", col, ca)
                if a < 0.35:
                    clear.append((x, y))
                    row.append(under)
                else:
                    row.append(_mix(col, under, a))
            rows.append("{" + " ".join(row) + "}")
        img.put(" ".join(rows))
        for x, y in clear:
            img.tk.call(img, "transparency", "set", x, y, True)
        self.keep.append(img)
        return img

    def chevron(self, color, size=12):
        """A small down arrow on a transparent background, like Blender's dropdown arrow."""
        n = self.px(size)
        img = tk.PhotoImage(master=self.root, width=n, height=n)
        pts = [(0.25 * n, 0.38 * n), (0.5 * n, 0.63 * n), (0.75 * n, 0.38 * n)]
        sw = 1.4 * self.s
        for y in range(n):
            for x in range(n):
                px, py = x + 0.5, y + 0.5
                d = min(self._seg(px, py, pts[0], pts[1]), self._seg(px, py, pts[1], pts[2]))
                a = min(1.0, max(0.0, sw / 2 - d + 0.5))
                if a > 0.3:
                    img.put(_mix(color, "#282828", a), (x, y))
                else:
                    img.tk.call(img, "transparency", "set", x, y, True)
        self.keep.append(img)
        return img

    @staticmethod
    def _seg(px, py, a, b):
        ax, ay = a
        bx, by = b
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / float(dx * dx + dy * dy)))
        cx, cy = ax + t * dx, ay + t * dy
        return ((px - cx) ** 2 + (py - cy) ** 2) ** 0.5


def apply_style(app):
    root = app.root
    try:
        scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
    except Exception:
        scale = 1.0
    families = set(tkfont.families(root))
    fam = "Inter" if "Inter" in families else ("Segoe UI" if E.IS_WIN else ("Helvetica Neue" if E.IS_MAC else "DejaVu Sans"))
    size = 9 if not E.IS_MAC else 12
    base = tkfont.nametofont("TkDefaultFont")
    base.configure(family=fam, size=size)
    for name in ("TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont", "TkTooltipFont"):
        try:
            tkfont.nametofont(name).configure(family=fam, size=size)
        except tk.TclError:
            pass
    semibold = "Inter SemiBold" if "Inter SemiBold" in families else fam
    app.f_bold = tkfont.Font(root, family=semibold, size=size, weight="normal" if semibold != fam else "bold")
    app.f_title = tkfont.Font(root, family=semibold, size=size + 2, weight="normal" if semibold != fam else "bold")
    app.f_small = tkfont.Font(root, family=fam, size=max(7, size - 1))
    app.f_mono = tkfont.Font(root, family="Consolas" if E.IS_WIN else ("Menlo" if E.IS_MAC else "DejaVu Sans Mono"),
                             size=max(7, size - 1))
    app.f_arrow = tkfont.Font(root, family=fam, size=max(6, size - 2))

    p = Painter(root, scale)
    app.painter = p
    s = ttk.Style(root)
    s.theme_use("clam")
    s.configure(".", background=BG, foreground=FG, fieldbackground=FIELD, bordercolor=BG, lightcolor=BG,
                darkcolor=BG, troughcolor=BG, focuscolor=ACCENT, insertcolor=FG, selectbackground=ACCENT_DIM,
                selectforeground=FG, font=base)

    # Buttons: rounded, flat, Blender grey; the highlight colour when pressed
    def button_element(name, fill, hover, press, disabled):
        s.element_create(name, "image", p.box(fill, 16, 16, 4),
                         ("disabled", p.box(disabled, 16, 16, 4)),
                         ("pressed", p.box(press, 16, 16, 4)),
                         ("active", p.box(hover, 16, 16, 4)),
                         border=p.px(5), sticky="nsew")
    button_element("Grey.button", NUM, NUM_HOVER, ACCENT, "#3d3d3d")
    button_element("Accent.button", ACCENT, ACCENT_HOVER, ACCENT_DIM, ACCENT_DIM)
    button_element("Stop.button", BAD, BAD_HOVER, "#a03c3c", "#a03c3c")
    for kind, elem, fg in (("", "Grey.button", FG), ("Accent.", "Accent.button", "#ffffff"),
                           ("Stop.", "Stop.button", "#ffffff"), ("Small.", "Grey.button", FG)):
        for ctx, bg in (("", TOP), ("Area.", BG), ("Panel.", PANEL)):
            name = ctx + kind + "TButton"
            s.layout(name, [(elem, {"sticky": "nsew", "children": [
                ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})]})])
            pad = (p.px(9), p.px(1)) if kind == "Small." else (p.px(12), p.px(2))
            s.configure(name, background=bg, foreground=fg, padding=pad, anchor="center",
                        font=app.f_small if kind == "Small." else base)
            s.map(name, foreground=[("disabled", MUTED)], background=[("active", bg), ("pressed", bg)])

    # Text fields (dark) and number fields (grey), with a highlight edge when typing
    s.element_create("Text.field", "image", p.box(FIELD, 14, 14, 4),
                     ("focus", p.box(FIELD, 14, 14, 4, edge=ACCENT)),
                     ("disabled", p.box("#2a2a2a", 14, 14, 4)), border=p.px(5), sticky="nsew")
    s.element_create("Num.field", "image", p.box(NUM, 14, 14, 4),
                     ("focus", p.box("#2a2a2a", 14, 14, 4, edge=ACCENT)),
                     ("disabled", p.box("#424242", 14, 14, 4)), border=p.px(5), sticky="nsew")
    s.element_create("Menu.field", "image", p.box(LIST, 14, 14, 4),
                     ("disabled", p.box("#2e2e2e", 14, 14, 4)),
                     ("active", p.box("#323232", 14, 14, 4)), border=p.px(5), sticky="nsew")
    for name, elem in (("TEntry", "Text.field"), ("Num.TEntry", "Num.field")):
        s.layout(name, [(elem, {"sticky": "nsew", "children": [
            ("Entry.padding", {"sticky": "nsew", "children": [("Entry.textarea", {"sticky": "nsew"})]})]})])
        s.configure(name, background=PANEL, foreground=FG, padding=(p.px(8), p.px(2)), insertcolor=FG)
        s.map(name, foreground=[("disabled", MUTED)])
    s.element_create("Chevron.arrow", "image", p.chevron(LABEL), ("disabled", p.chevron(MUTED)),
                     sticky="", padding=(0, 0, p.px(6), 0))
    for name, bg in (("TCombobox", PANEL), ("Dlg.TCombobox", TOP)):
        s.layout(name, [("Menu.field", {"sticky": "nsew", "children": [
            ("Chevron.arrow", {"side": "right", "sticky": ""}),
            ("Combobox.padding", {"expand": "1", "sticky": "nsew", "children": [
                ("Combobox.textarea", {"sticky": "nsew"})]})]})])
        s.configure(name, background=LIST, foreground=FG, arrowcolor=LABEL, bordercolor=LIST, lightcolor=LIST,
                    darkcolor=LIST, padding=(p.px(8), p.px(2)), arrowsize=p.px(11), fieldbackground=LIST)
        s.map(name, foreground=[("disabled", MUTED), ("readonly", FG)], fieldbackground=[("readonly", LIST)],
              selectbackground=[("readonly", LIST)], selectforeground=[("readonly", FG)],
              background=[("disabled", "#2e2e2e"), ("active", "#323232")],
              arrowcolor=[("disabled", MUTED)])
    s.configure("TSpinbox", fieldbackground=FIELD, foreground=FG, arrowcolor=LABEL, background=TOP,
                bordercolor=FIELD, lightcolor=FIELD, darkcolor=FIELD, padding=(p.px(6), p.px(2)))

    # Checkboxes like Blender's: grey box, highlight colour with a white tick when on
    for name, bg in (("TCheckbutton", PANEL), ("Bar.TCheckbutton", TOP)):
        el = name.replace(".", "_") + ".indicator"
        s.element_create(el, "image", p.box(NUM, 14, 14, 3, pad_right=7),
                         ("selected", "disabled", p.box(ACCENT_DIM, 14, 14, 3, check=True, pad_right=7)),
                         ("selected", p.box(ACCENT, 14, 14, 3, check=True, pad_right=7)),
                         ("disabled", p.box("#424242", 14, 14, 3, pad_right=7)),
                         ("active", p.box(NUM_HOVER, 14, 14, 3, pad_right=7)), sticky="w")
        s.layout(name, [("Checkbutton.padding", {"sticky": "nsew", "children": [
            (el, {"side": "left", "sticky": ""}),
            ("Checkbutton.label", {"side": "left", "sticky": "nsew"})]})])
        s.configure(name, background=bg, foreground=FG if bg == PANEL else LABEL, padding=(0, p.px(2)))
        s.map(name, background=[("active", bg)], foreground=[("disabled", MUTED)])

    # Labels and frames used by popups (popups use the dark top bar colour, like Blender's menus)
    s.configure("TFrame", background=BG)
    s.configure("Panel.TFrame", background=TOP)
    s.configure("TLabel", background=BG, foreground=FG)
    s.configure("Panel.TLabel", background=TOP, foreground=FG)
    s.configure("Muted.TLabel", background=TOP, foreground=MUTED, font=app.f_small)
    s.configure("Head.TLabel", background=TOP, foreground=FG, font=app.f_bold)
    s.configure("Title.TLabel", background=TOP, foreground=FG, font=app.f_title)

    # Queue list, like Blender's Outliner
    s.configure("Treeview", background=LIST, fieldbackground=LIST, foreground=FG, rowheight=p.px(25),
                borderwidth=0, relief="flat")
    s.map("Treeview", background=[("selected", ACCENT_DIM)], foreground=[("selected", "#ffffff")])
    s.layout("Treeview", [("Treeview.treearea", {"sticky": "nsew"})])
    s.configure("Treeview.Heading", background=BG, foreground=MUTED, relief="flat", font=app.f_small,
                padding=(p.px(6), p.px(5)), borderwidth=0, bordercolor=BG, lightcolor=BG, darkcolor=BG)
    s.map("Treeview.Heading", background=[("active", BG)], foreground=[("active", FG)])

    # Thin pill scrollbars without arrows
    s.element_create("Pill.thumb", "image", p.box("#555555", 8, 18, 4),
                     ("active", p.box("#6a6a6a", 8, 18, 4)), border=p.px(4), sticky="nsew")
    s.layout("Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
        ("Pill.thumb", {"expand": "1", "sticky": "nsew"})]})])
    s.configure("Vertical.TScrollbar", troughcolor=BG, background=BG, bordercolor=BG, lightcolor=BG,
                darkcolor=BG, gripcount=0, arrowsize=p.px(8))

    s.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=FIELD, bordercolor=TOP,
                lightcolor=ACCENT, darkcolor=ACCENT, thickness=p.px(6))
    root.option_add("*TCombobox*Listbox.background", TOP)
    root.option_add("*TCombobox*Listbox.foreground", FG)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
    root.option_add("*TCombobox*Listbox.font", base)
    root.option_add("*TCombobox*Listbox.borderWidth", 0)
    root.option_add("*Menu.background", TOP)
    root.option_add("*Menu.foreground", FG)
    root.option_add("*Menu.activeBackground", ACCENT)
    root.option_add("*Menu.activeForeground", "#ffffff")
    root.option_add("*Menu.relief", "flat")
    root.option_add("*Menu.borderWidth", 0)


class Panel:
    """A collapsible panel like the ones in Blender's Properties editor."""

    def __init__(self, app, parent, title, open_=True):
        self.app = app
        self.outer = tk.Frame(parent, bg=PANEL)
        self.head = tk.Frame(self.outer, bg=PANEL, cursor="hand2")
        self.head.pack(fill="x")
        self.arrow = tk.Label(self.head, text="", bg=PANEL, fg=LABEL, font=app.f_arrow, width=2)
        self.arrow.pack(side="left", padx=(app.painter.px(4), 0), pady=app.painter.px(5))
        self.title = tk.Label(self.head, text=title, bg=PANEL, fg=FG, font=app.f_bold, anchor="w")
        self.title.pack(side="left", fill="x", expand=True)
        self.body = tk.Frame(self.outer, bg=PANEL)
        self.body.columnconfigure(1, weight=1)
        self.body.columnconfigure(0, minsize=app.painter.px(92))
        for w in (self.head, self.arrow, self.title):
            w.bind("<Button-1>", lambda e: self.toggle())
        self.is_open = not open_
        self.toggle()

    def toggle(self):
        self.is_open = not self.is_open
        self.arrow.configure(text="▼" if self.is_open else "▶")
        if self.is_open:
            self.body.pack(fill="x", padx=(self.app.painter.px(8), self.app.painter.px(10)),
                           pady=(0, self.app.painter.px(9)))
        else:
            self.body.pack_forget()

    def row(self, label, widget_or_none=None, pady=2):
        r = self.body.grid_size()[1]
        if label is not None:
            tk.Label(self.body, text=label, bg=PANEL, fg=LABEL, anchor="e").grid(
                row=r, column=0, sticky="e", padx=(0, self.app.painter.px(8)), pady=pady)
        if widget_or_none is not None:
            widget_or_none.grid(row=r, column=1, sticky="ew", pady=pady)
        return r

    def hint(self, wrap=300):
        lab = Hint(self.body, text="", bg=PANEL, fg=MUTED, font=self.app.f_small, anchor="w",
                   justify="left", wraplength=self.app.painter.px(wrap))
        lab.grid(row=self.body.grid_size()[1], column=1, sticky="w", pady=(self.app.painter.px(3), 0))
        lab.grid_remove()
        return lab


class Hint(tk.Label):
    """Grey help text under a field. Takes no space while it has nothing to say."""

    def configure(self, cnf=None, **kw):
        out = tk.Label.configure(self, cnf, **kw)
        if "text" in kw:
            if kw["text"]:
                self.grid()
            else:
                self.grid_remove()
        return out
    config = configure


class Placeholder:
    """Shows the file's value in grey inside an empty number field, the way Blender shows values."""

    def __init__(self, entry, var, bg=NUM):
        self.entry, self.var = entry, var
        self.text = ""
        self.label = tk.Label(entry, text="", bg=bg, fg="#a8a8a8", cursor="xterm")
        self.label.bind("<Button-1>", lambda e: entry.focus_set())
        entry.bind("<FocusIn>", lambda e: self.update(), add="+")
        entry.bind("<FocusOut>", lambda e: self.update(), add="+")
        var.trace_add("write", lambda *_a: self.update())

    def set(self, text):
        self.text = "" if text is None else str(text)
        self.update()

    def set_bg(self, bg):
        self.label.configure(bg=bg)

    def update(self):
        show = self.text and not self.var.get() and self.entry.focus_get() is not self.entry
        if show:
            self.label.configure(text=self.text)
            self.label.place(relx=0.5, rely=0.5, anchor="center")
        else:
            self.label.place_forget()
