import ctypes
import queue
import threading
import time
import tkinter as tk
import warnings
from pathlib import Path
from tkinter import filedialog, ttk

from flash_window import DownloadBar, FlashWindow, progress_text
from probe_runner import display_output
from serial_hub import APP_NAME, EOLS, PROBE_KINDS, BridgeError, Settings, available_ports
from serial_log import AutoLog, save_text
from terminal_output import LogDisplay
from terminal_workspace import DockableFrame, SplitWindow, TerminalWorkspace, WindowMotion
from ui_locale import UiLocale
from workbench_style import (
    DARK, LIGHT, WorkbenchThemes, capture_window_placement, restore_window_placement, style_native_frame, theme_icons,
)


ASSETS = Path(__file__).with_name("assets")
CALL_STATES = {"starting": "启动中", "running": "运行中", "finished": "已退出",
               "unknown": "结果未知", "failed": "启动失败"}
DEBUG_MIN_WIDTH = 240


class StatusTable(ttk.Treeview):
    def __init__(self, parent, **options):
        super().__init__(parent, **options)
        self._rows = {}

    def show_rows(self, rows):
        previous = self._rows
        if tuple(previous) == tuple(rows):
            for key, values in rows.items():
                if values != previous[key]:
                    self.item(key, values=values)
        else:
            for key in previous.keys() - rows.keys():
                self.delete(key)
            for index, (key, values) in enumerate(rows.items()):
                tags = ("band",) if index % 2 else ()
                if key in previous:
                    self.item(key, values=values, tags=tags)
                    self.move(key, "", index)
                else:
                    self.insert("", index, iid=key, values=values, tags=tags)
        self._rows = rows


def table(parent, columns, height, *, primary, expand=False):
    wrapper = ttk.Frame(parent)
    wrapper.pack(fill="both", expand=expand, pady=(6, 0))
    view = StatusTable(wrapper, columns=tuple(columns), show="headings", height=height, selectmode="browse")
    scale = parent.winfo_fpixels("1i") / 96
    for key, width in columns.items():
        anchor = "w" if key == primary else "center"
        view.heading(key, text=key, anchor=anchor)
        view.column(key, width=round(width * scale), minwidth=round((42 if key == primary else width) * scale),
                    stretch=key == primary, anchor=anchor)
    scrollbar = ttk.Scrollbar(wrapper, orient="vertical", command=view.yview)
    view.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    view.pack(side="left", fill="both", expand=True)
    return view


class CallDetailsWindow(tk.Toplevel):
    def __init__(self, root, book, palette, locale):
        super().__init__(root)
        self.withdraw()
        self.root, self.book = root, book
        self.locale = locale
        self.call_id = None
        self.body = None
        self.title(f'{locale("调试调用详情")} - {APP_NAME}')
        self.geometry("780x540")
        self.minsize(480, 330)
        self.iconbitmap(str(ASSETS / "serial_bridge.ico"))
        self.summary = tk.StringVar(master=self)
        card = ttk.Frame(self, style="Card.TFrame", padding=(14, 12))
        card.pack(fill="both", expand=True, padx=14, pady=14)
        ttk.Label(card, textvariable=locale.label("调试调用详情"), style="Section.TLabel").pack(anchor="w")
        ttk.Label(card, textvariable=self.summary, style="Caption.TLabel").pack(fill="x", pady=(4, 8))
        console = ttk.Frame(card, style="Console.TFrame", padding=7)
        console.pack(fill="both", expand=True)
        self.text = tk.Text(console, wrap="word", height=12, width=48, font=("Consolas", 10),
                            state="disabled", borderwidth=0, highlightthickness=0, padx=5)
        scrollbar = ttk.Scrollbar(console, orient="vertical", style="Console.Vertical.TScrollbar", command=self.text.yview)
        self.text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.apply_theme(palette)

    def apply_theme(self, p):
        self.palette = p
        self.configure(background=p.canvas)
        self.text.configure(background=p.console, foreground=p.console_ink,
                            selectbackground=p.selection, selectforeground=p.ink)
        if self.state() != "withdrawn":
            style_native_frame(self, p, dark=p is DARK)

    def show(self, key):
        reset = self.call_id != key
        self.call_id = key
        self.refresh(reset=reset)
        if self.root.state() != "withdrawn":
            self.deiconify()
            style_native_frame(self, self.palette, dark=self.palette is DARK)
            self.lift()

    def refresh(self, *, reset=False):
        try:
            call = self.book.details(self.call_id)
        except BridgeError as exc:
            self.summary.set(str(exc))
            if reset:
                self._replace_text("")
            return
        tr = self.locale
        state = tr(CALL_STATES[call["state"]])
        result = f' · {tr("退出码")} {call["exit_code"]}' if call["exit_code"] is not None else ""
        summary = tr("{tool} · {state}{result} · PID {pid} · {seconds:.2f} 秒",
                     tool=call["tool"], state=state, result=result, pid=call["pid"] or "—", seconds=call["elapsed_seconds"])
        if self.summary.get() != summary:
            self.summary.set(summary)
        discarded = tr("[早期输出已超出缓存，略去 {count:,} 字符]\n", count=call["discarded"]) if call["discarded"] else ""
        empty = tr("等待工具输出…" if call["state"] in ("starting", "running") else "工具没有报告输出。")
        parts = [tr("开始时间：{time}", time=call["started"])]
        if call["context"]:
            parts.append(call["context"])
        if call["error"]:
            parts.append(tr("启动错误：{error}", error=call["error"]))
        parts.append(tr("工具输出（stdout / stderr）：\n{output}", output=discarded + (call["output"] or empty)))
        body = display_output("\n\n".join(parts))
        if not reset and body == self.body:
            return
        top = self.text.index("@0,0")
        follow = self.body is not None and self.text.yview()[1] >= 0.99
        self._replace_text(body)
        if reset:
            self.text.yview_moveto(0)
        elif follow:
            self.text.see("end")
        else:
            self.text.yview(top)

    def _replace_text(self, body):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", body)
        self.text.configure(state="disabled")
        self.body = body

    def refresh_language(self):
        self.title(f'{self.locale("调试调用详情")} - {APP_NAME}')
        self.refresh()


class Terminal:
    def __init__(self, root, hub, api_port):
        self.root = root
        self.hub = hub
        self.next_refresh = self.next_port_scan = 0
        self.probe_scan_pending = self.port_scan_pending = False
        self.port_scan_announce = False
        self.results = queue.SimpleQueue()
        self.port_choices: dict[str, str] = {}
        self.connection_snapshot = None
        self.probe_snapshot = self.detected_ports = None
        self.palette = LIGHT
        self.locale = locale = UiLocale(root)
        self.fullscreen = False
        self.window_placement = None

        self.themes = WorkbenchThemes(root)
        self.body_font = self.themes.body_font
        self.theme_images = theme_icons(root)
        root.title(APP_NAME)
        root.geometry("1280x760")
        self.status = locale.var("就绪")
        self.port_count = locale.var("已打开 {count}", count=0)
        self.send_target = locale.var("发送目标：未选串口")
        self.mode = tk.StringVar(value=self.hub.mode)
        self.language_action = tk.StringVar(value="EN")
        self.fullscreen_action = locale.var("全屏")
        self.ai_status = locale.var("等待 AI 打开串口")
        display = LogDisplay()
        self.show_timestamps = tk.BooleanVar(value=display.timestamps)
        self.show_prefixes = tk.BooleanVar(value=display.prefixes)
        self.highlighting = tk.BooleanVar(value=True)
        self.log_button_text = locale.var("日志  \u25be")
        self.auto_log = None
        self.log_stopping = False
        self.flasher = None
        self.call_details = None
        self.debug_state = "docked"
        self.debug_width = 0
        self.debug_motion = None
        self.debug_restore_text = locale.var("恢复调试")
        self.debug_float_text = locale.var("独立调试")
        self.download_status = tk.StringVar()
        self.download_detail = locale.var("暂无经本工具启动的下载")
        self.download_call = None
        self._header()
        status_bar = self.status_bar = ttk.Frame(root, style="Workspace.TFrame", padding=(16, 0, 16, 8))
        status_bar.pack(side="bottom", fill="x")
        ttk.Label(status_bar, textvariable=self.status, style="Footer.TLabel").pack(side="left", fill="x", expand=True)
        self.bridge_address = locale.var("本机 AI · 127.0.0.1:{port}", port=api_port)
        self.endpoint_label = ttk.Label(status_bar, textvariable=self.bridge_address, style="Footer.TLabel")
        self.endpoint_label.pack(side="right", padx=(12, 0))
        ttk.Label(status_bar, textvariable=locale.label("探针与调用 · 每秒刷新"),
                  style="Footer.TLabel").pack(side="right", padx=(12, 0))
        ttk.Label(status_bar, textvariable=self.download_status, style="Footer.TLabel").pack(side="right")

        panes = self.panes = SplitWindow(root, orient="horizontal", background=self.palette.canvas,
                                        borderwidth=0, sashwidth=8, sashrelief="flat", showhandle=True,
                                        proxybackground=self.palette.accent)
        panes.pack(fill="both", expand=True, padx=14, pady=12)
        left = self.serial_pane = ttk.Frame(panes, style="Workspace.TFrame", padding=(0, 0, 5, 0))
        right = self.debug_pane = DockableFrame(panes, borderwidth=0, highlightthickness=0)
        panes.add(left, stretch="always", minsize=320)
        panes.add(right, stretch="never", minsize=DEBUG_MIN_WIDTH)
        self._serial_controls(left)
        self.debug_content = ttk.Frame(right, style="Workspace.TFrame", padding=(5, 0, 0, 0))
        self.debug_content.pack(fill="both", expand=True)
        self._debug_toolbar(self.debug_content)
        self.debug_body = ttk.Frame(self.debug_content, style="Workspace.TFrame")
        self.debug_body.pack(fill="both", expand=True)
        self.debug_close = right.register(self._hide_debug)
        self._probe_controls(self.debug_body)
        self._apply_content_colors()
        self._poll()
        root.update_idletasks()
        self.panes.paneconfigure(left, minsize=max(320, self.console_heading.winfo_reqwidth() + 33))
        self.full_minimum = max(1060, root.winfo_reqwidth()), max(620, root.winfo_reqheight())
        self._set_window_minimum(self.full_minimum)
        self._show_mode()
        root.bind("<F11>", self._toggle_fullscreen)
        root.bind("<Escape>", self._exit_fullscreen)

    def _header(self):
        try:
            self.root.iconbitmap(str(ASSETS / "serial_bridge.ico"))
            self.brand_icon = tk.PhotoImage(master=self.root, file=str(ASSETS / "serial_bridge.png"))
        except tk.TclError as exc:
            raise BridgeError(f"无法加载 {APP_NAME} 图标：{exc}") from exc
        header = self.header = ttk.Frame(self.root, style="Card.TFrame", padding=(16, 10))
        header.pack(fill="x", padx=14, pady=(12, 0))
        ttk.Label(header, image=self.brand_icon).pack(side="left", padx=(0, 12))
        brand = self.brand = ttk.Frame(header)
        brand.pack(side="left", fill="x", expand=True)
        title = ttk.Label(brand, text=APP_NAME, style="Brand.TLabel", anchor="w")
        subtitle = ttk.Label(brand, textvariable=self.locale.label("AI 硬件调试桥 · 串口终端 · 固件下载 · 调试监控"),
                             style="Caption.TLabel", anchor="w")
        title.pack(fill="x")
        subtitle.pack(fill="x")
        self._wrap_labels(brand, title, subtitle, padding=0, minimum=1)
        self.settings = ttk.Frame(self.root)
        self.settings.pack(in_=header, before=brand, side="right", padx=(8, 0))
        self.settings.lift()
        gap = 5
        self.theme_button = ttk.Button(self.settings, image=self.theme_images[LIGHT],
                                       style="Theme.TButton", command=self._switch_theme)
        self.theme_button.grid(row=0, column=3, sticky="ns", padx=(gap, 0))
        self.language_button = ttk.Button(self.settings, text="中文", width=-1,
                                          style="Settings.TButton", command=self._switch_language)
        # Size both language labels to the natural width of the wider one.
        self.settings.columnconfigure(2, minsize=self.language_button.winfo_reqwidth() + gap)
        self.language_button.configure(textvariable=self.language_action)
        self.language_button.grid(row=0, column=2, sticky="nsew", padx=(gap, 0))
        self.fullscreen_button = ttk.Button(self.settings, textvariable=self.fullscreen_action, width=-1,
                                            style="Settings.TButton", command=self._toggle_fullscreen)
        self.fullscreen_button.grid(row=0, column=1, sticky="ns", padx=(gap, 0))
        self.debug_restore = ttk.Button(self.settings, textvariable=self.debug_restore_text,
                                        style="Settings.TButton", command=self._dock_debug)
        self.debug_restore.grid(row=0, column=0, sticky="ns", padx=(0, 6))
        self.debug_restore.grid_remove()

    def _toggle_fullscreen(self, _event=None):
        self._set_fullscreen(not self.fullscreen)
        return "break"

    def _exit_fullscreen(self, _event=None):
        if self.fullscreen:
            self._set_fullscreen(False)
            return "break"

    def _set_fullscreen(self, enabled):
        if enabled == self.fullscreen:
            return
        if enabled:
            try:
                # Tk can lose the restore bounds when fullscreen starts from a maximized window.
                self.window_placement = capture_window_placement(self.root)
            except OSError as exc:
                self.status.set("无法进入全屏：{error}", error=exc)
                return
            self.root.minsize(1, 1)
        try:
            self.root.attributes("-fullscreen", enabled)
        except tk.TclError as exc:
            if enabled:
                self.root.minsize(*self.window_minimum)
                self.window_placement = None
            self.status.set("无法切换全屏：{error}", error=exc)
            return
        self.fullscreen = enabled
        self.settings.pack_forget()
        if enabled:
            self.header.pack_forget()
            self.settings.configure(style="Workspace.TFrame")
            self.settings.pack(in_=self.status_bar, side="right", before=self.endpoint_label)
        else:
            self.header.pack(fill="x", padx=14, pady=(12, 0), before=self.panes)
            self.settings.configure(style="TFrame")
            self.settings.pack(in_=self.header, before=self.brand, side="right", padx=(8, 0))
        for button in self.settings.winfo_children():
            style = "Theme.TButton" if button is self.theme_button else "Settings.TButton"
            button.configure(style=f"Workspace.{style}" if enabled else style)
        self.settings.lift()
        self.fullscreen_action.set("退出全屏" if enabled else "全屏")
        if not enabled:
            self.root.minsize(*self.window_minimum)
            if self.window_placement is not None:
                try:
                    restore_window_placement(self.root, self.window_placement)
                except OSError as exc:
                    self.status.set("无法恢复窗口位置：{error}", error=exc)
                self.window_placement = None
            style_native_frame(self.root, self.palette, dark=self.palette is DARK)

    def _set_window_minimum(self, minimum):
        self.window_minimum = minimum
        if not self.fullscreen:
            self.root.minsize(*minimum)

    def _switch_language(self):
        self.locale.switch()
        self.language_action.set("中文" if self.locale.language == "en" else "EN")
        plain = self.locale("文本")
        self.display.configure(values=(plain, "HEX"))
        if self.display.get() != "HEX":
            self.display.set(plain)
        self.workspace.refresh_language()
        for view in (self.ports, self.devices, self.calls):
            for column in view["columns"]:
                view.heading(column, text=self.locale(column))
        self._show_connections(self.hub.connections())
        self._sync_debug_view()
        if self.debug_state == "floating":
            self.debug_pane.title(f'{self.locale("调试监控")} - {APP_NAME}')
        for dialog in (self.flasher, self.call_details):
            if dialog is not None and dialog.winfo_exists():
                dialog.refresh_language()
        if self.flasher is not None and self.flasher.winfo_exists() and self.probe_snapshot is not None:
            self.flasher.update_calls(self.probe_snapshot["calls"])
        self.root.after_idle(self._fit_language)

    def _fit_language(self):
        self._layout_debug_actions()
        self.panes.paneconfigure(self.serial_pane, minsize=max(320, self.console_heading.winfo_reqwidth() + 33))

    def _debug_toolbar(self, parent):
        card = ttk.Frame(parent, style="Card.TFrame", padding=(12, 8))
        card.pack(fill="x", pady=(0, 10))
        ttk.Label(card, textvariable=self.locale.label("调试监控"), style="Section.TLabel").pack(anchor="w")
        actions = self.debug_toolbar = ttk.Frame(card)
        actions.pack(fill="x", pady=(5, 0))
        self.debug_buttons = {
            "flash": ttk.Button(actions, textvariable=self.locale.label("下载器"), width=-1, command=self._show_flasher),
            "hide": ttk.Button(actions, textvariable=self.locale.label("收起调试"), width=-1, command=self._hide_debug),
            "float": ttk.Button(actions, textvariable=self.debug_float_text, width=-1, command=self._toggle_debug_window),
        }
        self.debug_columns = 0
        actions.bind("<Configure>", self._layout_debug_actions)
        self._layout_debug_actions()

    def _layout_debug_actions(self, event=None):
        buttons = tuple(self.debug_buttons.values())
        columns = len(buttons)
        available = event.width if event is not None else self.debug_toolbar.winfo_width()
        if available > 1:
            width = max(button.winfo_reqwidth() for button in buttons)
            columns = min(columns, max(1, (available + 4) // (width + 4)))
        if self.debug_columns == columns:
            return
        self.debug_columns = columns
        for index, button in enumerate(buttons):
            self.debug_toolbar.columnconfigure(index, weight=int(index < columns))
            row, column = divmod(index, columns)
            button.grid(row=row, column=column, sticky="ew",
                        padx=(0, 4 if column < columns - 1 else 0), pady=(0, 4))

    def _toggle_debug_window(self):
        if self.debug_state == "floating":
            self._dock_debug()
        else:
            self._float_debug()

    def _sync_debug_actions(self):
        floating = self.debug_state == "floating"
        self.debug_float_text.set("停靠调试" if floating else "独立调试")
        if self.debug_state == "docked":
            self.debug_restore.grid_remove()
        else:
            self.debug_restore_text.set("停靠调试" if floating else "恢复调试")
            self.debug_restore.grid()

    def _hide_debug(self):
        if self.debug_state == "docked":
            self.debug_width = max(self.debug_pane.winfo_width(), DEBUG_MIN_WIDTH)
            self.panes.forget(self.debug_pane)
            header_width = self.header.winfo_reqwidth() + self.debug_restore.winfo_reqwidth() + 34
            self._set_window_minimum((max(740, header_width, self.serial_pane.winfo_reqwidth() + 28),
                                      self.full_minimum[1]))
        elif self.debug_state == "floating":
            self.debug_motion.close()
            self.debug_motion = None
            self.debug_pane.withdraw()
            self.root.wm_forget(self.debug_pane)
            self.debug_content.configure(padding=(5, 0, 0, 0))
        self.debug_state = "hidden"
        self._sync_debug_actions()
        self._show_download()

    def _dock_debug(self):
        if self.debug_state == "docked":
            return
        self._hide_debug()
        self._set_window_minimum(self.full_minimum)
        self.panes.add(self.debug_pane, width=self.debug_width, stretch="never", minsize=DEBUG_MIN_WIDTH)
        self.debug_state = "docked"
        self._sync_debug_actions()
        self._sync_debug_view()

    def _float_debug(self):
        pane = self.debug_pane
        if self.debug_state == "floating":
            pane.deiconify()
            pane.lift()
            return
        self._hide_debug()
        self.debug_state = "floating"
        self._sync_debug_actions()
        self.root.wm_manage(pane)
        self.debug_motion = WindowMotion(pane)
        self.debug_content.configure(padding=12)
        pane.title(f'{self.locale("调试监控")} - {APP_NAME}')
        pane.iconbitmap(str(ASSETS / "serial_bridge.ico"))
        pane.geometry(f"{max(560, self.debug_width, self.debug_body.winfo_reqwidth() + 24)}x580")
        pane.minsize(360, 360)
        pane.protocol("WM_DELETE_WINDOW", self.debug_close)
        if self.root.state() == "withdrawn":
            pane.withdraw()
        else:
            pane.deiconify()
            style_native_frame(pane, self.palette, dark=self.palette is DARK)
        self._sync_debug_view()

    def _show_flasher(self):
        if self.flasher is not None and self.flasher.winfo_exists():
            self.flasher.deiconify()
            self.flasher.lift()
            return
        self.flasher = FlashWindow(
            self.root, self.hub, self._run, lambda callback, result: self.results.put((callback, result)),
            self.palette, str(ASSETS / "serial_bridge.ico"), locale=self.locale,
        )

    def request_close(self):
        if self.flasher is not None and self.flasher.winfo_exists() and self.flasher.busy:
            self.status.set("固件下载尚未结束，请等待下载器退出。")
            return
        self.root.quit()

    def _serial_controls(self, parent):
        label = self.locale.label
        connections = self.connections_card = ttk.Frame(parent, style="Card.TFrame", padding=(12, 9))
        connections.pack(fill="x", pady=(0, 10))
        heading = ttk.Frame(connections)
        heading.pack(fill="x", pady=(0, 6))
        ttk.Label(heading, textvariable=label("串口连接"), style="Section.TLabel").pack(side="left")
        ttk.Label(heading, textvariable=self.port_count, style="Badge.TLabel").pack(side="right")
        row = ttk.Frame(connections)
        row.pack(fill="x", pady=(0, 6))
        ttk.Label(row, textvariable=label("端口"), style="Caption.TLabel").pack(side="left")
        self.choose_port = ttk.Combobox(row, width=26)
        self.choose_port.pack(side="left", padx=5)
        ttk.Button(row, textvariable=label("刷新串口"), command=self._refresh_available).pack(side="left", padx=(0, 5))
        ttk.Button(row, textvariable=label("打开端口"), style="Primary.TButton", command=self._open).pack(side="left")
        ttk.Button(row, textvariable=label("关闭所选"), command=self._close).pack(side="right")

        row = ttk.Frame(connections)
        row.pack(fill="x")
        self.baud = self._setting(row, "波特率", (9600, 38400, 57600, 115200, 230400, 460800, 921600), 115200, 9)
        self.bits = self._setting(row, "数据位", (5, 6, 7, 8), 8, 3, readonly=True)
        self.parity = self._setting(row, "校验", ("N", "E", "O", "M", "S"), "N", 3, readonly=True)
        self.stop = self._setting(row, "停止位", (1, 1.5, 2), 1, 4, readonly=True)
        self.flow = self._setting(row, "流控", ("none", "xonxoff", "rtscts"), "none", 7, readonly=True)
        self.ports = table(connections, {"端口": 68, "设备": 156, "串口参数": 165, "状态": 72}, 3, primary="设备")
        self.ports.bind("<<TreeviewSelect>>", self._show_send_target)
        self.ports.bind("<Button-3>", self._connection_menu)

        console = self.console_card = ttk.Frame(parent, style="Card.TFrame", padding=(12, 9))
        console.pack(fill="both", expand=True)
        heading = self.console_heading = ttk.Frame(console)
        heading.pack(fill="x", pady=(0, 6))
        ttk.Label(heading, textvariable=label("实时终端"), style="Section.TLabel").pack(side="left")
        modes = ttk.Frame(heading)
        modes.pack(side="right")
        self.mode_buttons = {}
        for value, title in (("manual", "手动模式"), ("ai", "AI 模式")):
            button = ttk.Radiobutton(modes, textvariable=label(title), value=value, variable=self.mode,
                                     command=self._switch_mode, style="Mode.TRadiobutton")
            button.pack(side="left", padx=(4, 0))
            self.mode_buttons[value] = button
        row = ttk.Frame(console)
        row.pack(fill="x")
        layout_button = ttk.Button(row, textvariable=label("终端布局  \u25be"))
        layout_button.configure(command=lambda: self.workspace.show_menu(
            layout_button.winfo_rootx(), layout_button.winfo_rooty() + layout_button.winfo_height(),
        ))
        layout_button.pack(side="right")
        log_button = ttk.Button(row, textvariable=self.log_button_text)
        log_button.configure(command=lambda: self.workspace.show_menu(
            log_button.winfo_rootx(), log_button.winfo_rooty() + log_button.winfo_height(), logs_only=True,
        ))
        log_button.pack(side="right", padx=(0, 5))
        self.ai_badge = ttk.Label(row, textvariable=self.ai_status, style="Badge.TLabel")
        self.log_controls = ttk.Frame(row)
        self.log_controls.pack(side="left", fill="x", expand=True)
        ttk.Button(self.log_controls, textvariable=label("清空显示"), command=lambda: self.workspace.clear()).pack(side="right")
        self.display = self._setting(self.log_controls, "格式", ("文本", "HEX"), "文本", 6, readonly=True)
        self.display.bind("<<ComboboxSelected>>", self._set_terminal_format)

        self.workspace = TerminalWorkspace(
            console, self.root, self.hub.journal, self.palette, self.body_font,
            self.themes.console_inset, str(ASSETS / "serial_bridge.ico"), self._select_target, self._log_actions,
            locale=self.locale,
        )
        self.workspace.pack(fill="both", expand=True, pady=(5, 6))

        self.send_controls = ttk.Frame(console)
        self.send_controls.pack(fill="x")
        hint = ttk.Frame(self.send_controls)
        hint.pack(fill="x", pady=(0, 3))
        ttk.Label(hint, textvariable=self.send_target, style="Caption.TLabel").pack(side="left")
        ttk.Label(hint, textvariable=label("Enter 发送"), style="Caption.TLabel").pack(side="right")
        row = ttk.Frame(self.send_controls)
        row.pack(fill="x")
        ttk.Button(row, textvariable=label("发送"), style="Primary.TButton", command=self._send).pack(side="right", padx=(5, 0))
        self.send_mode = self._setting(row, "编码", ("UTF-8", "HEX"), "UTF-8", 6, readonly=True)
        self.eol = self._setting(row, "行尾", tuple(EOLS), "none", 6, readonly=True)
        self.send_input = ttk.Entry(row, width=8)
        self.send_input.pack(side="left", fill="x", expand=True, ipady=2)
        self.send_input.bind("<Return>", self._send)

    def _switch_theme(self):
        dark = self.palette is LIGHT
        self.palette = DARK if dark else LIGHT
        self.themes.use(self.palette)
        self.theme_button.configure(image=self.theme_images[self.palette])
        self._apply_content_colors()
        if not self.fullscreen:
            style_native_frame(self.root, self.palette, dark=dark)

    def _apply_content_colors(self):
        p = self.palette
        self.panes.configure(background=p.canvas, proxybackground=p.accent)
        self.debug_pane.configure(background=p.canvas)
        if self.debug_state == "floating" and self.debug_pane.state() != "withdrawn":
            style_native_frame(self.debug_pane, p, dark=p is DARK)
        self.workspace.apply_theme(p)
        if self.flasher is not None and self.flasher.winfo_exists():
            self.flasher.apply_theme(p)
        if self.call_details is not None and self.call_details.winfo_exists():
            self.call_details.apply_theme(p)
        for view in (self.ports, self.devices, self.calls):
            view.tag_configure("band", background=p.stripe)

    def _switch_mode(self):
        mode = self.mode.get()
        self.hub.set_mode(mode)
        self._show_mode()
        self._set_terminal_format()
        self.status.set("AI 管理串口，已有连接继续工作。" if mode == "ai"
                        else "手动管理串口，AI 只能读取数据。")

    def _show_mode(self):
        if self.mode.get() == "ai":
            self.connections_card.pack_forget()
            self.log_controls.pack_forget()
            self.send_controls.pack_forget()
            self.ai_badge.pack(side="left")
        else:
            self.ai_badge.pack_forget()
            self.connections_card.pack(fill="x", pady=(0, 10), before=self.console_card)
            self.log_controls.pack(side="left", fill="x", expand=True)
            self.send_controls.pack(fill="x")

    def _show_send_target(self, _event=None):
        selected = self.ports.selection()
        if selected:
            self.send_target.set("发送目标：{port}", port=self.workspace.label(selected[0]))
        else:
            self.send_target.set("发送目标：未选串口")

    def _select_target(self, port):
        if self.ports.exists(port):
            self.ports.selection_set(port)
            self.ports.see(port)

    def _connection_menu(self, event):
        port = self.ports.identify_row(event.y) or None
        if port is not None:
            self._select_target(port)
        self.workspace.show_menu(event.x_root, event.y_root, port)
        return "break"

    def _set_terminal_format(self, _event=None):
        self.workspace.set_format(self.mode.get() == "manual" and self.display.get() == "HEX")

    def _log_actions(self, menu, port):
        tr = self.locale
        menu.add_checkbutton(label=tr("显示时间戳"), variable=self.show_timestamps, command=self._update_log_display)
        menu.add_checkbutton(label=tr("显示 COM / RX / TX 前缀"), variable=self.show_prefixes,
                             command=self._update_log_display)
        themes = tk.Menu(menu, tearoff=False)
        for enabled, title in ((True, "代码高亮"), (False, "普通文本")):
            themes.add_radiobutton(label=tr(title), value=enabled, variable=self.highlighting,
                                   command=lambda: self.workspace.set_highlighting(self.highlighting.get()))
        menu.add_cascade(label=tr("文本显示主题"), menu=themes)
        if port is not None:
            menu.add_command(label=tr("保存此终端日志…"), command=lambda: self._save_log(port))
        else:
            visible = (*self.workspace.docked, *sorted(self.workspace.floating))
            if len(visible) == 1:
                menu.add_command(label=tr("保存终端日志…"), command=lambda: self._save_log(visible[0]))
            elif visible:
                files = tk.Menu(menu, tearoff=False)
                for item in visible:
                    files.add_command(label=self.workspace.label(item), command=lambda p=item: self._save_log(p))
                menu.add_cascade(label=tr("保存终端日志…"), menu=files)
        menu.add_separator()
        menu.add_command(label=tr("停止自动保存" if self.auto_log is not None else "开启自动保存…"),
                         state="disabled" if self.log_stopping else "normal", command=self._toggle_auto_log)

    def _update_log_display(self):
        display = LogDisplay(self.show_timestamps.get(), self.show_prefixes.get())
        self.workspace.set_log_display(display)
        if self.auto_log is not None:
            self.auto_log.set_display(display)

    def _save_log(self, port):
        view = self.workspace.views.get(port)
        text = view.displayed_text() if view is not None else ""
        if not text:
            self.status.set("这个终端没有可保存的日志。")
            return
        tr = self.locale
        parent = view if port in self.workspace.floating else self.root
        path = filedialog.asksaveasfilename(
            parent=parent, title=tr("保存终端日志"), initialfile=f"{port or 'serial-bridge'}.log",
            defaultextension=".log", filetypes=((tr("日志"), "*.log"), (tr("文本"), "*.txt"), (tr("所有文件"), "*")),
        )
        if path:
            self._run(lambda: save_text(path, text), lambda result: self.status.set("日志已保存：{path}", path=result))

    def _capture_notice(self, result):
        message, finished = result
        if finished:
            self.auto_log = None
            self.log_stopping = False
            self.log_button_text.set("日志  \u25be")
        self.status.set(message)

    def _toggle_auto_log(self):
        if self.auto_log is not None:
            self.log_stopping = True
            self.log_button_text.set("日志 · 正在写完")
            self.auto_log.stop()
            return
        directory = filedialog.askdirectory(parent=self.root, title=self.locale("选择自动保存目录"), mustexist=True)
        if not directory:
            return
        try:
            self.auto_log = AutoLog(
                self.hub.journal, directory, self.workspace.log_display,
                lambda message, finished: self.results.put((self._capture_notice, (message, finished))),
            )
        except BridgeError as exc:
            self.status.set(str(exc))
            return
        self.log_button_text.set("日志 · 保存中")
        self.status.set("自动保存已开启：{path}", path=self.auto_log.directory)

    def finish_capture(self):
        if self.auto_log is not None:
            self.auto_log.stop()
            self.auto_log.wait()

    def _probe_controls(self, parent):
        self.device_status = self.locale.var()
        self.call_status = self.locale.var()
        self.devices = self._probe_card(
            parent, "已连接的 USB 探针", {"类别": 82, "设备": 214, "VID:PID": 88},
            "设备", self.device_status, 2,
        )
        download_card = ttk.Frame(parent, style="Card.TFrame", padding=(12, 9))
        download_card.pack(fill="x", pady=(0, 10))
        ttk.Label(download_card, textvariable=self.locale.label("下载进度"), style="Section.TLabel").pack(anchor="w")
        detail = ttk.Label(download_card, textvariable=self.download_detail, style="Caption.TLabel", wraplength=345)
        detail.pack(fill="x")
        self._wrap_labels(download_card, detail)
        self.download_bar = DownloadBar(download_card)
        self.calls = self._probe_card(
            parent, "调试调用记录", {"类别": 82, "命令": 114, "状态": 74, "耗时": 60, "退出码": 57},
            "命令", self.call_status, 2, expand=True, action=self._show_call_details,
        )
        self.calls.bind("<Double-1>", lambda event: self._show_call_details(self.calls.identify_row(event.y)))
        self.calls.bind("<Return>", lambda _event: self._show_call_details())

    def _show_call_details(self, key=None):
        if key is None:
            selected = self.calls.selection()
            key = selected[0] if selected else ""
        if not key:
            self.call_status.set("请先选择一条调试调用记录。")
            return
        if self.call_details is None or not self.call_details.winfo_exists():
            self.call_details = CallDetailsWindow(self.root, self.hub.probes, self.palette, self.locale)
        self.call_details.show(key)

    def _probe_card(self, parent, title, columns, primary, status, height, expand=False, action=None):
        card = ttk.Frame(parent, style="Card.TFrame", padding=(12, 9))
        card.pack(fill="both" if expand else "x", expand=expand, pady=(0, 0 if expand else 10))
        heading = ttk.Frame(card)
        heading.pack(fill="x")
        ttk.Label(heading, textvariable=self.locale.label(title), style="Section.TLabel").pack(side="left")
        if action is not None:
            ttk.Button(heading, textvariable=self.locale.label("查看详情"), width=-1, command=action).pack(side="right")
        view = table(card, columns, height, primary=primary, expand=expand)
        footer = ttk.Label(card, textvariable=status, style="Caption.TLabel", wraplength=345)
        footer.pack(fill="x", pady=(5, 0))
        self._wrap_labels(card, footer)
        return view

    @staticmethod
    def _wrap_labels(container, *labels, padding=26, minimum=140):
        def rewrap(event):
            width = max(minimum, event.width - padding)
            for label in labels:
                if width != int(label.cget("wraplength") or 0):
                    label.configure(wraplength=width)

        container.bind("<Configure>", rewrap)

    def _setting(self, parent, label, values, initial, width, readonly=False):
        ttk.Label(parent, textvariable=self.locale.label(label), style="Caption.TLabel").pack(side="left")
        field = ttk.Combobox(parent, values=values, width=width, state="readonly" if readonly else "normal")
        field.set(initial)
        field.pack(side="left", padx=(4, 7))
        return field

    def _run(self, task, done, failed=None):
        def worker():
            try:
                result = task()
            except BridgeError as exc:
                self.results.put((failed, str(exc)))
            else:
                self.results.put((done, result))

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_available(self, *, announce=True):
        if announce:
            self.port_scan_announce = True
            self.status.set("正在刷新串口…")
        if self.port_scan_pending:
            return
        self.port_scan_pending = True
        self.next_port_scan = time.monotonic() + 2

        def show(ports):
            self.port_scan_pending = False
            if ports != self.detected_ports:
                self.detected_ports = ports
                selected = self.choose_port.get().strip()
                port = self.port_choices.get(selected, selected).upper()
                self.workspace.set_detected(ports)
                labels = {item["port"]: self.workspace.label(item["port"]) for item in ports}
                self.port_choices = {label: name for name, label in labels.items()}
                self.choose_port.configure(values=tuple(self.port_choices))
                if port in labels:
                    self.choose_port.set(labels[port])
                elif not selected and labels:
                    self.choose_port.set(next(iter(self.port_choices)))
                self._show_connections(self.hub.connections())
            if self.port_scan_announce:
                self.port_scan_announce = False
                self.status.set("枚举到 {count} 个系统串口。", count=len(ports))

        def failed(message):
            self.port_scan_pending = False
            self.port_scan_announce = False
            self.status.set(message)

        self._run(available_ports, show, failed)

    def _open(self):
        try:
            config = Settings(int(self.baud.get()), int(self.bits.get()), self.parity.get(),
                              float(self.stop.get()), self.flow.get())
        except ValueError as exc:
            self.status.set("串口设置无效：{error}", error=exc)
            return
        selected = self.choose_port.get().strip()
        port = self.port_choices.get(selected, selected)
        self.status.set("正在打开 {port}…", port=port)
        self._run(lambda: self.hub.open(port, config, "manual"),
                  lambda info: self.status.set("{port} 已打开。", port=info["port"]))

    def _selection(self):
        selected = self.ports.selection()
        if not selected:
            self.status.set("请在列表中选中一个已打开的串口。")
            return None
        return selected[0]

    def _close(self):
        port = self._selection()
        if port:
            self._run(lambda: self.hub.close(port, "manual"), lambda _: self.status.set("{port} 已关闭。", port=port))

    def _send(self, _event=None):
        port = self._selection()
        if port is None:
            return
        text = self.send_input.get()
        try:
            data = bytes.fromhex(text) if self.send_mode.get() == "HEX" else text.encode("utf-8")
        except ValueError as exc:
            self.status.set("发送内容无效：{error}", error=exc)
            return
        payload = data + EOLS[self.eol.get()]
        self._run(lambda: self.hub.send(port, payload, "manual"),
                  lambda count: self.status.set("{port} 已发送 {count} 字节。", port=port, count=count))

    def _show_connections(self, connections):
        self.connection_snapshot = connections
        states = {"open": "打开", "closing": "关闭中", "closed": "已关闭", "error": "错误"}
        rows = {}
        for item in connections:
            port = item["port"]
            settings = item["settings"]
            summary = f'{settings["baud"]} / {settings["bits"]}{settings["parity"]}{settings["stop"]:g} / {settings["flow"]}'
            rows[port] = (port, self.workspace.names.get(port, self.locale("未识别")), summary,
                          self.locale(states[item["state"]]))
        self.ports.show_rows(rows)
        self.workspace.set_connections(rows)
        opened = [item["port"] for item in connections if item["state"] == "open"]
        self.port_count.set("已打开 {count}", count=len(opened))
        if opened:
            self.ai_status.set("AI 控制 · {count} 个串口", count=len(opened))
        else:
            self.ai_status.set("等待 AI 打开串口")
        if not self.ports.selection() and len(opened) == 1:
            self.ports.selection_set(opened[0])
        self._show_send_target()

    def _refresh_probes(self):
        if self.probe_scan_pending:
            return
        self.probe_scan_pending = True

        def show(snapshot):
            self.probe_scan_pending = False
            self._show_probes(snapshot)

        def failed(message):
            self.probe_scan_pending = False
            self.call_status.set(message)

        self._run(self.hub.probes.snapshot, show, failed)

    def _show_probes(self, snapshot):
        if self.call_details is not None and self.call_details.winfo_exists():
            self.call_details.refresh()
        if snapshot == self.probe_snapshot:
            return
        self.probe_snapshot = snapshot
        calls = snapshot["calls"]
        if self.flasher is not None and self.flasher.winfo_exists():
            self.flasher.update_calls(calls)
        downloads = [call for call in calls if call["progress"] is not None]
        self.download_call = next((call for call in downloads if call["state"] == "running"),
                                  downloads[0] if downloads else None)
        self._sync_debug_view()

    def _sync_debug_view(self):
        self._show_download()
        snapshot = self.probe_snapshot
        if self.debug_state == "hidden" or snapshot is None:
            return
        self.devices.show_rows({
            str(index): (item["kind"], item["name"], f'{item["vid"]}:{item["pid"]}')
            for index, item in enumerate(snapshot["devices"])
        })
        if snapshot["device_scan_error"]:
            self.device_status.set(snapshot["device_scan_error"])
        else:
            self.device_status.set("发现 {count} 个已识别的 USB 探针。", count=len(snapshot["devices"]))
        calls = snapshot["calls"]
        self.calls.show_rows({
            item["id"]: (
                PROBE_KINDS[item["kind"]],
                item["tool"], self.locale(CALL_STATES[item["state"]]), f'{item["elapsed_seconds"]:.2f}s',
                item["exit_code"] if item["exit_code"] is not None else "-",
            )
            for item in calls
        })
        if snapshot["scan_error"]:
            self.call_status.set(snapshot["scan_error"])
        elif calls and calls[0]["error"]:
            self.call_status.set("{error}（可查看详情）", error=calls[0]["error"][:100])
        elif calls:
            self.call_status.set("{count} 条记录 · 双击查看命令、输出与结果", count=len(calls))
        else:
            self.call_status.set("通过 debug-run 或 probe-run 启动的调用会在这里显示。")

    def _show_download(self):
        call = self.download_call
        if call is not None:
            text = f'{PROBE_KINDS[call["kind"]]} · {progress_text(call, self.locale)}'
            active = call["state"] == "running"
            percent = call["progress"]["percent"] if active else None
        else:
            text, active, percent = "", False, None
        if self.download_status.get() != text:
            self.download_status.set(text)
            self.download_detail.set(text or "暂无经本工具启动的下载")
        if self.download_bar.show_progress(active and self.debug_state != "hidden", percent):
            if not self.download_bar.winfo_manager():
                self.download_bar.pack(fill="x", pady=(6, 0))
        elif self.download_bar.winfo_manager():
            self.download_bar.pack_forget()

    def _poll(self):
        moving = (self.panes.adjusting or self.workspace.docked_moving
                  or (self.debug_motion is not None and self.debug_motion.active))
        if not moving:
            self._refresh_status()
        more = self.workspace.poll(defer_docked=moving)
        self.root.after(10 if more else 35 if moving else 70, self._poll)

    def _refresh_status(self):
        while True:
            try:
                callback, result = self.results.get_nowait()
            except queue.Empty:
                break
            if callback is None:
                self.status.set(result)
            else:
                callback(result)
        connections = self.hub.connections()
        if connections != self.connection_snapshot:
            self._show_connections(connections)
        now = time.monotonic()
        if now >= self.next_refresh:
            self._refresh_probes()
            self.next_refresh = now + 1
        if now >= self.next_port_scan:
            self._refresh_available(announce=False)


def run_gui(hub, api, path):
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    if not user32.IsProcessDPIAware() and not user32.SetProcessDPIAware():
        warnings.warn(f"无法启用 Windows DPI 感知：{ctypes.get_last_error()}", RuntimeWarning)
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise BridgeError(f"无法启动 Tk 桌面窗口：{exc}") from exc
    root.withdraw()
    try:
        with api(hub, path) as port:
            terminal = Terminal(root, hub, port)
            try:
                root.protocol("WM_DELETE_WINDOW", terminal.request_close)
                root.deiconify()
                style_native_frame(root, terminal.palette, dark=terminal.palette is DARK)
                root.mainloop()
            finally:
                terminal.finish_capture()
    finally:
        root.destroy()
