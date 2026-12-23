import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from flash_image import IMAGE_FILE_TYPES, ImagePreview, hex_address, read_image
from flash_tools import BACKENDS, JLINK_TARGETS, FlashJob, describe_ranges, devices, download
from serial_hub import APP_NAME, BridgeError
from ui_locale import UiLocale
from workbench_style import DARK, style_native_frame


def progress_text(call, tr):
    progress = call["progress"]
    if call["state"] == "finished":
        result = tr("下载完成") if call["exit_code"] == 0 else tr("下载失败（退出码 {code}）", code=call["exit_code"])
        return tr("{result} · {seconds:.2f} 秒", result=result, seconds=call["elapsed_seconds"])
    if call["state"] == "failed":
        return tr("启动失败")
    if call["state"] == "unknown":
        return tr("结果未知")
    phase = tr(progress["phase"] if progress else "准备下载")
    if progress is None or progress["percent"] is None:
        return tr("{phase} · 工具未报告百分比", phase=phase)
    return f'{phase} {progress["percent"]}%'


class DownloadBar(ttk.Progressbar):
    def __init__(self, parent):
        super().__init__(parent, maximum=100, mode="determinate")
        self.activity = None

    def show_progress(self, active, percent=None):
        activity = (active, percent)
        if self.activity != activity:
            self.stop()
            animated = active and percent is None
            self.configure(mode="indeterminate" if animated else "determinate", value=percent or 0)
            if animated:
                self.start(80)
            self.activity = activity
        return active


class FlashWindow(tk.Toplevel):
    def __init__(self, root, hub, submit, post, palette, icon, *, locale=None):
        super().__init__(root)
        self.withdraw()
        self._address_trace = None
        self._size_task = None
        self.hub, self.submit, self.post = hub, submit, post
        self.locale = locale if locale is not None else UiLocale(root)
        label = self.locale.label
        self.image = None
        self.image_preview = None
        self.page = 0
        self.busy = False
        self.reading = False
        self.call_id = None
        self.title(f'{self.locale("固件下载器")} - {APP_NAME}')
        self.iconbitmap(icon)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.backend = tk.StringVar(master=self, value=BACKENDS["jlink"])
        self.target = tk.StringVar(master=self)
        self.probe = tk.StringVar(master=self)
        self.address = tk.StringVar(master=self)
        self.file_label = self.locale.var("未选择镜像")
        self.preview_label = self.locale.var()
        self.jump_address = tk.StringVar(master=self)
        self.status = self.locale.var("选择后端、目标和镜像；确认前不会连接目标。")

        card = ttk.Frame(self, style="Card.TFrame", padding=14)
        card.pack(fill="both", expand=True, padx=14, pady=14)
        card.columnconfigure(1, weight=1)
        card.rowconfigure(6, weight=1)
        ttk.Label(card, textvariable=label("固件下载器"), style="Section.TLabel").grid(row=0, columnspan=3, sticky="w")
        ttk.Label(card, textvariable=label("下载后端")).grid(row=1, column=0, sticky="w", pady=6)
        self.choose_backend = ttk.Combobox(card, values=tuple(BACKENDS.values()), textvariable=self.backend,
                                           state="readonly", width=16)
        self.choose_backend.grid(row=1, column=1, columnspan=2, sticky="ew")
        self.choose_backend.bind("<<ComboboxSelected>>", self._backend_changed)
        ttk.Label(card, textvariable=label("目标设备")).grid(row=2, column=0, sticky="w", pady=6)
        self.choose_target = ttk.Combobox(card, values=JLINK_TARGETS, textvariable=self.target, width=12)
        self.choose_target.grid(row=2, column=1, sticky="ew")
        self.catalog_button = ttk.Button(card, textvariable=label("读取设备列表"), command=self._read_catalog)
        self.catalog_button.grid(row=2, column=2, padx=(8, 0), sticky="ew")
        ttk.Label(card, textvariable=label("探针 ID")).grid(row=3, column=0, sticky="w", pady=6)
        self.probe_field = ttk.Entry(card, textvariable=self.probe, width=12)
        self.probe_field.grid(row=3, column=1, sticky="ew")
        ttk.Label(card, textvariable=label("多个探针时必填"), style="Caption.TLabel").grid(row=3, column=2, padx=(8, 0))
        ttk.Label(card, textvariable=label("BIN/RAW 地址（HEX）")).grid(row=4, column=0, sticky="w", pady=6)
        self.address_field = ttk.Entry(card, textvariable=self.address, width=12, state="disabled")
        self.address_field.grid(row=4, column=1, sticky="ew")
        ttk.Label(card, textvariable=label("例如 0x28000000"), style="Caption.TLabel").grid(row=4, column=2, padx=(8, 0))
        ttk.Label(card, textvariable=label("镜像")).grid(row=5, column=0, sticky="w", pady=6)
        ttk.Entry(card, textvariable=self.file_label, width=12, state="readonly").grid(row=5, column=1, sticky="ew")
        self.choose_image = ttk.Button(card, textvariable=label("选择文件…"), command=self._choose_image)
        self.choose_image.grid(row=5, column=2, padx=(8, 0), sticky="ew")

        preview_area = ttk.Frame(card)
        preview_area.grid(row=6, column=0, columnspan=3, sticky="nsew", pady=(6, 8))
        nav = ttk.Frame(preview_area)
        nav.pack(side="bottom", fill="x", pady=(6, 0))
        page_buttons = ttk.Frame(nav)
        page_buttons.pack(fill="x")
        self.first_page = ttk.Button(page_buttons, textvariable=label("首页"), width=-1, command=lambda: self._set_page(0))
        self.previous_page = ttk.Button(page_buttons, textvariable=label("上一页"), width=-1,
                                        command=lambda: self._set_page(self.page - 1))
        self.next_page = ttk.Button(page_buttons, textvariable=label("下一页"), width=-1,
                                    command=lambda: self._set_page(self.page + 1))
        self.last_page = ttk.Button(page_buttons, textvariable=label("末页"), width=-1,
                                    command=lambda: self._set_page(self.image_preview.page_count - 1))
        for button in (self.first_page, self.previous_page, self.next_page, self.last_page):
            button.pack(side="left", padx=(0, 5))
        jump = ttk.Frame(nav)
        jump.pack(fill="x", pady=(4, 0))
        ttk.Label(jump, textvariable=label("地址或偏移（HEX）"), style="Caption.TLabel").pack(side="left", padx=(0, 5))
        self.jump_field = ttk.Entry(jump, textvariable=self.jump_address, width=12)
        self.jump_field.pack(side="left")
        self.jump_field.bind("<Return>", self._jump)
        self.jump_button = ttk.Button(jump, textvariable=label("定位"), width=-1, command=self._jump)
        self.jump_button.pack(side="left", padx=(5, 0))
        preview_info = ttk.Label(preview_area, textvariable=self.preview_label, style="Caption.TLabel", width=1)
        preview_info.pack(fill="x", pady=(0, 3))
        preview_info.bind("<Configure>", self._wrap_caption)
        preview = ttk.Frame(preview_area, style="Console.TFrame", padding=7)
        preview.pack(fill="both", expand=True)
        preview.columnconfigure(0, weight=1)
        preview.rowconfigure(0, weight=1)
        self.preview = tk.Text(preview, wrap="none", height=2, width=36, state="disabled",
                               font=("Consolas", 10), borderwidth=0, highlightthickness=0)
        scroll = ttk.Scrollbar(preview, orient="vertical", command=self.preview.yview)
        horizontal = ttk.Scrollbar(preview, orient="horizontal", command=self.preview.xview)
        self.preview.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
        self.preview.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.bar = DownloadBar(card)
        self.bar.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(0, 7))
        card.rowconfigure(7, minsize=self.bar.winfo_reqheight() + 7)
        self.bar.grid_remove()
        status = ttk.Label(card, textvariable=self.status, style="Caption.TLabel", width=1, wraplength=480)
        status.grid(row=8, column=0, columnspan=2, sticky="ew")
        status.bind("<Configure>", self._wrap_caption)
        self.write_button = ttk.Button(card, textvariable=label("确认下载…"), style="Primary.TButton",
                                       state="disabled", command=self._confirm)
        self.write_button.grid(row=8, column=2, padx=(8, 0), sticky="ew")
        self._address_trace = self.address.trace_add("write", lambda *_: self._show_preview())
        self.apply_theme(palette)
        self._show_preview()
        self.update_idletasks()
        width, height = self._fit_size()
        self.geometry(f"{max(890, width)}x{max(670, height)}")
        if root.state() != "withdrawn":
            self.deiconify()
            style_native_frame(self, palette, dark=palette is DARK)

    def _fit_size(self):
        self._size_task = None
        size = max(660, self.winfo_reqwidth()), max(540, self.winfo_reqheight())
        self.minsize(*size)
        return size

    def refresh_language(self):
        self.title(f'{self.locale("固件下载器")} - {APP_NAME}')
        self._show_preview(preserve_position=True)
        if self._size_task is None:
            self._size_task = self.after_idle(self._fit_size)

    def _kind(self):
        return next(key for key, label in BACKENDS.items() if label == self.backend.get())

    def destroy(self):
        if self._size_task is not None:
            self.after_cancel(self._size_task)
            self._size_task = None
        if self._address_trace is not None:
            self.address.trace_remove("write", self._address_trace)
            self._address_trace = None
        super().destroy()

    @staticmethod
    def _wrap_caption(event):
        length = max(80, event.width - 4)
        if length != int(event.widget.cget("wraplength") or 0):
            event.widget.configure(wraplength=length)

    def _close(self):
        if self.busy:
            self.status.set("下载尚未结束，不能关闭下载窗口。")
            return
        self.destroy()

    def apply_theme(self, p):
        self.configure(background=p.canvas)
        self.preview.configure(background=p.console, foreground=p.console_ink,
                               selectbackground=p.selection, selectforeground=p.ink)
        if self.state() != "withdrawn":
            style_native_frame(self, p, dark=p is DARK)

    def _enable(self):
        enabled = not self.busy and not self.reading
        for field in (self.choose_target, self.probe_field, self.choose_image, self.catalog_button):
            field.configure(state="normal" if enabled else "disabled")
        self.choose_backend.configure(state="readonly" if enabled else "disabled")
        self.write_button.configure(state="normal" if enabled and self.image is not None else "disabled")
        self.address_field.configure(state="normal" if enabled and self.image is not None
                                     and self.image.kind == "bin" else "disabled")

    def _read_error(self, message):
        if self.winfo_exists():
            self.reading = False
            self.status.set(message)
            self._enable()

    def _backend_changed(self, _event=None):
        self.target.set("")
        self.choose_target.configure(values=JLINK_TARGETS if self._kind() == "jlink" else ())

    def _read_catalog(self):
        self.reading = True
        self._enable()
        kind = self._kind()
        self.status.set("正在读取目标设备列表…")

        def loaded(values):
            if self.winfo_exists():
                self.reading = False
                self.choose_target.configure(values=values)
                self._enable()
                if kind == "jlink":
                    self.status.set("J-Link 提供 RT1180 常用目标，也可手动输入厂商标识。")
                else:
                    self.status.set("已读取 {count} 个设备选项，可在目标设备框输入或选择。", count=len(values))

        self.submit(lambda: devices(kind), loaded, self._read_error)

    def _choose_image(self):
        tr = self.locale
        path = filedialog.askopenfilename(parent=self, title=tr("选择固件镜像"),
                                          filetypes=tuple((tr(label), pattern) for label, pattern in IMAGE_FILE_TYPES))
        if not path:
            return
        self.image = None
        self.image_preview = None
        self.page = 0
        self.jump_address.set("")
        self.address.set("")
        self.file_label.set("正在读取镜像…")
        self.reading = True
        self._enable()

        def read():
            image = read_image(path)
            return image, ImagePreview(image)

        def loaded(result):
            if self.winfo_exists():
                self.image, self.image_preview = result
                self.file_label.set(self.image.name)
                self.reading = False
                self._enable()
                self._show_preview()
                self.status.set("已验证镜像结构。确认前不会连接目标。")

        def failed(message):
            if self.winfo_exists():
                self.file_label.set("没有有效镜像")
            self._read_error(message)

        self.submit(read, loaded, failed)

    def _base_address(self):
        if self.image.kind == "bin":
            try:
                return self.image.load_regions(self.address.get())[0].start, False
            except BridgeError:
                return 0, True
        return 0, False

    def _set_page(self, page):
        if self.image_preview is not None and 0 <= page < self.image_preview.page_count:
            self.page = page
            self._show_preview()

    def _jump(self, _event=None):
        if self.image_preview is not None:
            try:
                page = self.image_preview.page_at(hex_address(self.jump_address.get()), self._base_address()[0])
            except BridgeError as exc:
                self.status.set(str(exc))
            else:
                self._set_page(page)
        return "break"

    def _show_preview(self, *, preserve_position=False):
        image, preview = self.image, self.image_preview
        if preview is None:
            details = ""
            self.preview_label.set("选择镜像后可浏览全部加载数据。")
            forward = backward = "disabled"
        else:
            base, offsets_only = self._base_address()
            caption = self.locale("文件偏移（下载前须填有效地址）" if offsets_only else "加载地址")
            self.preview_label.set("{kind} · {size:,} B 数据 · 第 {page}/{pages} 页 · {caption}",
                                   kind=image.kind.upper(), size=preview.byte_count, page=self.page + 1,
                                   pages=preview.page_count, caption=caption)
            rows = []
            end = None
            for address, data in preview.rows(self.page, base):
                if end is not None and end < address:
                    rows.append(self.locale("          … 跳过 0x{start:08X} – 0x{end:08X}（镜像无数据）",
                                            start=end, end=address - 1))
                text = "".join(chr(byte) if 32 <= byte < 127 else "." for byte in data)
                rows.append(f"{address:08X}  {data.hex(' ').upper():47}  {text}")
                end = address + len(data)
            details = "\n".join(rows)
            backward = "normal" if self.page else "disabled"
            forward = "normal" if self.page + 1 < preview.page_count else "disabled"
        for button in (self.first_page, self.previous_page):
            button.configure(state=backward)
        for button in (self.next_page, self.last_page):
            button.configure(state=forward)
        for widget in (self.jump_field, self.jump_button):
            widget.configure(state="normal" if preview is not None else "disabled")
        x, y = (self.preview.xview()[0], self.preview.yview()[0]) if preserve_position else (0, 0)
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", details)
        if preserve_position:
            self.preview.xview_moveto(x)
        self.preview.yview_moveto(y)
        self.preview.configure(state="disabled")

    def _confirm(self):
        if self.busy or self.image is None:
            return
        try:
            job = FlashJob.create(self._kind(), self.target.get(), self.probe.get(), self.image, self.address.get())
        except BridgeError as exc:
            self.status.set(str(exc))
            return
        tr = self.locale
        summary = tr("后端：{tool}\n设备：{target}\n探针：{probe}\n镜像：{image}\n{ranges}\n\n",
                     tool=BACKENDS[job.kind], target=job.target, probe=job.probe or tr("唯一可用探针"),
                     image=job.image.name, ranges=describe_ranges(job.regions, 10, more=tr("另有 {count} 个加载区域")))
        if not messagebox.askyesno(tr("确认写入目标设备"),
                                  summary + tr("此操作会写入目标，并可能暂停或复位目标。继续下载？"), parent=self):
            return
        self.busy = True
        self.call_id = None
        self._enable()
        self.status.set("正在准备下载…")
        self.bar.show_progress(True)
        self.bar.grid()

        def done(code):
            self.busy = False
            self._enable()
            self.bar.show_progress(False)
            self.bar.grid_remove()
            self.status.set("下载完成（退出码 0）。" if code == 0 else "下载或记录未成功，请查看调用详情。")

        def failed(message):
            self.busy = False
            self._enable()
            self.bar.show_progress(False)
            self.bar.grid_remove()
            self.status.set(message)

        self.submit(lambda: download(self.hub, job, lambda key: self.post(self._record_call, key)), done, failed)

    def _record_call(self, key):
        self.call_id = key

    def update_calls(self, calls):
        if not self.busy or self.call_id is None:
            return
        call = next((item for item in calls if item["id"] == self.call_id), None)
        if call is None:
            return
        self.status.set(progress_text(call, self.locale))
        progress = call["progress"]
        if self.bar.show_progress(call["state"] in ("starting", "running"),
                                  progress["percent"] if progress is not None else None):
            self.bar.grid()
        else:
            self.bar.grid_remove()
