import base64
import codecs
import ctypes
import re
import threading
import time
import uuid
from collections import deque
from ctypes import wintypes
from dataclasses import asdict, dataclass
from datetime import datetime
from itertools import islice

import serial
from serial.tools import list_ports

from usb_probes import windows_usb_probes


APP_NAME = "Agent Debugger Bridge"
MAX_FRAME = 4096
EOLS = {"none": b"", "cr": b"\r", "lf": b"\n", "crlf": b"\r\n"}


class BridgeError(ValueError):
    pass


def port_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"COM[1-9][0-9]{0,5}", value, re.I):
        raise BridgeError("串口名称必须形如 COM3。")
    return value.upper()


def timestamp():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class Settings:
    baud: int = 115200
    bits: int = 8
    parity: str = "N"
    stop: float = 1
    flow: str = "none"

    def __post_init__(self):
        if type(self.baud) is not int or not 1 <= self.baud <= 0x7FFFFFFF:
            raise BridgeError("波特率必须是有效的正整数。")
        if type(self.bits) is not int or self.bits not in (5, 6, 7, 8):
            raise BridgeError("数据位必须为 5、6、7 或 8。")
        if self.parity not in ("N", "E", "O", "M", "S"):
            raise BridgeError("校验位必须为 N、E、O、M 或 S。")
        if type(self.stop) not in (int, float) or self.stop not in (1, 1.5, 2):
            raise BridgeError("停止位必须为 1、1.5 或 2。")
        if self.flow not in ("none", "xonxoff", "rtscts"):
            raise BridgeError("流控必须为 none、xonxoff 或 rtscts。")


class Journal:
    def __init__(self, capacity=2048):
        self._events = deque(maxlen=capacity)
        self._cursor = 0
        self._changed = threading.Condition()

    def add(self, port, kind, source, **details):
        with self._changed:
            self._cursor += 1
            self._events.append(
                dict(seq=self._cursor, timestamp=timestamp(), port=port,
                     type=kind, source=source, **details)
            )
            self._changed.notify_all()

    def read(self, after=None, port=None, wait=0, limit=200):
        deadline = time.monotonic() + wait
        with self._changed:
            cursor = self._cursor if after is None else after
            if cursor < 0 or cursor > self._cursor:
                raise BridgeError("游标无效；工具重启后请从 --after 0 重新读取。")
            while True:
                oldest = self._events[0]["seq"] if self._events else self._cursor + 1
                dropped = max(0, oldest - 1 - cursor)
                cursor += dropped
                events = []
                if cursor < self._cursor:
                    # The journal's sequence numbers are contiguous, even after truncation.
                    for event in islice(self._events, cursor - oldest + 1, None):
                        cursor = event["seq"]
                        if port is None or event["port"] == port:
                            events.append(event)
                            if len(events) == limit:
                                break
                remaining = deadline - time.monotonic()
                if events or dropped or remaining <= 0:
                    return dict(cursor=cursor, dropped=dropped, events=events)
                self._changed.wait(remaining)


def available_ports():
    try:
        return [
            dict(port=info.device, description=info.description)
            for info in sorted(list_ports.comports())
        ]
    except OSError as exc:
        raise BridgeError(f"枚举串口失败：{exc}") from exc


class PortSession:
    def __init__(self, port, settings, connection, journal, source):
        self.port = port
        self.settings = settings
        self.connection = connection
        self.journal = journal
        self.state = "open"
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._close_source = source
        self._decoder = {
            kind: codecs.getincrementaldecoder("utf-8")(errors="replace")
            for kind in ("rx", "tx")
        }
        self.thread = threading.Thread(target=self._receive, daemon=True, name=f"Serial-{port}")
        self.journal.add(port, "opened", source, settings=asdict(settings))
        self.thread.start()

    def _record_data(self, kind, data, source):
        self.journal.add(
            self.port, kind, source, size=len(data),
            data_b64=base64.b64encode(data).decode("ascii"),
            text=self._decoder[kind].decode(data),
        )

    def _fail(self, message):
        self.state = "error"
        self._stop.set()
        self.journal.add(self.port, "error", "serial", message=message)

    def _receive(self):
        try:
            while not self._stop.is_set():
                count = min(self.connection.in_waiting or 1, MAX_FRAME)
                data = self.connection.read(count)
                if data:
                    self._record_data("rx", data, "serial")
        except OSError as exc:
            self._stop.set()
            with self._lock:
                if self.state == "open":
                    self._fail(f"读取失败：{exc}")
        finally:
            with self._lock:
                try:
                    self.connection.close()
                except OSError as exc:
                    self._fail(f"关闭失败：{exc}")
                if self.state != "error":
                    self.state = "closed"
                    self.journal.add(self.port, "closed", self._close_source)

    def send(self, data, source):
        with self._lock:
            if self._stop.is_set():
                raise BridgeError(f"{self.port} 已关闭或正在关闭。")
            try:
                written = self.connection.write(data)
            except serial.SerialTimeoutException as exc:
                message = f"发送超时，可能已发送部分数据，请勿自动重试：{exc}"
                self.journal.add(self.port, "error", source, message=message)
                raise BridgeError(message) from exc
            except OSError as exc:
                self._fail(f"发送失败：{exc}")
                raise BridgeError(f"{self.port} 发送失败：{exc}") from exc
            if written:
                self._record_data("tx", data[:written], source)
            if written != len(data):
                message = f"仅确认发送 {written}/{len(data)} 字节。"
                self.journal.add(self.port, "error", source, message=message)
                raise BridgeError(message)
            return written

    def request_close(self, source):
        with self._lock:
            if not self._stop.is_set():
                self.state = "closing"
                self._close_source = source
                self._stop.set()

    def wait_closed(self):
        self.thread.join(timeout=3)
        if self.thread.is_alive():
            message = f"{self.port} 关闭超时；串口尚未释放。"
            self.journal.add(self.port, "error", "serial", message=message)
            raise BridgeError(message)


class SerialHub:
    def __init__(self, serial_factory=serial.Serial):
        self.journal = Journal()
        self.probes = ProbeBook()
        self._serial_factory = serial_factory
        self._sessions = {}
        self._opening: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._stopping = False
        self._mode = "ai"

    @property
    def mode(self):
        with self._lock:
            return self._mode

    def set_mode(self, mode):
        if mode not in ("manual", "ai"):
            raise BridgeError("串口模式必须为 manual 或 ai。")
        with self._lock:
            self._mode = mode

    def _check_operator(self, source):
        if self._stopping:
            raise BridgeError("工具正在退出。")
        if source != self._mode:
            if self._mode == "manual":
                raise BridgeError("手动模式下 AI 只能读取串口。请在窗口切换到 AI 模式后再操作。")
            raise BridgeError("AI 模式下由 AI 操作串口。请切换到手动模式后再使用界面收发。")

    def open(self, port, settings, source):
        port = port_name(port)
        with self._lock:
            self._check_operator(source)
            if port in self._opening:
                raise BridgeError(f"{port} 正在打开。")
            previous = self._sessions.get(port)
            if previous and previous.thread.is_alive():
                raise BridgeError(f"{port} 已打开或正在关闭。")
            done = self._opening[port] = threading.Event()
        try:
            # A device driver can block here; status and other ports must stay responsive.
            try:
                connection = self._serial_factory(
                    port=port, baudrate=settings.baud, bytesize=settings.bits,
                    parity=settings.parity, stopbits=settings.stop, timeout=0.1,
                    write_timeout=1, xonxoff=settings.flow == "xonxoff",
                    rtscts=settings.flow == "rtscts",
                )
            except (OSError, ValueError) as exc:
                message = f"打开 {port} 失败：{exc}"
                self.journal.add(port, "error", source, message=message)
                raise BridgeError(message) from exc
            with self._lock:
                if not self._stopping:
                    self._sessions[port] = PortSession(port, settings, connection, self.journal, source)
                    return dict(port=port, settings=asdict(settings))
            try:
                connection.close()
            except OSError as exc:
                message = f"退出时无法关闭 {port}：{exc}"
                self.journal.add(port, "error", "shutdown", message=message)
                raise BridgeError(message) from exc
            raise BridgeError("工具正在退出。")
        finally:
            with self._lock:
                self._opening.pop(port)
                done.set()

    def _get_session(self, port, source):
        port = port_name(port)
        with self._lock:
            self._check_operator(source)
            if port in self._opening:
                raise BridgeError(f"{port} 正在打开，请稍后操作。")
            session = self._sessions.get(port)
        if session is None or not session.thread.is_alive():
            raise BridgeError(f"{port} 未打开。")
        return session

    def close(self, port, source):
        session = self._get_session(port, source)
        session.request_close(source)
        session.wait_closed()
        if session.state == "error":
            raise BridgeError(f"{session.port} 因 I/O 错误关闭；详情见事件日志。")

    def send(self, port, data, source):
        if not 1 <= len(data) <= MAX_FRAME:
            raise BridgeError(f"单次发送的大小必须为 1 到 {MAX_FRAME} 字节。")
        return self._get_session(port, source).send(data, source)

    def connections(self):
        with self._lock:
            sessions = sorted(self._sessions.values(), key=lambda session: int(session.port[3:]))
        return [
            dict(port=session.port, state=session.state, settings=asdict(session.settings))
            for session in sessions
        ]

    def shutdown(self):
        with self._lock:
            self._stopping = True
            sessions = list(self._sessions.values())
            pending = list(self._opening.items())
        for session in sessions:
            session.request_close("shutdown")
        failures = []
        for session in sessions:
            try:
                session.wait_closed()
            except BridgeError as exc:
                failures.append(str(exc))
        deadline = time.monotonic() + 3
        for port, done in pending:
            if not done.wait(timeout=max(0, deadline - time.monotonic())):
                failures.append(f"{port} 的打开操作尚未完成，等待释放超时。")
        if failures:
            raise BridgeError("；".join(failures))


class ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def windows_processes():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    snapshot.restype = wintypes.HANDLE
    first, following = kernel.Process32FirstW, kernel.Process32NextW
    for read in (first, following):
        read.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
        read.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = snapshot(0x00000002, 0)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = ProcessEntry(dwSize=ctypes.sizeof(ProcessEntry))
        result = {}
        read = first
        while read(handle, ctypes.byref(entry)):
            result[entry.th32ProcessID] = entry.szExeFile
            read = following
        error = ctypes.get_last_error()
        if error != 18:
            raise ctypes.WinError(error)
        return result
    finally:
        kernel.CloseHandle(handle)


PROBE_KINDS = {"jlink": "J-Link", "daplink": "DAPLink", "pyocd": "pyOCD", "linkserver": "LinkServer"}
PROBE_CONTEXT_CHARS = 2400
PROBE_OUTPUT_CHUNK = 2048
PROBE_OUTPUT_BATCH = 32 * 1024
_PROBE_OUTPUT_CHARS = 64 * 1024
PROBE_IMAGES = {
    # A bare jlink.exe can also be the Java linker; the managed CLI identifies Commander by path.
    "jlinkexe.exe": "J-Link",
    "jlinkgdbserver.exe": "J-Link", "jlinkgdbservercl.exe": "J-Link",
    "jlinkrttclient.exe": "J-Link", "jlinkremoteserver.exe": "J-Link",
    "jflash.exe": "J-Link", "jflashlite.exe": "J-Link",
    "pyocd.exe": "pyOCD", "pyocd-gdbserver.exe": "pyOCD",
    "pyocd-flashtool.exe": "pyOCD", "openocd.exe": "OpenOCD",
    "linkserver.exe": "LinkServer", "linkflash.exe": "LinkServer",
}


class ProbeBook:
    def __init__(self, process_list=windows_processes, device_list=windows_usb_probes):
        self._calls = {}
        self._lock = threading.Lock()
        self._process_list = process_list
        self._device_list = device_list

    @staticmethod
    def _check_pid(pid):
        if type(pid) is not int or not 1 <= pid <= 0xFFFFFFFF:
            raise BridgeError("调试工具 PID 无效。")

    def start(self, kind, tool, pid=None, *, context=""):
        if not isinstance(kind, str) or kind not in PROBE_KINDS or not isinstance(tool, str) or not 1 <= len(tool) <= 260:
            raise BridgeError("请提供有效的调试工具类别和名称。")
        if not isinstance(context, str) or len(context) > PROBE_CONTEXT_CHARS:
            raise BridgeError("调试调用详情的命令信息过长或无效。")
        if pid is not None:
            self._check_pid(pid)
        with self._lock:
            if len(self._calls) >= 100:
                oldest_done = next((key for key, call in self._calls.items()
                                    if call["state"] not in ("starting", "running")), None)
                if oldest_done is None:
                    raise BridgeError("调试调用记录已满。")
                del self._calls[oldest_done]
            key = uuid.uuid4().hex
            now = time.monotonic()
            self._calls[key] = dict(
                id=key, kind=kind, tool=tool, pid=pid, state="running" if pid is not None else "starting",
                started=timestamp(), _start=now, _attached=now, _end=None, exit_code=None, error=None, progress=None,
                _context=context, _output=deque(), _size=0, _discarded=0,
            )
        return key

    def attach(self, key, pid):
        self._check_pid(pid)
        if not isinstance(key, str):
            raise BridgeError("调试调用 ID 无效。")
        with self._lock:
            call = self._calls.get(key)
            if call is None or call["pid"] is not None or call["state"] not in ("starting", "unknown"):
                raise BridgeError("找不到等待关联进程的调试调用。")
            call.update(pid=pid, state="running", _attached=time.monotonic(), _end=None)

    def progress(self, key, phase, percent):
        if (not isinstance(key, str) or phase not in ("下载", "擦除", "写入", "校验")
                or (percent is not None and (type(percent) is not int or not 0 <= percent <= 100))):
            raise BridgeError("下载进度格式无效。")
        with self._lock:
            call = self._calls.get(key)
            if call is None or call["state"] not in ("running", "unknown"):
                raise BridgeError("找不到对应的下载调用。")
            call["progress"] = dict(phase=phase, percent=percent)

    def append_output(self, key, text):
        if not isinstance(key, str) or not isinstance(text, str) or not 1 <= len(text) <= PROBE_OUTPUT_BATCH:
            raise BridgeError("调试输出数据格式无效。")
        with self._lock:
            call = self._calls.get(key)
            if call is None or call["state"] not in ("running", "unknown"):
                raise BridgeError("找不到正在记录输出的调试调用。")
            output = call["_output"]
            output.append(text)
            size = call["_size"] + len(text)
            overflow = max(0, size - _PROBE_OUTPUT_CHARS)
            call["_size"] = size - overflow
            call["_discarded"] += overflow
            while overflow:
                first = output.popleft()
                if len(first) > overflow:
                    output.appendleft(first[overflow:])
                    break
                overflow -= len(first)

    @staticmethod
    def _summary(call, now):
        row = {key: value for key, value in call.items() if not key.startswith("_")}
        row["elapsed_seconds"] = round((call["_end"] or now) - call["_start"], 3)
        return row

    def details(self, key):
        with self._lock:
            call = self._calls.get(key)
            if call is None:
                raise BridgeError("此调用已不在当前会话的记录中。")
            return dict(self._summary(call, time.monotonic()), context=call["_context"],
                        output="".join(call["_output"]), discarded=call["_discarded"])

    def finish(self, key, exit_code, error=None):
        failed = isinstance(error, str) and 1 <= len(error) <= 500 and exit_code is None
        if not isinstance(key, str) or not (failed or (error is None and type(exit_code) is int)):
            raise BridgeError("调试调用 ID、退出码或启动错误无效。")
        with self._lock:
            call = self._calls.get(key)
            if call is None or call["state"] in ("finished", "failed"):
                raise BridgeError("找不到可结束的调试调用。")
            call.update(state="failed" if failed else "finished", _end=time.monotonic(),
                        exit_code=exit_code, error=error)

    def snapshot(self):
        scan_start = time.monotonic()
        try:
            images = self._process_list()
            error = None
        except OSError as exc:
            images = {}
            error = f"读取 Windows 进程列表失败：{exc}"
        processes = {
            pid: dict(pid=pid, tool=tool, kind=PROBE_IMAGES[tool.lower()], source="detected")
            for pid, tool in images.items()
            if tool.lower() in PROBE_IMAGES
        }
        with self._lock:
            now = time.monotonic()
            calls = []
            for call in reversed(self._calls.values()):
                if call["state"] == "starting" and now - call["_start"] > 30:
                    call.update(state="unknown", _end=now)
                if (error is None and call["state"] == "running"
                        and call["_attached"] <= scan_start and call["pid"] not in images):
                    call.update(state="unknown", _end=now)
                pid = call["pid"]
                if call["state"] == "running" and pid in images and images[pid].casefold() == call["tool"].casefold():
                    processes[pid] = dict(pid=pid, tool=call["tool"], kind=PROBE_KINDS[call["kind"]],
                                          source="managed")
                calls.append(self._summary(call, now))
        try:
            devices = self._device_list()
            device_error = None
        except OSError as exc:
            devices = []
            device_error = f"读取 Windows USB 探针失败：{exc}"
        return dict(
            devices=devices, device_scan_error=device_error,
            processes=[processes[pid] for pid in sorted(processes)], calls=calls, scan_error=error,
        )
