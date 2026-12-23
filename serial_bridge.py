import argparse
import base64
import binascii
import ctypes
import functools
import http.client
import io
import json
import math
import msvcrt
import os
import secrets
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from probe_runner import commander_script, is_download, is_read_only, run_managed
from probe_tools import EXECUTABLES, discover as discover_debug_tools, resolve as resolve_debug_tool
from serial_hub import (
    APP_NAME, EOLS, PROBE_KINDS, PROBE_OUTPUT_BATCH, PROBE_OUTPUT_CHUNK,
    BridgeError, SerialHub, Settings, available_ports, port_name,
)


_REQUEST_BYTES = 16 * 1024
_PROBE_OUTPUT_BYTES = 6 * PROBE_OUTPUT_BATCH + 128  # JSON escapes can use six bytes per character.
_MAX_EVENT_WAIT = 10


def connection_file():
    return Path(os.environ["LOCALAPPDATA"]) / "SerialBridge" / "connection.json"


def output(data):
    print(json.dumps(data), flush=True)


class LocalHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, hub, token, **kwargs):
        self.hub = hub
        self.auth = f"Bearer {token}".encode("ascii")
        super().__init__(*args, **kwargs)

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_request(self, code="-", size="-"):
        pass

    def _reply(self, status, result):
        body = json.dumps(result).encode("ascii")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        value = self.headers.get("Authorization", "").encode("latin-1")
        return secrets.compare_digest(value, self.auth)

    def _get(self, path, query):
        if path == "/ping":
            return {"status": "ready"}
        if path == "/ports":
            return dict(mode=self.hub.mode, available=available_ports(), connections=self.hub.connections())
        if path == "/events":
            params = parse_qs(query, keep_blank_values=True, max_num_fields=4)
            if params.keys() - {"after", "port", "wait", "limit"} or any(
                len(values) != 1 for values in params.values()
            ):
                raise BridgeError("事件读取参数未知或重复。")
            after = int(params["after"][0]) if "after" in params else None
            port = port_name(params["port"][0]) if "port" in params else None
            wait = float(params.get("wait", ["0"])[0])
            limit = int(params.get("limit", ["200"])[0])
            if not 0 <= wait <= _MAX_EVENT_WAIT or not 1 <= limit <= 512:
                raise BridgeError("wait 必须在 0 到 10 秒之间，limit 必须在 1 到 512 之间。")
            return self.hub.journal.read(after=after, port=port, wait=wait, limit=limit)
        if path == "/probes":
            return self.hub.probes.snapshot()
        raise LookupError("未知接口。")

    def _post(self, path, data):
        if path == "/open":
            settings = data.get("settings", {})
            if not isinstance(settings, dict) or set(settings) - set(Settings.__dataclass_fields__):
                raise BridgeError("settings 格式错误。")
            return self.hub.open(data.get("port"), Settings(**settings), "ai")
        if path == "/close":
            self.hub.close(data.get("port"), "ai")
            return {"port": port_name(data["port"]), "state": "closed"}
        if path == "/send":
            encoded = data.get("data_b64")
            if not isinstance(encoded, str):
                raise BridgeError("data_b64 必须是 Base64 字符串。")
            try:
                payload = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise BridgeError("data_b64 不是有效 Base64。") from exc
            count = self.hub.send(data.get("port"), payload, "ai")
            return {"port": port_name(data["port"]), "written": count}
        if path == "/probe/start":
            key = self.hub.probes.start(data.get("kind"), data.get("tool"), data.get("pid"),
                                        context=data.get("context", ""))
            return {"id": key, "output_batch": True}
        if path == "/probe/attach":
            self.hub.probes.attach(data.get("id"), data.get("pid"))
            return {"state": "running"}
        if path == "/probe/progress":
            self.hub.probes.progress(data.get("id"), data.get("phase"), data.get("percent"))
            return {"status": "recorded"}
        if path == "/probe/output":
            self.hub.probes.append_output(data.get("id"), data.get("text"))
            return {"status": "recorded"}
        if path == "/probe/finish":
            self.hub.probes.finish(data.get("id"), data.get("exit_code"), data.get("error"))
            return {"state": "failed" if data.get("error") else "finished"}
        raise LookupError("未知接口。")

    def _body(self, path):
        size = int(self.headers.get("Content-Length", "0"))
        limit = _PROBE_OUTPUT_BYTES if path == "/probe/output" else _REQUEST_BYTES
        if not 1 <= size <= limit:
            raise BridgeError(f"请求正文必须为 1 到 {limit} 字节。")
        data = json.loads(self.rfile.read(size))
        if not isinstance(data, dict):
            raise BridgeError("请求正文必须为 JSON 对象。")
        return data

    def _handle(self, post):
        try:
            if not self._authorized():
                self._reply(401, {"error": "本地连接令牌无效。"})
                return
            try:
                target = urlsplit(self.path)
                result = self._post(target.path, self._body(target.path)) if post else self._get(target.path, target.query)
            except LookupError as exc:
                self._reply(404, {"error": str(exc)})
            except ValueError as exc:
                self._reply(400, {"error": str(exc)})
            else:
                self._reply(200, result)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError):
            # A local client can cancel a long poll or disconnect before reading the reply.
            return

    def do_GET(self):
        self._handle(post=False)

    def do_POST(self):
        self._handle(post=True)


@contextmanager
def serve_local(hub, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise BridgeError("另一个窗口正在使用本地连接配置，请先关闭该窗口。") from exc
        token = secrets.token_urlsafe(32)
        factory = functools.partial(LocalHandler, hub=hub, token=token)
        with ThreadingHTTPServer(("127.0.0.1", 0), factory) as server:
            info = dict(port=server.server_port, token=token)
            temporary = path.with_suffix(".tmp")
            try:
                temporary.write_text(json.dumps(info), encoding="utf-8")
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True, name="SerialBridge-API")
            thread.start()
            try:
                yield server.server_port
            finally:
                server.shutdown()
                path.unlink(missing_ok=True)


class Client:
    def __init__(self, port, token):
        self.port = port
        self.token = token

    @classmethod
    def from_file(cls, path):
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise BridgeError("请先启动串口工具窗口（gui）。") from exc
        if not isinstance(config, dict):
            raise BridgeError("本地连接配置格式错误。")
        port, token = config.get("port"), config.get("token")
        if type(port) is not int or not 1 <= port <= 65535 or not isinstance(token, str):
            raise BridgeError("本地连接配置格式错误。")
        return cls(port, token)

    def request(self, path, *, data=None, params=None):
        address = path + (f"?{urlencode(params)}" if params else "")
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=12)
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        try:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
            connection.request("POST" if body is not None else "GET", address, body, headers)
            response = connection.getresponse()
            result = json.loads(response.read())
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise BridgeError(f"本地桥接服务无法访问：{exc}") from exc
        finally:
            connection.close()
        if not isinstance(result, dict):
            raise BridgeError("本地桥接服务返回了未知格式。")
        if response.status != 200:
            raise BridgeError(result.get("error", f"本地请求失败：HTTP {response.status}"))
        return result


def read_events(client, port, after, limit, wait):
    if not 0 <= wait <= _MAX_EVENT_WAIT:
        raise BridgeError("--wait 必须在 0 到 10 秒之间。")
    if not 1 <= limit <= 512:
        raise BridgeError("--limit 必须在 1 到 512 之间。")
    params: dict[str, str | int | float] = {"limit": limit}
    if port is not None:
        params["port"] = port_name(port)
    if after is not None:
        params["after"] = after
    if wait:
        params["wait"] = wait
    return client.request("/events", params=params)


def watch(client, port, after, duration):
    if not math.isfinite(duration) or duration < 0:
        raise BridgeError("--duration 必须是非负秒数，0 表示持续输出。")
    params = {} if port is None else {"port": port_name(port)}
    initial = client.request("/events", params=params if after is None else dict(params, after=after))
    output(dict(type="watch_start", port=port, cursor=initial["cursor"] if after is None else after))

    def emit(page):
        if page["dropped"]:
            output(dict(type="gap", dropped_global_events=page["dropped"]))
        for event in page["events"]:
            output(event)

    emit(initial)
    cursor = initial["cursor"]
    deadline = None if duration == 0 else time.monotonic() + duration
    while True:
        wait = _MAX_EVENT_WAIT if deadline is None else min(_MAX_EVENT_WAIT, deadline - time.monotonic())
        if wait <= 0:
            return
        page = client.request("/events", params=dict(params, after=cursor, wait=wait))
        cursor = page["cursor"]
        emit(page)


class RemoteProbeBook:
    def __init__(self, client):
        self.client = client
        self.output_limit = PROBE_OUTPUT_CHUNK

    def start(self, kind, tool, *, context):
        response = self.client.request("/probe/start", data=dict(kind=kind, tool=tool, context=context))
        self.output_limit = PROBE_OUTPUT_BATCH if response.get("output_batch") is True else PROBE_OUTPUT_CHUNK
        return response["id"]

    def attach(self, key, pid):
        self.client.request("/probe/attach", data=dict(id=key, pid=pid))

    def progress(self, key, phase, percent):
        self.client.request("/probe/progress", data=dict(id=key, phase=phase, percent=percent))

    def append_output(self, key, text):
        for offset in range(0, len(text), self.output_limit):
            self.client.request("/probe/output", data=dict(id=key, text=text[offset:offset + self.output_limit]))

    def finish(self, key, exit_code, error=None):
        self.client.request("/probe/finish", data=dict(id=key, exit_code=exit_code, error=error))


def run_probe(client, kind, command, *, capture=False):
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        raise BridgeError("请在 -- 后提供要启动的调试命令。")
    family = {"pyocd": "pyocd", "linkserver": "linkserver"}.get(Path(command[0]).stem.casefold(), kind)
    arguments = command[1:]
    script = commander_script(arguments) if family == "jlink" and not is_read_only(arguments) else ""
    flash = is_download(family, arguments, script)

    def relay(channel, text):
        print(text, end="", file=sys.stdout if channel == "stdout" else sys.stderr, flush=True)

    return run_managed(RemoteProbeBook(client), kind, command, report_progress=capture, flash=flash,
                       on_output=relay, context=f"Commander 命令文件：\n{script}" if script else "")


def open_many(client, specs, settings):
    requests = {}
    for spec in specs:
        name, separator, baud = spec.partition(":")
        port = port_name(name)
        if port in requests:
            raise BridgeError(f"{port} 重复指定；没有打开任何串口。")
        if separator and not (baud.isascii() and baud.isdecimal() and len(baud) <= 10):
            raise BridgeError(f"{port} 的波特率格式无效；没有打开任何串口。")
        config = replace(settings, baud=int(baud)) if separator else settings
        requests[port] = asdict(config)
    opened, failed = [], []
    for port, config in requests.items():
        try:
            opened.append(client.request("/open", data=dict(port=port, settings=config)))
        except BridgeError as exc:
            failed.append(dict(port=port, error=str(exc)))
    return dict(opened=opened, failed=failed)


def connection_options(parser):
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--bits", type=int, default=8, choices=(5, 6, 7, 8))
    parser.add_argument("--parity", choices=("N", "E", "O", "M", "S"), default="N")
    parser.add_argument("--stop", type=float, choices=(1, 1.5, 2), default=1)
    parser.add_argument("--flow", choices=("none", "xonxoff", "rtscts"), default="none")


def arguments():
    parser = argparse.ArgumentParser(description=f"{APP_NAME} · Windows 多串口桌面终端与本地 AI 数据桥")
    commands = parser.add_subparsers(dest="action")
    commands.add_parser("gui", help="启动桌面窗口和本地桥接服务")
    commands.add_parser("ports", help="查看当前控制模式、系统串口和已打开的串口")
    opened = commands.add_parser("open", help="让本工具打开串口")
    opened.add_argument("port")
    connection_options(opened)
    batch = commands.add_parser("open-many", help="一次打开指定的多个串口，例如 COM3:115200 COM7:9600")
    batch.add_argument("ports", nargs="+", metavar="COMx[:BAUD]")
    connection_options(batch)
    commands.add_parser("close", help="关闭串口").add_argument("port")
    send = commands.add_parser("send", help="发送 UTF-8 文本或十六进制字节")
    send.add_argument("port")
    mode = send.add_mutually_exclusive_group(required=True)
    mode.add_argument("--text")
    mode.add_argument("--hex")
    send.add_argument("--eol", choices=("none", "cr", "lf", "crlf"), default="none")
    read = commands.add_parser("read", help="读取缓存事件，返回下一次读取的游标")
    read.add_argument("port", nargs="?")
    cursor = read.add_mutually_exclusive_group()
    cursor.add_argument("--after", type=int, default=0, help="从指定游标续读，默认从缓存历史开始")
    cursor.add_argument("--latest", action="store_true", help="从当前游标开始，不返回旧数据")
    read.add_argument("--limit", type=int, default=200)
    read.add_argument("--wait", type=float, default=0, metavar="秒",
                      help="没有新事件时最长等待 0 到 10 秒，有数据即返回")
    stream = commands.add_parser("watch", help="以 JSON Lines 实时输出串口事件")
    stream.add_argument("port", nargs="?")
    stream.add_argument("--after", type=int)
    stream.add_argument("--duration", type=float, default=15)
    commands.add_parser("probes", help="查看调试工具进程及本工具记录的调用")
    commands.add_parser("debug-tools", help="查找本机的 J-Link Commander、pyOCD 和 LinkServer")
    debug_run = commands.add_parser("debug-run", help="通过本工具启动并监控指定厂商调试工具")
    debug_run.add_argument("--exe", help="在工具名之前提供厂商 EXE 的绝对路径")
    debug_run.add_argument("--progress", action="store_true", help="在工具名之前启用下载进度捕获")
    debug_run.add_argument("kind", choices=tuple(EXECUTABLES))
    debug_run.add_argument("command", nargs=argparse.REMAINDER, metavar="-- 参数")
    probe_run = commands.add_parser("probe-run", help="运行并记录一次调试工具调用")
    probe_run.add_argument("kind", choices=tuple(PROBE_KINDS))
    probe_run.add_argument("command", nargs=argparse.REMAINDER)
    return parser.parse_args()


def main():
    args = arguments()
    if args.action in (None, "gui"):
        from serial_bridge_ui import run_gui

        hub = SerialHub()
        try:
            run_gui(hub, serve_local, connection_file())
        finally:
            hub.shutdown()
        return 0
    if args.action == "debug-tools":
        output(discover_debug_tools())
        return 0
    client = Client.from_file(connection_file())
    if args.action in ("ports", "probes"):
        output(client.request(f"/{args.action}"))
    elif args.action in ("open", "open-many"):
        settings = Settings(args.baud, args.bits, args.parity, args.stop, args.flow)
        if args.action == "open-many":
            result = open_many(client, args.ports, settings)
            output(result)
            return int(bool(result["failed"]))
        output(client.request("/open", data=dict(port=args.port, settings=asdict(settings))))
    elif args.action == "close":
        output(client.request("/close", data={"port": args.port}))
    elif args.action == "send":
        payload = bytes.fromhex(args.hex) if args.hex is not None else args.text.encode("utf-8")
        encoded = base64.b64encode(payload + EOLS[args.eol]).decode("ascii")
        output(client.request("/send", data=dict(port=args.port, data_b64=encoded)))
    elif args.action == "read":
        output(read_events(client, args.port, None if args.latest else args.after, args.limit, args.wait))
    elif args.action == "watch":
        watch(client, args.port, args.after, args.duration)
    elif args.action == "probe-run":
        return run_probe(client, args.kind, args.command)
    elif args.action == "debug-run":
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            raise BridgeError("请在 -- 后明确指定厂商工具的参数；未启动调试工具。")
        exe = resolve_debug_tool(args.kind, args.exe)
        capture = args.progress and not is_read_only(command)
        return run_probe(client, args.kind, [str(exe), *command], capture=capture)
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    try:
        sys.exit(main())
    except (OSError, ValueError) as exc:
        message = f"错误：{exc}"
        print(message, file=sys.stderr)
        if getattr(sys, "frozen", False) and sys.argv[1:] in ([], ["gui"]):
            ctypes.windll.user32.MessageBoxW(None, message, APP_NAME, 0x10)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
