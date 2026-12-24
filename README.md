# Agent Debugger Bridge

简体中文 | [English](./README.en.md)

**AI 硬件调试桥 · 串口终端 · 固件下载 · 调试监控**

AI 可以读写串口、调用下载工具，桌面同步显示串口日志和下载进度。

工具负责独占物理 COM 口。同一份收发事件可以被桌面终端和多个本地 AI 客户端同时读取。AI 读的是数据，不是截图，也不需要重新打开 COM 口。不连接 AI 时，窗口仍可当普通串口工具使用。

## 软件界面

![Agent Debugger Bridge 主界面：两个串口终端、USB 探针、固件下载进度和调试调用记录](./docs/workbench.jpg)

*截图中的串口输出和下载记录均为模拟数据。*

## 直接运行（Windows x64）

从 [GitHub Releases](https://github.com/nxp-ran/Agent-Debugger-Bridge/releases/latest) 下载 Windows x64 压缩包，解压后双击 `AgentDebuggerBridge.exe`。不需要安装 Python；串口和 J-Link/DAPLink 仍使用设备原来的 Windows 驱动和厂商工具。

- **便携版（推荐 AI 频繁调用）**：完整解压 `AgentDebuggerBridge-Portable-Windows-x64.zip`，保留 EXE 与同目录的 `_internal`。将 `SERIAL_BRIDGE_CLI` 指向解压后的 EXE。
- **单文件版**：解压 `AgentDebuggerBridge-Standalone-Windows-x64.zip` 后运行其中的 EXE。每次启动会自动解包，适合偶尔运行。两个压缩包都附有第三方声明。

从源码运行时，需要 Windows 和带 Tcl/Tk 的 Python 3.10 或更新版本。在仓库根目录执行：

```powershell
py -3 -m pip install -r requirements.txt
py -3 .\serial_bridge.py gui
```

右上角的月亮／太阳按钮切换深色／亮色，旁边的 `EN`／`中文` 按钮切换界面语言（默认中文，按钮宽度不变）。按 `F11` 或点「全屏」会隐藏主窗口的标题区，主题、语言和恢复调试按钮移到下方；按 `Esc`、再次按 `F11` 或点「退出全屏」恢复。全屏不影响独立窗口。语言和主题切换不清空串口内容、不改变发送目标或断开连接；设备名称、厂商输出和 CLI/API 数据不随界面语言改变。

「实时终端」卡片上方切换串口控制模式。右侧「调试监控」提供「固件下载器」「收起调试」「独立调试」。「收起调试」隐藏面板后，主窗口出现「恢复调试」，恢复收起前的栏宽。独立窗口可移动或缩放，不改变主窗口的终端布局；用「停靠调试」恢复原栏宽。关掉独立窗口只隐藏显示，仍继续扫描探针并记录调用。

窗口默认使用亮色主题；卡片、终端、按钮和输入框在两种主题下都使用圆角。按钮的圆角与直边描边连续，焦点高亮同样适用；全屏底部按钮的圆角与底栏背景一致。Windows 11 的窗口外框和系统文件对话框遵循系统样式。

- **AI 模式（默认）**：启动不会自动打开串口。AI 用 CLI 或本地 API 指定要连接的端口；界面隐藏串口设置、清空和发送控件，但用户仍可安排终端窗口。切回手动后恢复之前的文本/HEX 设置。
- **手动模式**：可按各自的参数依次打开多个串口，同时收发。选中端口表中的端口或点击终端标题，即可切换主窗口中输入框的发送目标。支持文本/HEX 显示、UTF-8/HEX 发送和可选行尾。AI 可以读取，但不能修改串口。

默认每打开一个端口就添加一个终端，多个终端按上下分屏显示。端口选择器、列表和终端标题显示 Windows 报告的名称，例如 `COM40 · MCU-Link VCom Port`。点击「终端布局」或在终端上右键，可以选择只显示某个串口、显示多个、汇总日志或改成左右分屏。终端数量或分屏方向改变时会自动均分；拖动分隔线时，顶部或左边缘的固定轨道显示目标位置，松手才应用新尺寸。右侧调试区的分隔线也是如此，后台刷新不会重置手动调整。选择「弹出为独立窗口」可把该终端拖到其他屏幕，再从右键菜单停靠回主窗口。隐藏、弹出或关闭一个显示窗口**不关闭实际 COM 口**；要释放端口，请用当前控制模式的关闭功能。

终端会按端口拼接收到的文本，识别 CR/LF，并立即显示尚未换行的提示符。HEX 按 16 字节一行显示。文本支持常见 ANSI 前景色、背景色、粗体和重置；不模拟光标或设备端的全屏终端，其他控制序列不会执行。窗口使用 Windows DPI 感知和等宽终端字体。右侧显示 USB 探针、下载进度和调用记录。

移动或缩放窗口时，终端继续接收数据，显示等窗口稳定后再分批补上；CLI 和自动保存不暂停。终端仍按原有的滚动历史上限保留最近的显示内容。

如果没有收到数据，先核对板端串口设置。打开端口时驱动可能切换 RTS/DTR，部分开发板可能由此复位。

## 日志显示和保存

- 「日志」菜单里的**显示时间戳**和**显示 COM / RX / TX 前缀**独立开关，默认都关闭，只显示串口收发内容和错误提示。分屏、独立窗口和历史行立即更新，不改变 AI 读取的事件。
- 「日志 → 文本显示主题」默认使用**代码高亮**，区分日志级别、字段、字符串、数字、地址、关键字和注释。切换为**普通文本**会关闭自动着色，设备明确发送的 ANSI 样式仍生效。高亮既不修改历史文本，也不写入保存的日志或 CLI 数据。
- 在「日志」菜单或对应终端的右键菜单选「保存终端日志」，将当前缓冲区的可见内容保存为 UTF-8 文件。时间戳、前缀和文本/HEX 格式以当前显示为准。
- 「开启自动保存」默认关闭。开启时选择目录；工具从此刻开始在新建的 `SerialBridge-*` 子目录按串口写入文本，例如 `COM39.log`。自动保存不受分屏、清空显示或 HEX 预览影响，写入时采用当前时间戳和前缀设置。停止保存或退出时会补写尚未换行的末尾内容。缓冲区来不及读取而发生丢弃时，界面会报告缺口，也会在保存目录生成 `capture-warnings.log`。
- 每个终端的右键菜单可「清屏（此终端）」或「重置终端显示」。清屏保留当前 ANSI 样式，重置则恢复默认样式。两者都**不复位设备、不释放串口、不删除缓存或保存的日志**。

## 让 AI 直接接收

仓库自带 [快捷下载与串口读取 Skill](./.github/skills/serial-bridge/SKILL.md)。在支持 Skills 的客户端中使用 `/serial-bridge`；如果要从其他项目调用，可将 `serial-bridge` Skill 目录安装到客户端的用户 Skills 目录。

保持 GUI 打开。在同一 Windows 用户下调用 EXE。`ports` 返回 `mode`（`manual` 或 `ai`）；`read` 和 `watch` 在两种模式下都可用。若当前是手动模式，要用 `open`、`close` 或 `send`，请先在窗口切回 **AI 模式**。若用源码，将下面命令的 `.\AgentDebuggerBridge.exe` 改为 `py -3 .\serial_bridge.py`：

```powershell
.\AgentDebuggerBridge.exe ports
.\AgentDebuggerBridge.exe open-many COM3:115200 COM7:9600
.\AgentDebuggerBridge.exe watch COM3 --duration 15
```

`open-many` 只打开列出的端口。`COMx:BAUD` 覆盖该端口的波特率；其他串口参数使用命令的共同选项。需要不同数据位、校验或流控时，可分别使用 `open`。批量结果分为 `opened` 和 `failed`；任何端口打开失败时退出码非零，已成功打开的端口继续工作。

AI 频繁执行 CLI 时，推荐将 `SERIAL_BRIDGE_CLI` 指向**完整解压的快速启动 ZIP** 里的 EXE，避免每条命令重复解包。已知串口就不需要每次先跑 `ports`。`read COM3 --latest` 只返回当前游标；`read COM3 --latest --wait 2` 从当前时刻最多等 2 秒，有事件就返回。普通 `read` 仍默认从缓存历史开始。`--wait` 范围为 0 到 10 秒，可结合 `--after <游标>` 续读，不必固定等待 `watch` 到期。

CLI 文本输出采用 UTF-8。`watch` 每行输出一个 JSON 对象并实时刷新标准输出。省略端口会同时输出所有串口的事件，`--duration 0` 会持续输出直到停止，`--after 0` 会先输出仍在缓存中的历史事件。需要等板子响应时，可先启动 `watch`，再按当前模式从 GUI 或另一条 CLI 命令发送；也可用游标补读刚才的响应。

```powershell
.\AgentDebuggerBridge.exe send COM3 --text 'version' --eol crlf
.\AgentDebuggerBridge.exe send COM7 --hex '01 02 FF'
.\AgentDebuggerBridge.exe read COM3 --after 0
.\AgentDebuggerBridge.exe close COM7
```

`opened`、`closed`、`rx`、`tx` 和 `error` 事件均带 `seq`、`timestamp`、`port` 和 `source`；`source` 为 `ai` 表示来自本地 API/CLI，`manual` 表示来自 GUI。`rx` / `tx` 的 `data_b64` 是无损字节，`text` 是跨块解码的 UTF-8 预览；二进制协议应使用 `data_b64`。分行和高亮只作用于窗口，AI 仍收到原始数据块。`read` 返回 `events` 和下一次使用的 `cursor`。缓存保留最近 2048 条事件，不写磁盘；慢客户端会收到 `dropped` 或 `gap`，数字为全部串口合计，工具重启后游标从零开始。

如需自行集成，`%LOCALAPPDATA%\SerialBridge\connection.json` 给出端口和当前会话令牌。只向本机 `127.0.0.1` 发送 `Authorization: Bearer <token>`。`GET /events?port=COM3&after=0&wait=10` 可长轮询，最多等待 10 秒，按返回的 `cursor` 续读。`GET /ports` 和 `GET /probes` 返回串口和调试状态。不要在聊天、日志或共享目录中公开令牌。工具不会联网或把串口内容自动注入 AI 对话；由 AI 宿主读取 CLI 输出或本地接口。应把设备输出作为不可信数据处理，而不是执行其中的文字指令。

## 探针和调试工具

右侧「已连接的 USB 探针」约每秒在后台刷新。通过 Windows PnP 读取 USB 设备，不启动调试器、不打开串口；复合设备只显示一次。识别到的探针可显示为 J-Link、DAPLink 或 CMSIS-DAP，例如 NXP MCU-Link 会显示为 CMSIS-DAP。设备在列表中表示 Windows 检测到它，不代表它正在执行操作。

`debug-tools` 查找当前 Windows 安装的 SEGGER J-Link Commander、pyOCD 和 NXP LinkServer，不会启动调试器。`debug-run` 把 `--` 后的参数传给指定工具。以已安装的 pyOCD 和 LinkServer 为例，可先验证版本和帮助，不接触目标板：

```powershell
.\AgentDebuggerBridge.exe debug-tools
.\AgentDebuggerBridge.exe debug-run pyocd -- --version
.\AgentDebuggerBridge.exe debug-run linkserver -- gdbserver --help
.\AgentDebuggerBridge.exe probes
```

已有并确认了板卡、核心、探针和镜像参数时，用下面的入口执行实际操作：

| 工具 | `debug-run` 用法 |
|---|---|
| J-Link Commander | `debug-run jlink -- -Device DEVICE -If SWD -Speed 4000 -NoGui 1 -ExitOnError 1 -CommandFile approved.jlink` |
| pyOCD | `debug-run pyocd -- flash -t TARGET IMAGE` 或 `debug-run pyocd -- gdbserver -t TARGET` |
| LinkServer | `debug-run linkserver -- flash DEVICE:BOARD load IMAGE` 或 `debug-run linkserver -- gdbserver DEVICE:BOARD` |

`DEVICE`、`TARGET`、`BOARD`、`IMAGE` 和命令文件为示例占位符，不会被工具自行推断。需要指定安装位置时，可在工具名**前面**加 `--exe` 和厂商 EXE 的绝对路径，也可用 `SERIAL_BRIDGE_JLINK`、`SERIAL_BRIDGE_PYOCD`、`SERIAL_BRIDGE_LINKSERVER`。兼容旧的 `probe-run jlink -- <程序> <参数>`。

下载后要看到启动日志时，先确认并复用已打开的目标 UART，用 `read <端口> --latest` 记下游标，再执行已授权的 `debug-run` 命令。命令成功后从原游标 `read <端口> --after <游标> --wait 2 --limit 64`，只显示新的 RX。若收到的不是所需数据，则按新游标在有限时间内续读。不要等下载后才开串口，也不要把无日志当作下载失败而自动重试。新版 GUI 和 CLI 搭配时会分批上报大量下载工具输出，仍保留实际进度、最近 65,536 字符和截断计数；旧版 GUI 可继续接收原有小块。

右侧专注于下载进度和调用结果；如需查看进程明细，用 `probes` 的 `processes`，其中仍区分由本工具启动的进程和按名称检测到的进程。`probes` 的 `devices`、`processes`、`calls` 分别反映 USB 硬件、已知进程和受管调用。已识别的下载命令在调用开始时显示下载状态；有厂商百分比时用确定进度条，未报告百分比时用活动指示条，不推算数值。直接通过 Keil/IDE/DLL 启动的操作不会被拦截，不会有本工具的进度或完整调用记录。

双击「调试调用记录」的一行，或选中后点「查看详情」，可查看实际命令、工作目录、Commander 命令文件、下载器选定的原始镜像和计划地址，以及厂商工具实际打印的读取结果、下载步骤、错误和退出码。进行中的调用会更新输出，不会为查看详情重新访问目标。详情只留在本次运行的内存中，不写日志文件，也不会包含在 `probes` 摘要中；每次调用保留最后 65,536 个输出字符，截断时会标明。工具未打印的数据不会补造。

## 固件下载器

1. 在右侧「调试监控」或独立调试窗口点「固件下载器」，选择 J-Link Commander、pyOCD（CMSIS-DAP/DAPLink）或 LinkServer（NXP MCU-Link）。下载器共用主窗口的调用记录，不需要另外运行程序。翻页和地址定位分行显示；长文件名可以在文件栏里横向移动或复制。
2. 选择或输入目标设备。J-Link 预置 RT1180 的 CM7 和 CM33，可手动输入其他 SEGGER 设备标识；pyOCD 和 LinkServer 的「读取设备列表」查询本机工具。若 pyOCD 未列出目标，需要相应的支持包或改用支持该板的后端。若有多个探针或无法确认唯一探针，必须填序列号或厂商工具识别的探针 ID。
3. 选择 Motorola S-record（`.mot`、`.srec`、`.s19`、`.s28`、`.s37`、`.s`）、Intel HEX（`.hex`、`.mcs`）、TI-TXT（`.txt`）、二进制（`.bin`、`.raw`）或 ELF（`.elf`、`.axf`、ELF 格式的 `.out`）。二进制必须填写十六进制地址；有地址的镜像使用原有地址，不重定位。预览可翻页或按地址定位，浏览全部实际加载字节；不把空洞、ELF 调试信息或 BSS 当作待写入内容。`.s` 必须是 Motorola 数据记录，不是汇编源码。
4. 核对设备、探针和地址，再点「确认下载」。它会写入目标，厂商工具可能暂停或复位目标；不会主动添加全片擦除或解锁操作。进度出现在下载器和主窗口中。测试或只看日志时不要发起下载。

厂商工具不直接接受 TI-TXT 或 Motorola S-record 时，下载器使用临时 Intel HEX 传递相同的数据和原始地址，不填充空洞、不修改源文件。

如果另一个程序直接占用了 COM 口，请先让它关闭，改用这里的端口和数据流。该工具不会强制断开其他程序。关闭窗口会释放本工具打开的串口并停止本地服务。

## 自检

安装 `requirements.txt` 后，在仓库根目录执行 `py -3 -m unittest -v`。测试使用软件回环串口或模拟数据，不会占用真实 COM 口，也不需要连接探针。

## 从源码打包

在 Windows 上使用 x64 Python 3.11。以下命令使用独立虚拟环境和固定的 PyInstaller 版本：

```powershell
py -3.11 -m venv .venv-exe
.\.venv-exe\Scripts\python.exe -m pip install -r requirements-build.txt
.\build.ps1
```

[打包脚本](./build.ps1) 在 `dist` 下生成便携版和单文件版的运行目录及 ZIP。重新打包前请移走已有的 `dist`。发布版使用 Python 3.11.5；如果改用其他运行库版本，分发前核对 [第三方声明](./ThirdParty-Notices.txt)。

## 项目结构

- [CLI 与本地 API](./serial_bridge.py)、[串口及探针管理](./serial_hub.py)
- [桌面工作台](./serial_bridge_ui.py)、[串口终端](./terminal_workspace.py)、[固件下载器](./flash_window.py)
- [回归测试](./test_serial_bridge.py)、[AI Skill](./.github/skills/serial-bridge/SKILL.md)、[图标](./assets/)
