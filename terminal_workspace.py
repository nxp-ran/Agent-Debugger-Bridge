import tkinter as tk
from collections import deque
from time import monotonic
from tkinter import font, ttk

from serial_hub import APP_NAME
from terminal_output import SYNTAX, DisplayLine, LogDisplay, TerminalOutput, ansi_color
from ui_locale import UiLocale
from workbench_style import DARK, style_native_frame


LOG_BATCH = 512
DRAW_BATCH = 64
SCROLLBACK_LINES = 1500
MOVE_SETTLE_SECONDS = 0.10
_SYNTAX_LIGHT = {
    "string": "#20644d", "comment": "#51677b", "address": "#6e409c", "timestamp": "#516782",
    "literal": "#8f3767", "keyword": "#7244a3", "field": "#19568d", "number": "#855215",
}
_SYNTAX_DARK = {
    "string": "#9cd6a4", "comment": "#9aafc4", "address": "#d2adff", "timestamp": "#a7bfd9",
    "literal": "#f0a8d1", "keyword": "#c9abff", "field": "#9dcaff", "number": "#edc690",
}


def _port_order(port):
    return len(port), port


class WindowMotion:
    def __init__(self, window):
        self.window = window
        self.geometry = None
        self.quiet_at = 0.0
        self.binding = window.bind("<Configure>", self._configured, add="+")

    def _configured(self, event):
        if event.widget is self.window:
            geometry = (event.x, event.y, event.width, event.height)
            if self.geometry is not None and self.geometry != geometry:
                self.quiet_at = monotonic() + MOVE_SETTLE_SECONDS
            self.geometry = geometry

    @property
    def active(self):
        return monotonic() < self.quiet_at

    def close(self):
        self.window.unbind("<Configure>", self.binding)


class SplitWindow(tk.PanedWindow):
    def __init__(self, parent, **options):
        super().__init__(parent, opaqueresize=False, **options)
        self._drag: tuple[int, int, int, bool] | None = None
        self.quiet_at = 0.0
        self.guide = tk.Canvas(self, highlightthickness=0, borderwidth=0, takefocus=0)
        self._marker = self.guide.create_rectangle(0, 0, 0, 0, width=0)
        self.bind("<ButtonPress-1>", self._press, add="+")
        self.bind("<B1-Motion>", self._preview, add="+")
        self.bind("<ButtonRelease-1>", self._released, add="+")
        self.bind("<Unmap>", self._clear_drag, add="+")

    def _press(self, event):
        identified = self.identify(event.x, event.y)
        if not identified:
            return
        index = int(identified[0])
        x, y = self.sash_coord(index)
        horizontal = str(self.cget("orient")) == "horizontal"
        self._drag = (index, x - event.x, y - event.y, horizontal)
        # Keep the guide in a fixed strip instead of moving Tk's proxy over child windows.
        self.guide.configure(background=self.cget("background"))
        self.guide.itemconfigure(self._marker, fill=self.cget("proxybackground"))
        if horizontal:
            self.guide.place(x=0, y=0, width=0, relwidth=1, height=4, relheight=0)
        else:
            self.guide.place(x=0, y=0, width=4, relwidth=0, height=0, relheight=1)
        tk.Misc.tkraise(self.guide)
        return self._preview(event)

    def _preview(self, event):
        if self._drag is None:
            return
        _, dx, dy, horizontal = self._drag
        if horizontal:
            position = max(0, min(self.winfo_width() - 1, event.x + dx))
            self.guide.coords(self._marker, position - 3, 0, position + 4, 4)
        else:
            position = max(0, min(self.winfo_height() - 1, event.y + dy))
            self.guide.coords(self._marker, 0, position - 3, 4, position + 4)
        return "break"

    def _released(self, event):
        if self._drag is None:
            return
        index, dx, dy, horizontal = self._drag
        self._clear_drag()
        if index < len(self.panes()) - 1 and horizontal == (str(self.cget("orient")) == "horizontal"):
            self.sash_place(index, event.x + dx, event.y + dy)
        return "break"

    def _clear_drag(self, _event=None):
        if self._drag is not None:
            self._drag = None
            self.guide.place_forget()
            self.quiet_at = monotonic() + MOVE_SETTLE_SECONDS

    @property
    def adjusting(self):
        return self._drag is not None or monotonic() < self.quiet_at


class DockableFrame(tk.Frame, tk.Wm):
    pass


class TerminalPane(DockableFrame):
    def __init__(self, split, port, workspace):
        super().__init__(split, borderwidth=0, highlightthickness=0)
        self.port = port
        self.workspace = workspace
        self.palette = workspace.palette
        self.floor = self.cursor = workspace.floor
        self.output = TerminalOutput(workspace.hex_display)
        self.unpainted: deque[DisplayLine | str] = deque(maxlen=SCROLLBACK_LINES)
        self.needs_paint = False
        self.motion = None
        self.ansi_tags: dict[tuple[str, int], str] = {}
        self.title_text = tk.StringVar(master=self)
        self.close_action = None

        header = ttk.Frame(self)
        header.pack(fill="x", pady=(1, 3))
        menu_button = ttk.Button(header, text="\u22ef", width=2)
        menu_button.configure(command=lambda: workspace.show_menu(
            menu_button.winfo_rootx(), menu_button.winfo_rooty() + menu_button.winfo_height(), port,
        ))
        menu_button.pack(side="right")
        title = ttk.Label(header, textvariable=self.title_text, style="Caption.TLabel")
        title.pack(side="left", fill="x", expand=True)
        if port is not None:
            title.bind("<Button-1>", lambda _event: workspace.select_target(port))

        log_frame = ttk.Frame(self, style="Console.TFrame", padding=workspace.inset)
        log_frame.pack(fill="both", expand=True)
        self.log = tk.Text(log_frame, wrap="char", height=5, width=22, state="disabled", undo=False,
                           font=workspace.log_font, borderwidth=0, highlightthickness=0,
                           padx=7, pady=6, spacing3=2)
        self.utf16_columns = self.log.tk.call("string", "length", "\U0001f600") == 2
        self.log.mark_set("pending", "1.0")
        self.log.mark_gravity("pending", "left")
        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", style="Console.Vertical.TScrollbar",
                                  command=self.log.yview)
        self.log.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        self.log.tag_configure("bold", font=workspace.bold_font)
        self.hint = tk.Label(log_frame, textvariable=workspace.locale.label("暂无串口数据"), font=workspace.body_font)
        for widget in (self, header, title, self.log, self.hint):
            widget.bind("<Button-3>", self._context_menu)
        self.apply_theme(workspace.palette)
        self.set_display(workspace.log_display)
        self.update_title()
        self._show_hint()

    def _context_menu(self, event):
        self.workspace.show_menu(event.x_root, event.y_root, self.port)
        return "break"

    def update_title(self):
        label = self.workspace.label(self.port)
        self.title_text.set(label)
        if self.port in self.workspace.floating:
            self.title(f"{label} - {APP_NAME}")

    def apply_theme(self, p):
        self.palette = p
        self.configure(background=p.panel)
        self.log.configure(background=p.console, foreground=p.console_ink,
                           selectbackground=p.selection, selectforeground=p.ink)
        self.hint.configure(background=p.console, foreground=p.console_muted)
        for kind, color in {"time": p.console_muted, "rx": p.rx, "tx": p.tx, "error": p.failure}.items():
            self.log.tag_configure(kind, foreground=color)
        self.apply_highlighting()
        for (option, color), tag in self.ansi_tags.items():
            self.log.tag_configure(tag, **{option: ansi_color(color, dark=p is DARK)})

    def apply_highlighting(self):
        p = self.palette
        colors = _SYNTAX_DARK if p is DARK else _SYNTAX_LIGHT
        for tag, color in {**colors, "failure": p.failure, "warning": p.warning,
                           "success": p.success, "info": p.info}.items():
            self.log.tag_configure(tag, foreground=color if self.workspace.highlighting else "")

    def _show_hint(self):
        self.hint.place(in_=self.log, relx=0.5, rely=0.5, anchor="center")

    def set_display(self, display):
        # Recoloring an elide tag also invalidates Tk's line metrics for the scrollback.
        self.log.tag_configure("timestamp_visibility", elide=not display.timestamps)
        self.log.tag_configure("prefix", elide=not display.prefixes)
        self.log.tag_configure("connection_notice", elide="" if display.timestamps or display.prefixes else True)

    def displayed_text(self):
        return self.log.tk.call(str(self.log), "get", "-displaychars", "1.0", "end-1c")

    def reset(self):
        self.floor = max(self.floor, self.workspace.floor)
        self.cursor = self.floor
        self.output = TerminalOutput(self.workspace.hex_display)
        self._empty_log()

    def clear_display(self, floor, *, reset=False):
        self.floor = self.cursor = floor
        if reset:
            self.output = TerminalOutput(self.workspace.hex_display)
        else:
            self.output.clear_pending()
        self._empty_log()

    def _empty_log(self):
        self.unpainted.clear()
        self.needs_paint = False
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.mark_set("pending", "1.0")
        self.log.configure(state="disabled")
        self._show_hint()

    def poll(self, *, paint=True):
        page = self.workspace.journal.read(after=self.cursor, port=self.port, limit=LOG_BATCH)
        self.cursor = page["cursor"]
        if page["dropped"]:
            self.unpainted.extend(self.output.discard_gap())
            self.unpainted.append(self.workspace.locale(
                "[历史截断] 全部串口合计 {count} 条事件已超出缓存。\n", count=page["dropped"],
            ))
        for event in page["events"]:
            self.unpainted.extend(self.output.feed(event))
        more_events = len(page["events"]) == LOG_BATCH
        self.needs_paint |= bool(page["events"] or page["dropped"])
        if not paint or not self.needs_paint:
            return more_events

        self.hint.place_forget()
        follow = self.log.yview()[1] >= 0.99
        self.log.configure(state="normal")
        self.log.delete("pending", "end-1c")
        count = min(DRAW_BATCH, len(self.unpainted))
        self._insert_rows(self.unpainted.popleft() for _ in range(count))
        lines = int(self.log.index("end-1c").split(".")[0])
        if lines > SCROLLBACK_LINES + 1:
            self.log.delete("1.0", f"{lines - SCROLLBACK_LINES}.0")
        # The unfinished lines can be updated without disturbing completed scrollback.
        self.log.mark_set("pending", "end-1c")
        self.needs_paint = bool(self.unpainted)
        if not self.needs_paint:
            self._insert_rows(self.output.pending())
        self.log.tag_raise("sel")
        self.log.configure(state="disabled")
        if follow:
            self.log.see("end")
        return more_events or self.needs_paint

    def _insert_rows(self, rows):
        line, column = map(int, self.log.index("end-1c").split("."))
        parts = []
        ranges: dict[str, list[str]] = {}
        # Insert the batch once, then apply contiguous highlight ranges together.
        for row in rows:
            for text, tags in self._line_parts(row):
                parts.append(text)
                if text.endswith("\n"):
                    next_line, next_column = line + 1, 0
                else:
                    length = len(text)
                    if self.utf16_columns and not text.isascii():
                        length = len(text.encode("utf-16-le")) // 2
                    next_line, next_column = line, column + length
                if tags:
                    start, end = f"{line}.{column}", f"{next_line}.{next_column}"
                    for tag in tags:
                        bounds = ranges.setdefault(tag, [])
                        if bounds and bounds[-1] == start:
                            bounds[-1] = end
                        else:
                            bounds.extend((start, end))
                line, column = next_line, next_column
        if parts:
            self.log.insert("end", "".join(parts), ())
            for tag, bounds in ranges.items():
                self.log.tag_add(tag, *bounds)

    def _line_parts(self, row):
        if isinstance(row, str):
            yield row, ("error",)
            return
        notice = ("connection_notice",) if row.connection_notice else ()
        yield row.time_prefix, ("time", "timestamp_visibility", *notice)
        yield row.direction_prefix, ("prefix", row.kind, *notice)
        for text, style in row.runs:
            tags = list(notice)
            if row.kind == "error":
                tags.append("error")
            if style.bold:
                tags.append("bold")
            for option, color in (("foreground", style.foreground), ("background", style.background)):
                if color is not None:
                    key = (option, color)
                    tag = self.ansi_tags.get(key)
                    if tag is None:
                        tag = f"ansi-{option}-{color}"
                        self.ansi_tags[key] = tag
                        self.log.tag_configure(tag, **{option: ansi_color(color, dark=self.palette is DARK)})
                    tags.append(tag)
            tags = tuple(tags)
            start = 0
            if row.kind in ("rx", "tx") and style.foreground is None and not self.output.hex_display:
                for match in SYNTAX.finditer(text):
                    if start != match.start():
                        yield text[start:match.start()], tags
                    yield match[0], (*tags, match.lastgroup)
                    start = match.end()
            if start < len(text):
                yield text[start:], tags
        yield "\n", notice


class TerminalWorkspace(ttk.Frame):
    def __init__(self, parent, root, journal, palette, body_font, inset, icon, select_target, log_actions, *, locale=None):
        super().__init__(parent)
        self.root, self.journal, self.palette = root, journal, palette
        self.root_motion = WindowMotion(root)
        self.body_font, self.inset, self.icon = body_font, inset, icon
        self.select_target = select_target
        self.log_actions = log_actions
        self.locale = locale if locale is not None else UiLocale(root)
        self.log_display = LogDisplay()
        self.highlighting = True
        self.log_font = font.Font(root=root, family="Consolas", size=12)
        self.bold_font = self.log_font.copy()
        self.bold_font.configure(weight="bold")
        self.floor = 0
        self.hex_display = False
        self.names: dict[str, str] = {}
        self.detected: tuple[str, ...] = ()
        self.sessions: tuple[str, ...] = ()
        self.views: dict[str | None, TerminalPane] = {}
        self.selected: set[str] | None = None
        self.floating: set[str] = set()
        self.overview = False
        self.docked: tuple[str | None, ...] = ()
        self.menu = None
        self.axis = tk.StringVar(master=self, value="vertical")
        self.split = SplitWindow(self, orient=self.axis.get(), background=palette.panel,
                                 borderwidth=0, sashwidth=10, sashrelief="flat", showhandle=True,
                                 proxybackground=palette.accent)
        self.empty = ttk.Label(self, textvariable=self.locale.label("没有停靠的终端，可从「终端布局」选择。"), anchor="center",
                               style="Caption.TLabel")
        self._layout()

    def label(self, port):
        if port is None:
            return self.locale("全部串口")
        name = self.names.get(port)
        return f"{port} · {name}" if name else port

    def set_detected(self, ports):
        self.detected = tuple(item["port"] for item in ports)
        for item in ports:
            port = item["port"]
            description = (item["description"] or "").strip().removesuffix(f" ({port})")
            if description.lower() not in ("", "n/a"):
                self.names[port] = description
            else:
                self.names.pop(port, None)
        for view in self.views.values():
            view.update_title()

    def set_connections(self, ports):
        self.sessions = tuple(ports)
        self._layout()

    def _view(self, port):
        if port not in self.views:
            self.views[port] = TerminalPane(self.split, port, self)
        return self.views[port]

    def _desired(self):
        if self.overview or (not self.sessions and self.selected is None and not self.floating):
            return (None,)
        ports = self.sessions if self.selected is None else sorted(self.selected, key=_port_order)
        return tuple(port for port in ports if port not in self.floating)

    def _layout(self):
        desired = self._desired()
        axis = self.axis.get()
        previous_axis = str(self.split.cget("orient"))
        if desired == self.docked and axis == previous_axis:
            return
        for pane in self.split.panes():
            self.split.forget(pane)
        if axis != previous_axis:
            self.split.configure(orient=axis)
        self.docked = desired
        if desired:
            self.empty.pack_forget()
            self.split.pack(fill="both", expand=True)
            minimum = 62
            dimension = "width" if axis == "horizontal" else "height"
            # Start from equal sizes instead of retaining the first terminal's full size.
            sizes = {dimension: minimum} if len(desired) > 1 else {}
            for port in desired:
                self.split.add(self._view(port), stretch="always", minsize=minimum, padx=2, pady=2, **sizes)
        else:
            self.split.pack_forget()
            self.empty.pack(fill="both", expand=True)

    def show_auto(self):
        self.selected, self.overview = None, False
        self._layout()

    def show_overview(self):
        self.overview = True
        self._layout()

    def show_only(self, port):
        self.selected, self.overview = {port}, False
        self._layout()

    def _set_visible(self, port, visible):
        if self.selected is None and not (visible and port in self.sessions):
            self.selected = set(self.sessions)
        if self.selected is not None:
            if visible:
                self.selected.add(port)
            else:
                self.selected.discard(port)
        self.overview = False
        self._layout()

    def detach(self, port):
        if port in self.floating:
            return
        view = self._view(port)
        self.floating.add(port)
        self._layout()
        self.root.wm_manage(view)
        view.motion = WindowMotion(view)
        view.update_title()
        view.iconbitmap(self.icon)
        view.geometry("760x420")
        view.minsize(330, 160)
        if view.close_action is None:
            view.close_action = view.register(lambda: self.return_view(port, dock=False))
        view.protocol("WM_DELETE_WINDOW", view.close_action)
        if self.root.state() == "withdrawn":
            view.withdraw()
        else:
            view.deiconify()
            style_native_frame(view, self.palette, dark=self.palette is DARK)

    def return_view(self, port, *, dock):
        view = self.views[port]
        view.motion.close()
        view.motion = None
        self.root.wm_forget(view)
        self.floating.remove(port)
        self._set_visible(port, dock)

    def _port_menu(self, menu, port):
        tr = self.locale
        if port in self.floating:
            menu.add_command(label=tr("停靠回主窗口"), command=lambda: self.return_view(port, dock=True))
            menu.add_command(label=tr("关闭独立显示（串口保持连接）"),
                             command=lambda: self.return_view(port, dock=False))
        else:
            menu.add_command(label=tr("主窗口只显示此串口"), command=lambda: self.show_only(port))
            if port in self.docked:
                menu.add_command(label=tr("隐藏这个终端"), command=lambda: self._set_visible(port, False))
            else:
                menu.add_command(label=tr("加入主窗口分屏"), command=lambda: self._set_visible(port, True))
            menu.add_command(label=tr("弹出为独立窗口"), command=lambda: self.detach(port))

    def show_menu(self, x, y, port=None, *, logs_only=False):
        tr = self.locale
        if self.menu is not None:
            self.menu.destroy()
        p = self.palette
        options = dict(tearoff=False, background=p.panel, foreground=p.ink,
                       activebackground=p.selection, activeforeground=p.ink)
        self.menu = tk.Menu(self, **options)
        if not logs_only:
            if port is not None:
                self._port_menu(self.menu, port)
                self.menu.add_separator()
            self.menu.add_command(label=tr("自动显示各串口终端"), command=self.show_auto)
            self.menu.add_command(label=tr("全部串口汇总"), command=self.show_overview)
            for axis, title in (("horizontal", "左右分屏"), ("vertical", "上下分屏")):
                self.menu.add_radiobutton(label=tr(title), value=axis, variable=self.axis,
                                          command=self._layout)
            known = sorted(set(self.detected) | set(self.sessions) | (self.selected or set()) | self.floating,
                           key=_port_order)
            if known:
                self.menu.add_separator()
                for item in known:
                    child = tk.Menu(self.menu, **options)
                    self._port_menu(child, item)
                    self.menu.add_cascade(label=self.label(item), menu=child)
            self.menu.add_separator()
        view = self.views.get(port)
        if view is not None and port in (*self.docked, *self.floating):
            self.menu.add_command(label=tr("清屏（此终端）"),
                                  command=lambda: view.clear_display(self.journal.read()["cursor"]))
            self.menu.add_command(label=tr("重置终端显示（不复位设备）"),
                                  command=lambda: view.clear_display(self.journal.read()["cursor"], reset=True))
            self.menu.add_separator()
        self.log_actions(self.menu, port)
        try:
            self.menu.tk_popup(x, y)
        finally:
            self.menu.grab_release()

    def apply_theme(self, palette):
        self.palette = palette
        self.split.configure(background=palette.panel, proxybackground=palette.accent)
        for port, view in self.views.items():
            view.apply_theme(palette)
            if port in self.floating and view.state() != "withdrawn":
                style_native_frame(view, palette, dark=palette is DARK)

    def set_format(self, hex_display):
        if hex_display != self.hex_display:
            self.hex_display = hex_display
            for view in self.views.values():
                view.reset()

    def set_log_display(self, display):
        self.log_display = display
        for view in self.views.values():
            view.set_display(display)

    def set_highlighting(self, enabled):
        if enabled != self.highlighting:
            self.highlighting = enabled
            for view in self.views.values():
                view.apply_highlighting()

    def refresh_language(self):
        for view in self.views.values():
            view.update_title()

    def clear(self):
        self.floor = self.journal.read()["cursor"]
        for view in self.views.values():
            view.clear_display(self.floor)

    @property
    def docked_moving(self):
        return self.root_motion.active or self.split.adjusting

    def poll(self, *, defer_docked=False):
        more = False
        paint_docked = not (defer_docked or self.docked_moving)
        for port in self.docked:
            more = self.views[port].poll(paint=paint_docked) or more
        for port in self.floating:
            view = self.views[port]
            more = view.poll(paint=not view.motion.active) or more
        return more
