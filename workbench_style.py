import base64
import ctypes
import math
import struct
import sys
import warnings
import zlib
from ctypes import wintypes
from dataclasses import dataclass
from tkinter import PhotoImage, font, ttk


@dataclass(frozen=True, slots=True)
class Palette:
    canvas: str
    panel: str
    border: str
    ink: str
    muted: str
    field: str
    soft: str
    hover: str
    selection: str
    stripe: str
    scroll: str
    accent: str
    accent_active: str
    console: str
    console_ink: str
    console_muted: str
    rx: str
    tx: str
    failure: str
    warning: str
    success: str
    info: str


LIGHT = Palette(
    canvas="#eaf0f8", panel="#ffffff", border="#cedaeb", ink="#162b42", muted="#4c6480",
    field="#f7faff", soft="#eef4fc", hover="#dfeafb", selection="#d3e6fd", stripe="#f3f7fc",
    scroll="#b1c6df", accent="#1759ad", accent_active="#0f4b96",
    console="#f6f9fe", console_ink="#152d48", console_muted="#516982",
    rx="#075b96", tx="#166557", failure="#a6233c", warning="#805100", success="#136642",
    info="#1b5aa1",
)
DARK = Palette(
    canvas="#0e1726", panel="#172337", border="#32465f", ink="#e8effa", muted="#afc0d7",
    field="#101b2c", soft="#202f47", hover="#2b405e", selection="#294b73", stripe="#1b2a40",
    scroll="#4a6383", accent="#2062b9", accent_active="#1b5299",
    console="#0d1828", console_ink="#e1ebf8", console_muted="#a5bad3",
    rx="#89d6ff", tx="#8ce9bf", failure="#ff9aa9", warning="#f8ce78", success="#8ce9bf",
    info="#9bc9ff",
)


# Clam draws a two-pixel frame/field border even when borderwidth is 1.
_CLAM_BORDER = 2
_CLAM_TROUGH_BORDER = 1


def _quadrants(radius, pixel):
    offsets = [radius - index - 0.5 for index in range(radius)]
    offsets[-1] = 0  # Join the straight stroke exactly at the tangent.
    left = tuple(tuple(pixel(radius + 0.5 - math.hypot(x, y)) for x in offsets) for y in offsets)
    right = tuple(row[::-1] for row in left)
    return left, right, left[::-1], right[::-1]


def _solid_quadrants(radius, stroke, face, outline, surrounding):
    channels = tuple(zip(*(bytes.fromhex(color[1:]) for color in (face, outline, surrounding))))

    def pixel(edge):
        outer = min(1, max(0, edge))
        inner = min(1, max(0, edge - stroke))
        return "#{:02x}{:02x}{:02x}".format(*(
            round(fill * inner + line * (outer - inner) + outside * (1 - outer))
            for fill, line, outside in channels
        ))

    return _quadrants(radius, pixel)


def _rgba_image(width, height, rows):
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    header = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
    data = b"".join(b"\0" + b"".join(row) for row in rows)
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + header + chunk(b"IDAT", zlib.compress(data)) + chunk(b"IEND", b""))


class CornerImages:
    def __init__(self, root, name, radius, *, focus=False):
        self.radius = radius
        self.corners = tuple(
            PhotoImage(master=root, width=radius, height=radius) for _ in range(4)
        )
        self.focus_corners = tuple(
            PhotoImage(master=root, width=radius, height=radius) for _ in range(4)
        ) if focus else ()
        self.empty = PhotoImage(master=root, width=1, height=1)
        style = ttk.Style(root)
        self.row = f"{name}.corner_row"
        style.element_create(self.row, "image", self.empty, width=0, height=0, sticky="")
        names = [f"{name}.{part}" for part in ("top_left", "top_right", "bottom_left", "bottom_right")]
        for index, (name, image) in enumerate(zip(names, self.corners)):
            states = [("focus", self.focus_corners[index])] if focus else []
            style.element_create(name, "image", image, *states, sticky="")
        self.rows = [
            (self.row, {"side": "top", "sticky": "ew", "children": [
                (names[0], {"side": "left", "sticky": "w"}), (names[1], {"side": "right", "sticky": "e"}),
            ]}),
            (self.row, {"side": "bottom", "sticky": "ew", "children": [
                (names[2], {"side": "left", "sticky": "w"}), (names[3], {"side": "right", "sticky": "e"}),
            ]}),
        ]

class RoundedSurface(CornerImages):
    def __init__(self, root, style_name, radius):
        scale = root.winfo_fpixels("1i") / 96
        super().__init__(root, style_name, max(2, round(radius * scale)))
        self.stroke = _CLAM_BORDER
        style = ttk.Style(root)
        style.configure(style_name, borderwidth=self.stroke, relief="solid")
        # Paint the background natively and blit only the corners, not the whole panel.
        style.layout(style_name, [("Frame.border", {"sticky": "nswe"}), *self.rows])

    def paint(self, face, outline, surrounding):
        for image, pixels in zip(self.corners, _solid_quadrants(self.radius, self.stroke, face, outline, surrounding)):
            image.put(pixels)


class ControlCorners(CornerImages):
    def __init__(self, root, name, radius, stroke, *, focus=False):
        super().__init__(root, name, radius, focus=focus)
        self.stroke = stroke

    def _paint(self, images, surrounding, stroke_color):
        matte = bytes.fromhex(surrounding[1:])
        stroke = bytes.fromhex(stroke_color[1:])

        def pixel(edge):
            outer = min(1, max(0, edge))
            inner = min(1, max(0, edge - self.stroke))
            alpha = 1 - inner
            if not alpha:
                return b"\0\0\0\0"
            # Cover the square corner, paint its stroke, and leave the native fill visible.
            rgb = bytes(round((outside * (1 - outer) + line * (outer - inner)) / alpha)
                        for outside, line in zip(matte, stroke))
            return rgb + bytes([round(255 * alpha)])

        rows = _quadrants(self.radius, pixel)

        for image, quadrant in zip(images, rows):
            image.configure(data=_rgba_image(self.radius, self.radius, quadrant), format="png")

    def paint(self, surrounding, border, focus=None):
        self._paint(self.corners, surrounding, border)
        if focus is not None:
            self._paint(self.focus_corners, surrounding, focus)


class RoundedControls:
    def __init__(self, root):
        scale = root.winfo_fpixels("1i") / 96
        radius = max(2, round(6 * scale))
        self.neutral = ControlCorners(root, "Control", radius, _CLAM_BORDER, focus=True)
        self.primary = ControlCorners(root, "PrimaryControl", radius, _CLAM_BORDER, focus=True)
        self.workspace = ControlCorners(root, "WorkspaceControl", radius, _CLAM_BORDER, focus=True)
        self.progress = ControlCorners(root, "ProgressControl", radius, _CLAM_TROUGH_BORDER)
        style = ttk.Style(root)
        # Child themes inherit clam's elements, but not its TButton relief setting.
        style.configure("TButton", relief="solid", borderwidth=_CLAM_BORDER)
        for name, corners in (
            ("Primary.TButton", self.primary),
            ("Workspace.Settings.TButton", self.workspace),
            ("Workspace.Theme.TButton", self.workspace),
            ("TButton", self.neutral),
            ("TEntry", self.neutral), ("TCombobox", self.neutral), ("Treeview", self.neutral),
            ("Horizontal.TProgressbar", self.progress),
        ):
            layout = style.layout(name)
            if name == "TCombobox":
                # The arrow reserves space inside the field layout, not in the corner overlay.
                layout = [(corners.row, {"sticky": "nswe", "children": layout})]
            style.layout(name, [*layout, *corners.rows])

    def paint(self, palette):
        self.neutral.paint(palette.panel, palette.border, palette.accent)
        self.primary.paint(palette.panel, palette.accent, palette.rx)
        self.workspace.paint(palette.canvas, palette.border, palette.accent)
        self.progress.paint(palette.panel, palette.border)


class ModeButtons:
    def __init__(self, root):
        scale = root.winfo_fpixels("1i") / 96
        self.radius = max(3, round(9 * scale))
        self.stroke = max(1, round(scale))
        side = 2 * self.radius + 1
        self.images = tuple(PhotoImage(master=root, width=side + 48, height=side + 20) for _ in range(5))
        normal, selected_focus, selected, focused, active = self.images
        style = ttk.Style(root)
        style.element_create("Mode.surface", "image", normal, ("selected", "focus", selected_focus),
                             ("selected", selected), ("focus", focused), ("active", active),
                             border=self.radius, padding=self.stroke, width=side, height=side, sticky="nswe")
        # A single surface supplies both fill and border; no native square frame underneath.
        style.layout("Mode.TRadiobutton", [("Mode.surface", {"sticky": "nswe", "children": [
            ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]}),
        ]})])

    def paint(self, p):
        colors = ((p.soft, p.border), (p.accent, p.rx), (p.accent, p.accent),
                  (p.soft, p.accent), (p.hover, p.border))
        for image, (face, outline) in zip(self.images, colors):
            width, height = image.width(), image.height()
            stroke = self.stroke
            image.put(outline, to=(0, 0, width, height))
            image.put(face, to=(stroke, stroke, width - stroke, height - stroke))
            positions = ((0, 0), (width - self.radius, 0),
                         (0, height - self.radius), (width - self.radius, height - self.radius))
            for pixels, position in zip(_solid_quadrants(self.radius, stroke, face, outline, p.panel), positions):
                image.put(pixels, to=position)


def _focus_border(color):
    return {option: [("focus", color)] for option in ("bordercolor", "lightcolor", "darkcolor")}


def _style_listboxes(root, palette):
    options = {
        "background": palette.panel, "foreground": palette.ink,
        "selectBackground": palette.selection, "selectForeground": palette.ink,
    }
    for key, value in options.items():
        root.option_add(f"*TCombobox*Listbox.{key}", value)

    # Tk keeps an already-used drop-down alive, so update it as well as future ones.
    pending = list(root.tk.splitlist(root.tk.call("winfo", "children", str(root))))
    while pending:
        widget = pending.pop()
        if root.tk.call("winfo", "class", widget) == "Listbox":
            args = [item for key, value in options.items() for item in (f"-{key.lower()}", value)]
            root.tk.call(widget, "configure", *args)
        else:
            pending.extend(root.tk.splitlist(root.tk.call("winfo", "children", widget)))


def style_workbench(root, palette, *, theme="clam"):
    p = palette
    root.configure(background=p.canvas)
    style = ttk.Style(root)
    if style.theme_use() != theme:
        style.theme_use(theme)
    family = "Microsoft YaHei UI" if "Microsoft YaHei UI" in font.families(root) else "Segoe UI"
    body = (family, 10)
    row_height = font.Font(root=root, font=body).metrics("linespace") + 8
    style.configure(".", font=body, background=p.panel, foreground=p.ink)
    style.configure("TFrame", background=p.panel)
    style.configure("TLabel", background=p.panel, foreground=p.ink)
    style.configure("Workspace.TFrame", background=p.canvas)
    style.configure("Workspace.TPanedwindow", background=p.canvas, sashthickness=10)
    style.configure("Card.TFrame", background=p.panel, bordercolor=p.border,
                    lightcolor=p.border, darkcolor=p.border)
    style.configure("Console.TFrame", background=p.console, bordercolor=p.border,
                    lightcolor=p.border, darkcolor=p.border)
    style.configure("Section.TLabel", font=(family, 12, "bold"), foreground=p.ink)
    style.configure("Caption.TLabel", foreground=p.muted)
    style.configure("Footer.TLabel", background=p.canvas, foreground=p.muted)
    style.configure("Brand.TLabel", foreground=p.ink, font=(family, 18, "bold"))
    style.configure("Badge.TLabel", background=p.selection, foreground=p.ink, padding=(8, 3))
    style.configure("Bridge.TLabel", background=p.soft, foreground=p.muted, padding=(10, 4))

    style.configure("TButton", background=p.soft, foreground=p.ink, bordercolor=p.border,
                    lightcolor=p.border, darkcolor=p.border, focusthickness=0, padding=(10, 5))
    style.map("TButton", background=[("pressed", p.selection), ("active", p.hover)],
              **_focus_border(p.accent))
    style.configure("Primary.TButton", background=p.accent, foreground="#ffffff", bordercolor=p.accent,
                    lightcolor=p.accent, darkcolor=p.accent)
    style.map("Primary.TButton", background=[("pressed", p.accent_active), ("active", p.accent_active)],
              **_focus_border(p.rx))
    style.configure("Settings.TButton", anchor="center")
    style.configure("Theme.TButton", anchor="center", padding=(7, 5))
    style.configure("Mode.TRadiobutton", foreground=p.ink, padding=(11, 6))
    style.map("Mode.TRadiobutton", foreground=[("selected", "#ffffff")])

    for control in ("TCombobox", "TEntry"):
        style.configure(control, fieldbackground=p.field, background=p.soft, foreground=p.ink,
                        bordercolor=p.border, lightcolor=p.border, darkcolor=p.border, padding=(5, 4),
                        arrowcolor=p.ink, insertcolor=p.ink, selectbackground=p.selection,
                        selectforeground=p.ink)
        style.map(control, fieldbackground=[("readonly", p.field)], selectbackground=[("!focus", p.field)],
                  selectforeground=[("!focus", p.ink)], **_focus_border(p.accent))
    _style_listboxes(root, p)

    style.configure("Treeview", fieldbackground=p.panel, background=p.panel, foreground=p.ink,
                    bordercolor=p.border, lightcolor=p.border, darkcolor=p.border, rowheight=row_height)
    style.configure("Treeview.Heading", background=p.soft, foreground=p.muted,
                    font=(family, 9, "bold"), padding=(6, 4), relief="flat")
    style.map("Treeview.Heading", background=[("active", p.hover)])
    style.map("Treeview", background=[("selected", p.selection)], foreground=[("selected", p.ink)],
              **_focus_border(p.accent))
    style.configure("Horizontal.TProgressbar", troughcolor=p.field, background=p.accent,
                    bordercolor=p.border, lightcolor=p.accent, darkcolor=p.accent)
    for name, trough in (("Vertical.TScrollbar", p.field), ("Console.Vertical.TScrollbar", p.console)):
        style.configure(name, background=p.scroll, troughcolor=trough, bordercolor=trough,
                        arrowcolor=p.ink, lightcolor=p.scroll, darkcolor=p.scroll)
        style.map(name, background=[("active", p.muted)])
    return body


class WorkbenchThemes:
    def __init__(self, root):
        self.root = root
        self.style = ttk.Style(root)
        self.names = {LIGHT: "agent-light", DARK: "agent-dark"}
        self.skins = {}
        self.applied = None
        # Build both palettes before the window is mapped; clicks only switch prepared resources.
        for palette, name in self.names.items():
            self.style.theme_create(name, parent="clam")
            self.body_font = style_workbench(root, palette, theme=name)
            card = RoundedSurface(root, "Card.TFrame", radius=16)
            console = RoundedSurface(root, "Console.TFrame", radius=12)
            controls = RoundedControls(root)
            modes = ModeButtons(root)
            card.paint(palette.panel, palette.border, palette.canvas)
            console.paint(palette.console, palette.border, palette.panel)
            controls.paint(palette)
            modes.paint(palette)
            self.skins[palette] = (card, console, controls, modes)
        self.console_inset = self.skins[LIGHT][1].radius // 2
        self.use(LIGHT)

    def use(self, palette):
        if self.applied is palette:
            return
        self.style.theme_use(self.names[palette])
        self.root.configure(background=palette.canvas)
        _style_listboxes(self.root, palette)
        self.applied = palette


def theme_icons(root):
    size = max(16, round(18 * root.winfo_fpixels("1i") / 96))
    rays = tuple((math.cos(a * math.pi / 4), math.sin(a * math.pi / 4)) for a in range(8))

    def moon(x, y):
        return math.hypot(x + 0.6, y - 0.3) <= 7.8 and math.hypot(x - 3.8, y + 3.3) >= 7.1

    def sun(x, y):
        length = math.hypot(x, y)
        return 3.0 <= length <= 4.3 or any(
            5.7 <= x * ux + y * uy <= 8.5 and abs(x * uy - y * ux) <= 0.65 for ux, uy in rays
        )

    def icon(color, shape):
        rgb = bytes.fromhex(color[1:])
        samples = (0.125, 0.375, 0.625, 0.875)
        rows = []
        for y in range(size):
            row = []
            for x in range(size):
                coverage = sum(shape((x + dx) * 20 / size - 10, (y + dy) * 20 / size - 10)
                               for dx in samples for dy in samples)
                row.append(rgb + bytes([round(coverage * 255 / 16)]))
            rows.append(row)
        return PhotoImage(master=root, data=_rgba_image(size, size, rows), format="png")

    return {LIGHT: icon(LIGHT.accent, moon), DARK: icon(DARK.warning, sun)}


class _WindowPlacement(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT), ("flags", wintypes.UINT), ("show", wintypes.UINT),
        ("minimum", wintypes.POINT), ("maximum", wintypes.POINT), ("normal", wintypes.RECT),
    ]


def _frame_handle(root, user32):
    get_ancestor = user32.GetAncestor
    get_ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
    get_ancestor.restype = wintypes.HWND
    # Tk's widget handle is inside the native window frame.
    return get_ancestor(root.winfo_id(), 2)  # GA_ROOT


def capture_window_placement(root):
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    get_placement = user32.GetWindowPlacement
    get_placement.argtypes = [wintypes.HWND, ctypes.POINTER(_WindowPlacement)]
    get_placement.restype = wintypes.BOOL
    placement = _WindowPlacement(length=ctypes.sizeof(_WindowPlacement))
    if not get_placement(_frame_handle(root, user32), ctypes.byref(placement)):
        raise ctypes.WinError(ctypes.get_last_error())
    return placement


def restore_window_placement(root, placement):
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    set_placement = user32.SetWindowPlacement
    set_placement.argtypes = [wintypes.HWND, ctypes.POINTER(_WindowPlacement)]
    set_placement.restype = wintypes.BOOL
    if not set_placement(_frame_handle(root, user32), ctypes.byref(placement)):
        raise ctypes.WinError(ctypes.get_last_error())


def style_native_frame(root, palette, *, dark):
    if sys.getwindowsversion().build < 22000:
        return
    hwnd = _frame_handle(root, ctypes.WinDLL("user32"))
    if not hwnd:
        warnings.warn("无法定位 Windows 原生窗口框架。", RuntimeWarning)
        return
    set_attribute = ctypes.WinDLL("dwmapi").DwmSetWindowAttribute
    set_attribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    set_attribute.restype = wintypes.LONG
    for attribute, raw_value in (
        (33, 2),  # DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND
        (20, int(dark)),  # DWMWA_USE_IMMERSIVE_DARK_MODE
        (35, int.from_bytes(bytes.fromhex(palette.panel[1:]), "little")),  # DWMWA_CAPTION_COLOR
        (36, int.from_bytes(bytes.fromhex(palette.ink[1:]), "little")),  # DWMWA_TEXT_COLOR
    ):
        value = wintypes.DWORD(raw_value)
        result = set_attribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))
        if result != 0:
            warnings.warn(f"设置 Windows 窗口样式 {attribute} 失败：0x{result & 0xFFFFFFFF:08X}", RuntimeWarning)
