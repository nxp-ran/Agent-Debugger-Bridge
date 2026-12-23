import codecs
import ctypes
import io
import re
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue

from serial_hub import PROBE_CONTEXT_CHARS, PROBE_OUTPUT_BATCH, PROBE_OUTPUT_CHUNK, BridgeError


_DLL_LOCK = threading.Lock()
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_PERCENT = re.compile(r"(?<![\d.])(\d{1,3})(?:\.\d+)?\s*%")
_STAGES = (
    (re.compile(r"\b(?:verifying|verification|verify)\b", re.I), "校验"),
    (re.compile(r"\b(?:erasing|erase)\b", re.I), "擦除"),
    (re.compile(r"\b(?:programming|writing|flashing|downloading|loading (?:file|image))\b", re.I), "写入"),
)


def is_read_only(arguments):
    return bool(arguments) and (
        arguments[0].casefold() == "help"
        or any(arg in ("-h", "--help", "-?", "--version") for arg in arguments)
    )


def commander_script(arguments):
    flags = [arg.casefold() for arg in arguments]
    script_flag = next((i for i, flag in enumerate(flags) if flag in ("-commandfile", "-commanderscript")), None)
    if script_flag is None:
        return ""
    index = script_flag + 1
    if index == len(arguments):
        raise BridgeError("缺少 J-Link Commander 命令文件。")
    path = Path(arguments[index])
    try:
        with path.open("rb") as stream:
            data = stream.read(128 * 1024)
    except OSError as exc:
        raise BridgeError(f"无法读取 J-Link 命令文件 {path.name}：{exc}") from exc
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    return data.decode(encoding, errors="replace")


def is_download(kind, arguments, script=None):
    if not arguments or is_read_only(arguments):
        return False
    flags = [arg.casefold() for arg in arguments]
    if kind == "pyocd":
        return flags[0] in ("flash", "load")
    if kind == "linkserver":
        return flags[0] == "flash" and "load" in flags[2:]
    if kind != "jlink":
        return False
    script = re.sub(r"/\*.*?(?:\*/|\Z)", "", commander_script(arguments) if script is None else script, flags=re.S)
    return re.search(r"^[ \t]*load(?:file|bin)[ \t]+", script, re.I | re.M) is not None


@contextmanager
def vendor_dll_search():
    if not getattr(sys, "frozen", False):
        yield
        return
    with _DLL_LOCK:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetDllDirectoryW.argtypes = [wintypes.DWORD, wintypes.LPWSTR]
        kernel.GetDllDirectoryW.restype = wintypes.DWORD
        kernel.SetDllDirectoryW.argtypes = [wintypes.LPCWSTR]
        kernel.SetDllDirectoryW.restype = wintypes.BOOL
        size = kernel.GetDllDirectoryW(0, None)
        buffer = ctypes.create_unicode_buffer(size) if size else None
        if buffer is not None:
            kernel.GetDllDirectoryW(size, buffer)
        if not kernel.SetDllDirectoryW(None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            if not kernel.SetDllDirectoryW(buffer.value if buffer is not None else None):
                raise ctypes.WinError(ctypes.get_last_error())


@dataclass(frozen=True, slots=True)
class DownloadProgress:
    phase: str
    percent: int | None


def parse_progress(line, previous=None):
    cleaned = display_output(line)
    if re.search(r"\bflash download:\s*(?:total\b|program speed\b)", cleaned, re.I):
        return None
    phase = next((name for pattern, name in _STAGES if pattern.search(cleaned)), None)
    match = _PERCENT.search(cleaned)
    percent = int(match[1]) if match and int(match[1]) <= 100 else None
    if phase is None and percent is None:
        return None
    if phase is None:
        phase = previous.phase if previous is not None else "下载"
    if percent is None and previous is not None and phase == previous.phase:
        return previous
    return DownloadProgress(phase, percent)


def display_output(text):
    return _ANSI.sub("", text).replace("\0", "\u2400")


def _read_output(pipe, channel, messages):
    decoder = io.IncrementalNewlineDecoder(codecs.getincrementaldecoder("utf-8")(errors="replace"), True)
    error = None
    try:
        with pipe:
            while data := pipe.read1(PROBE_OUTPUT_CHUNK):
                if text := decoder.decode(data):
                    messages.put((channel, text, None))
            if text := decoder.decode(b"", final=True):
                messages.put((channel, text, None))
    except OSError as exc:
        error = str(exc)
    finally:
        messages.put((channel, None, error))


def _record_output(process, recorder, key, *, tracking, progress, on_output):
    # Read both pipes concurrently so a chatty stderr cannot block stdout or vice versa.
    messages = Queue(maxsize=32)
    for channel, pipe in (("stdout", process.stdout), ("stderr", process.stderr)):
        threading.Thread(target=_read_output, args=(pipe, channel, messages), daemon=True).start()
    remaining = 2
    partial = {"stdout": "", "stderr": ""}
    pending = ""
    latest = sent = None
    last_post = time.monotonic()
    capture_error = False
    while remaining:
        try:
            channel, text, error = messages.get(timeout=0.15)
        except Empty:
            pass
        else:
            closed = text is None
            if closed:
                remaining -= 1
                if error is not None:
                    capture_error = True
                    text = f"\n读取{channel}失败：{error}\n"
            text = text or ""
            if text and on_output is not None:
                on_output(channel, text)
            if tracking:
                pending += text
                if progress:
                    lines = (partial[channel] + text).split("\n")
                    partial[channel] = "" if closed else lines.pop()[-PROBE_OUTPUT_CHUNK:]
                    for line in lines:
                        latest = parse_progress(line, latest) or latest
        now = time.monotonic()
        if tracking and (
            not remaining or len(pending) >= PROBE_OUTPUT_BATCH or now - last_post >= 0.15
            or latest is not None and (sent is None or latest.phase != sent.phase)
        ):
            try:
                if latest is not None and latest != sent:
                    recorder.progress(key, latest.phase, latest.percent)
                    sent = latest
                for offset in range(0, len(pending), PROBE_OUTPUT_BATCH):
                    recorder.append_output(key, pending[offset:offset + PROBE_OUTPUT_BATCH])
                pending = ""
                last_post = now
            except BridgeError as exc:
                tracking = False
                print(f"无法上报调试输出或进度：{exc}", file=sys.stderr)
    return tracking and not capture_error


def run_managed(recorder, kind, command, *, cwd=None, report_progress=False, interactive=True, flash=False,
                on_output=None, on_reserved=None, context=""):
    tool = Path(command[0]).name
    details = f"命令：{subprocess.list2cmdline(command)}\n工作目录：{cwd or Path.cwd()}"
    if context:
        details += "\n\n" + context
    if len(details) > PROBE_CONTEXT_CHARS:
        marker = "\n[命令信息过长，已截断]"
        details = details[:PROBE_CONTEXT_CHARS - len(marker)] + marker
    key = recorder.start(kind, tool, context=details)
    if on_reserved is not None:
        on_reserved(key)
    try:
        with vendor_dll_search():
            process = subprocess.Popen(
                command, cwd=cwd,
                stdin=None if interactive else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=0 if interactive else subprocess.CREATE_NO_WINDOW,
            )
    except OSError as exc:
        message = f"启动 {tool} 失败：{exc}"
        try:
            recorder.finish(key, None, message[:500])
        except BridgeError as report_error:
            message += f"；无法上报启动错误：{report_error}"
        raise BridgeError(message) from exc

    tracked = True
    try:
        recorder.attach(key, process.pid)
        if flash:
            recorder.progress(key, "下载", None)
    except BridgeError as exc:
        tracked = False
        print(f"调试工具 PID {process.pid} 已启动，但无法关联到调用记录：{exc}", file=sys.stderr)

    tracked = _record_output(process, recorder, key, tracking=tracked, progress=flash or report_progress,
                             on_output=on_output)

    exit_code = process.wait()
    try:
        recorder.finish(key, exit_code)
    except BridgeError as exc:
        print(f"调试程序退出码为 {exit_code}，但无法上报：{exc}", file=sys.stderr)
        tracked = False
    return exit_code if tracked else exit_code or 1
