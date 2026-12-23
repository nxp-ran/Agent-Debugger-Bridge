import tkinter as tk
from weakref import WeakValueDictionary, proxy


_ENGLISH = {
    "AI 硬件调试桥 · 串口终端 · 固件下载 · 调试监控": "Serial, Flashing & Debug Tools for AI Agents",
    "全屏": "Full screen",
    "退出全屏": "Exit full screen",
    "无法进入全屏：{error}": "Could not enter full screen: {error}",
    "无法切换全屏：{error}": "Could not toggle full screen: {error}",
    "无法恢复窗口位置：{error}": "Could not restore the window position: {error}",
    "就绪": "Ready",
    "已打开 {count}": "Open: {count}",
    "本机 AI · 127.0.0.1:{port}": "AI bridge · 127.0.0.1:{port}",
    "探针与调用 · 每秒刷新": "Probes & jobs · 1 s refresh",
    "AI 控制 · {count} 个串口": "AI · {count} open",
    "等待 AI 打开串口": "Waiting for AI",
    "AI 管理串口，已有连接继续工作。": "AI controls serial ports. Existing connections stay open.",
    "手动管理串口，AI 只能读取数据。": "Manual control. AI can only read serial data.",
    "调试监控": "Debug monitor",
    "固件下载器": "Firmware flasher",
    "下载器": "Flasher",
    "独立调试": "Pop out",
    "停靠调试": "Dock monitor",
    "收起调试": "Hide monitor",
    "恢复调试": "Show monitor",
    "固件下载尚未结束，请等待下载器退出。": "Wait for firmware download to finish before exiting.",
    "串口连接": "Serial connections",
    "端口": "Port",
    "刷新串口": "Refresh",
    "打开端口": "Open port",
    "关闭所选": "Close selected",
    "波特率": "Baud",
    "数据位": "Bits",
    "校验": "Parity",
    "停止位": "Stop",
    "流控": "Flow",
    "设备": "Device",
    "串口参数": "Settings",
    "状态": "State",
    "实时终端": "Live terminal",
    "手动模式": "Manual",
    "AI 模式": "AI mode",
    "日志": "Logs",
    "日志  ▾": "Logs  ▾",
    "终端布局  ▾": "Layout  ▾",
    "清空显示": "Clear",
    "格式": "Format",
    "文本": "Text",
    "Enter 发送": "Enter to send",
    "发送": "Send",
    "编码": "Encoding",
    "行尾": "EOL",
    "发送目标：未选串口": "Send to: no port selected",
    "发送目标：{port}": "Send to: {port}",
    "显示时间戳": "Show timestamps",
    "显示 COM / RX / TX 前缀": "Show port / RX / TX prefixes",
    "文本显示主题": "Text theme",
    "代码高亮": "Syntax highlighting",
    "普通文本": "Plain text",
    "保存此终端日志…": "Save this terminal log…",
    "保存终端日志…": "Save terminal log…",
    "停止自动保存": "Stop logging to disk",
    "开启自动保存…": "Start logging to disk…",
    "这个终端没有可保存的日志。": "There is no log to save in this terminal.",
    "保存终端日志": "Save terminal log",
    "所有文件": "All files",
    "日志已保存：{path}": "Log saved: {path}",
    "日志 · 正在写完": "Logs · finishing",
    "选择自动保存目录": "Choose a log directory",
    "日志 · 保存中": "Logs · recording",
    "自动保存已开启：{path}": "Logging to: {path}",
    "正在刷新串口…": "Refreshing ports…",
    "枚举到 {count} 个系统串口。": "Found {count} system serial port(s).",
    "串口设置无效：{error}": "Invalid serial settings: {error}",
    "正在打开 {port}…": "Opening {port}…",
    "{port} 已打开。": "{port} opened.",
    "请在列表中选中一个已打开的串口。": "Select an open port in the list.",
    "{port} 已关闭。": "{port} closed.",
    "发送内容无效：{error}": "Invalid payload: {error}",
    "{port} 已发送 {count} 字节。": "{port}: sent {count} byte(s).",
    "打开": "Open",
    "关闭中": "Closing",
    "已关闭": "Closed",
    "错误": "Error",
    "未识别": "Unknown",
    "已连接的 USB 探针": "Connected USB probes",
    "类别": "Type",
    "下载进度": "Download progress",
    "暂无经本工具启动的下载": "No managed download yet",
    "调试调用记录": "Debug jobs",
    "命令": "Command",
    "耗时": "Time",
    "退出码": "Exit code",
    "查看详情": "Details",
    "请先选择一条调试调用记录。": "Select a debug job first.",
    "发现 {count} 个已识别的 USB 探针。": "Found {count} recognized USB probe(s).",
    "{error}（可查看详情）": "{error} (see details)",
    "{count} 条记录 · 双击查看命令、输出与结果": "{count} job(s) · Double-click for details",
    "通过 debug-run 或 probe-run 启动的调用会在这里显示。": "Jobs started with debug-run or probe-run appear here.",
    "启动中": "Starting",
    "运行中": "Running",
    "已退出": "Exited",
    "结果未知": "Unknown result",
    "启动失败": "Launch failed",
    "调试调用详情": "Debug job details",
    "{tool} · {state}{result} · PID {pid} · {seconds:.2f} 秒": "{tool} · {state}{result} · PID {pid} · {seconds:.2f} s",
    "[早期输出已超出缓存，略去 {count:,} 字符]\n": "[Earlier output truncated: {count:,} characters]\n",
    "等待工具输出…": "Waiting for tool output…",
    "工具没有报告输出。": "The tool did not report any output.",
    "开始时间：{time}": "Started: {time}",
    "启动错误：{error}": "Launch error: {error}",
    "工具输出（stdout / stderr）：\n{output}": "Tool output (stdout / stderr):\n{output}",
    "暂无串口数据": "No serial data yet",
    "[历史截断] 全部串口合计 {count} 条事件已超出缓存。\n": "[History gap] {count} older events across all ports are unavailable.\n",
    "没有停靠的终端，可从「终端布局」选择。": "No docked terminal. Choose one from Layout.",
    "全部串口": "All ports",
    "停靠回主窗口": "Dock to main window",
    "关闭独立显示（串口保持连接）": "Close view (keep port open)",
    "主窗口只显示此串口": "Show only this port in main window",
    "隐藏这个终端": "Hide this terminal",
    "加入主窗口分屏": "Add to split view",
    "弹出为独立窗口": "Pop out terminal",
    "自动显示各串口终端": "Show open ports automatically",
    "全部串口汇总": "Combine all ports",
    "左右分屏": "Side by side",
    "上下分屏": "Stacked",
    "清屏（此终端）": "Clear this terminal",
    "重置终端显示（不复位设备）": "Reset display (not the device)",
    "下载完成": "Download complete",
    "下载失败（退出码 {code}）": "Download failed (exit code {code})",
    "{result} · {seconds:.2f} 秒": "{result} · {seconds:.2f} s",
    "准备下载": "Preparing download",
    "{phase} · 工具未报告百分比": "{phase} · No percentage reported",
    "下载": "Download",
    "擦除": "Erase",
    "写入": "Program",
    "校验": "Verify",
    "未选择镜像": "No image selected",
    "选择后端、目标和镜像；确认前不会连接目标。": "Choose a tool, target and image. No connection is made before confirmation.",
    "下载后端": "Tool",
    "目标设备": "Target",
    "读取设备列表": "List devices",
    "探针 ID": "Probe ID",
    "多个探针时必填": "Required for multiple probes",
    "BIN/RAW 地址（HEX）": "BIN/RAW hex address",
    "例如 0x28000000": "e.g. 0x28000000",
    "镜像": "Image",
    "选择文件…": "Choose file…",
    "首页": "First",
    "上一页": "Previous",
    "下一页": "Next",
    "末页": "Last",
    "地址或偏移（HEX）": "Address or offset (hex)",
    "定位": "Go",
    "确认下载…": "Confirm download…",
    "下载尚未结束，不能关闭下载窗口。": "The download must finish before this window can close.",
    "正在读取目标设备列表…": "Reading target list…",
    "J-Link 提供 RT1180 常用目标，也可手动输入厂商标识。": "Common RT1180 targets are listed. You can also enter a vendor device ID.",
    "已读取 {count} 个设备选项，可在目标设备框输入或选择。": "Found {count} targets. Select one or type a target ID.",
    "选择固件镜像": "Choose a firmware image",
    "支持的镜像": "Supported images",
    "正在读取镜像…": "Reading image…",
    "已验证镜像结构。确认前不会连接目标。": "Image structure validated. No target is connected until you confirm.",
    "没有有效镜像": "No valid image",
    "选择镜像后可浏览全部加载数据。": "Choose an image to browse all load data.",
    "文件偏移（下载前须填有效地址）": "File offsets (enter a load address before downloading)",
    "加载地址": "Load addresses",
    "{kind} · {size:,} B 数据 · 第 {page}/{pages} 页 · {caption}": "{kind} · {size:,} B · Page {page}/{pages} · {caption}",
    "          … 跳过 0x{start:08X} – 0x{end:08X}（镜像无数据）": "          … No image data at 0x{start:08X} – 0x{end:08X}",
    "确认写入目标设备": "Confirm target programming",
    "后端：{tool}\n设备：{target}\n探针：{probe}\n镜像：{image}\n{ranges}\n\n": "Tool: {tool}\nTarget: {target}\nProbe: {probe}\nImage: {image}\n{ranges}\n\n",
    "唯一可用探针": "Only available probe",
    "另有 {count} 个加载区域": "{count} additional region(s)",
    "此操作会写入目标，并可能暂停或复位目标。继续下载？": "This writes to the target, and may halt or reset it. Continue?",
    "正在准备下载…": "Preparing download…",
    "下载完成（退出码 0）。": "Download complete (exit code 0).",
    "下载或记录未成功，请查看调用详情。": "Download or reporting failed. See job details.",
}


class LocalizedText(tk.StringVar):
    def __init__(self, locale, source="", **values):
        self.locale = proxy(locale)
        self.source, self.values = source, values
        super().__init__(master=locale.root, value=locale(source, **values))

    def set(self, value, **values):
        self.source, self.values = value, values
        self.translate()

    def translate(self):
        text = self.locale(self.source, **self.values)
        if text != self.get():
            super().set(text)


class UiLocale:
    def __init__(self, root):
        self.root = root
        self.language = "zh"
        self.labels = {}
        self.variables = WeakValueDictionary()

    def __call__(self, source, **values):
        text = _ENGLISH.get(source, source) if self.language == "en" else source
        return text.format(**values) if values else text

    def label(self, source):
        if source not in self.labels:
            self.labels[source] = self.var(source)
        return self.labels[source]

    def var(self, source="", **values):
        variable = LocalizedText(self, source, **values)
        self.variables[str(variable)] = variable
        return variable

    def switch(self):
        self.language = "en" if self.language == "zh" else "zh"
        for variable in tuple(self.variables.values()):
            variable.translate()
