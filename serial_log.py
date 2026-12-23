import tempfile
import threading
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

from serial_hub import BridgeError
from terminal_output import TerminalOutput


def save_text(path, text):
    try:
        Path(path).write_text(text, encoding="utf-8")
    except OSError as exc:
        raise BridgeError(f"保存日志失败：{exc}") from exc
    return Path(path)


class AutoLog:
    def __init__(self, journal, directory, display, notify):
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            self.directory = Path(tempfile.mkdtemp(prefix=f"SerialBridge-{stamp}-", dir=directory))
        except OSError as exc:
            raise BridgeError(f"无法创建自动保存目录：{exc}") from exc
        self.journal = journal
        self.cursor = journal.read()["cursor"]
        self._display = display
        self._cutoff = None
        self._lock = threading.Lock()
        self._notify = notify
        self._error = None
        self._thread = threading.Thread(target=self._write, daemon=True, name="SerialBridge-Log")
        self._thread.start()

    def set_display(self, display):
        with self._lock:
            self._display = display

    def stop(self):
        with self._lock:
            if self._cutoff is None:
                self._cutoff = self.journal.read()["cursor"]

    def wait(self):
        self._thread.join(timeout=3)
        if self._thread.is_alive():
            raise BridgeError("自动保存尚未写完，等待超时。")
        if self._error:
            raise BridgeError(self._error)

    def _write(self):
        output = TerminalOutput()
        cursor = self.cursor
        try:
            with ExitStack() as stack:
                files = {}

                def write(key, text):
                    if text:
                        if key not in files:
                            files[key] = stack.enter_context(
                                (self.directory / f"{key}.log").open("x", encoding="utf-8")
                            )
                        files[key].write(text)

                while True:
                    with self._lock:
                        cutoff = self._cutoff
                        display = self._display
                    if cutoff is not None and cursor >= cutoff:
                        break
                    page = self.journal.read(after=cursor, limit=512, wait=0.2 if cutoff is None else 0)
                    with self._lock:
                        cutoff, display = self._cutoff, self._display
                    dropped = page["dropped"] if cutoff is None else min(page["dropped"], max(0, cutoff - cursor))
                    cursor = page["cursor"]
                    if dropped:
                        for row in output.discard_gap():
                            write(row.port, display.text(row))
                        message = f"自动保存有缺口：全部串口合计 {dropped} 条事件已超出缓存。"
                        write("capture-warnings", message + "\n")
                        self._notify(message, False)
                    for event in page["events"]:
                        if cutoff is not None and event["seq"] > cutoff:
                            break
                        for row in output.feed(event):
                            write(row.port, display.text(row))
                    if page["events"] or dropped:
                        for stream in files.values():
                            stream.flush()
                for row in output.pending():
                    write(row.port, display.text(row))
        except (BridgeError, OSError) as exc:
            self._error = f"自动保存已停止：{exc}"
        self._notify(self._error or f"自动保存已停止。日志目录：{self.directory}", True)
