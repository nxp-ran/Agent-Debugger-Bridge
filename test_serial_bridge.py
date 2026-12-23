import base64
import gc
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

import serial

from flash_image import ImagePreview, Region, read_image
from flash_tools import FlashJob, download
from flash_window import FlashWindow
from probe_runner import DownloadProgress, is_download, parse_progress
from probe_tools import resolve
from serial_bridge import Client, LocalHandler, run_probe, serve_local
from serial_bridge_ui import ASSETS, StatusTable, Terminal
from serial_hub import PROBE_OUTPUT_CHUNK, BridgeError, Journal, ProbeBook, SerialHub, Settings
from serial_log import AutoLog
from terminal_output import LogDisplay, TerminalOutput
from terminal_workspace import SplitWindow, TerminalWorkspace
from usb_probes import find_debug_probes
from workbench_style import DARK, LIGHT, WorkbenchThemes, style_workbench


def loop_serial(**options):
    del options["port"]
    return serial.serial_for_url("loop://", **options)


def event_bytes(events, kind):
    return b"".join(base64.b64decode(event["data_b64"]) for event in events if event["type"] == kind)


def add_rx(journal, port, data):
    journal.add(port, "rx", "serial", size=len(data),
                data_b64=base64.b64encode(data).decode("ascii"), text=data.decode("utf-8", errors="replace"))


class SerialBridgeTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.profile = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.descriptor = self.profile / "SerialBridge" / "connection.json"
        self.hub = SerialHub(loop_serial)
        stack.callback(self.hub.shutdown)
        self.port = stack.enter_context(serve_local(self.hub, self.descriptor))
        self.client = Client.from_file(self.descriptor)

    def test_ai_stream_and_manual_terminal_share_two_ports(self):
        manual = "终端".encode()
        self.hub.set_mode("manual")
        self.hub.open("COM7", Settings(baud=9600), "manual")
        self.hub.send("COM7", manual, "manual")
        self.hub.set_mode("ai")
        self.client.request("/open", data={"port": "COM3"})
        command = [
            sys.executable, str(Path(__file__).with_name("serial_bridge.py")),
            "watch", "COM3", "--duration", "2",
        ]
        binary = b"\x00\xfftest\r\n"
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8",
                              env=dict(os.environ, LOCALAPPDATA=str(self.profile))) as watcher:
            ready = json.loads(watcher.stdout.readline())
            self.assertEqual(ready["type"], "watch_start")
            self.client.request("/send", data={
                "port": "COM3", "data_b64": base64.b64encode(binary).decode("ascii"),
            })
            stdout, stderr = watcher.communicate(timeout=6)
            self.assertEqual(watcher.returncode, 0, stderr)

        streamed = [json.loads(line) for line in stdout.splitlines()]
        self.assertEqual({event["port"] for event in streamed}, {"COM3"})
        self.assertEqual(event_bytes(streamed, "rx"), binary)
        self.assertEqual(event_bytes(streamed, "tx"), binary)
        self.assertEqual([event["source"] for event in streamed if event["type"] == "tx"], ["ai"])
        manual_page = self.client.request("/events", params={"after": 0, "port": "COM7"})
        self.assertEqual(event_bytes(manual_page["events"], "rx"), manual)
        self.assertEqual("".join(event["text"] for event in manual_page["events"]
                                 if event["type"] == "rx"), "终端")
        self.client.request("/close", data={"port": "COM3"})
        self.hub.set_mode("manual")
        with self.assertRaisesRegex(BridgeError, "未打开"):
            self.hub.send("COM3", b"closed", "manual")
        self.assertEqual(self.hub.send("COM7", b"still open", "manual"), 10)

    def test_only_the_selected_operator_can_change_serial_connections(self):
        self.assertEqual(self.client.request("/ports")["mode"], "ai")
        self.client.request("/open", data={"port": "COM3"})
        self.hub.set_mode("manual")
        self.assertEqual(self.client.request("/ports")["mode"], "manual")
        for path, data in (
            ("/open", {"port": "COM7"}),
            ("/send", {"port": "COM3", "data_b64": "QQ=="}),
            ("/close", {"port": "COM3"}),
        ):
            with self.subTest(path=path), self.assertRaisesRegex(BridgeError, "AI 只能读取"):
                self.client.request(path, data=data)
        page = self.client.request("/events", params={"after": 0, "port": "COM3"})
        self.assertEqual([event["type"] for event in page["events"]], ["opened"])

        self.hub.set_mode("ai")
        self.assertEqual(self.client.request("/ports")["mode"], "ai")
        with self.assertRaisesRegex(BridgeError, "由 AI 操作"):
            self.hub.close("COM3", "manual")
        count = self.client.request("/send", data={"port": "COM3", "data_b64": "QQ=="})
        self.assertEqual(count["written"], 1)

        self.hub.set_mode("manual")
        self.assertEqual(self.hub.send("COM3", b"B", "manual"), 1)
        self.hub.close("COM3", "manual")

    def test_local_api_blocks_unauthorized_writes_and_invalid_bytes(self):
        self.client.request("/open", data={"port": "COM3"})
        bad_client = Client(self.port, "not-the-session-token")
        with self.assertRaisesRegex(BridgeError, "令牌无效"):
            bad_client.request("/send", data={"port": "COM3", "data_b64": "QQ=="})
        with self.assertRaisesRegex(BridgeError, "不是有效 Base64"):
            self.client.request("/send", data={"port": "COM3", "data_b64": "QQ??"})
        self.assertEqual([event["type"] for event in self.hub.journal.read(after=0)["events"]], ["opened"])
        with self.assertRaisesRegex(BridgeError, "另一个窗口"):
            with serve_local(self.hub, self.descriptor):
                self.fail("connection descriptor was replaced by a second instance")

    def test_batch_cli_opens_named_ports_and_reports_individual_failures(self):
        def batch(*ports):
            return subprocess.run(
                [sys.executable, str(Path(__file__).with_name("serial_bridge.py")), "open-many", *ports],
                capture_output=True, text=True, encoding="utf-8", timeout=8,
                env=dict(os.environ, LOCALAPPDATA=str(self.profile)),
            )

        rejected = batch("COM3:115200", "com3:9600")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(self.hub.connections(), [])
        incomplete = batch("COM3:115200", "COM7:not-a-baud")
        self.assertNotEqual(incomplete.returncode, 0)
        self.assertEqual(self.hub.connections(), [])

        opened = batch("COM3:115200", "COM7:9600")
        self.assertEqual(opened.returncode, 0, opened.stderr)
        report = json.loads(opened.stdout)
        self.assertEqual([(row["port"], row["settings"]["baud"]) for row in report["opened"]],
                         [("COM3", 115200), ("COM7", 9600)])
        self.assertEqual(report["failed"], [])
        partial = batch("COM3", "COM8")
        self.assertNotEqual(partial.returncode, 0)
        report = json.loads(partial.stdout)
        self.assertEqual([row["port"] for row in report["opened"]], ["COM8"])
        self.assertEqual([row["port"] for row in report["failed"]], ["COM3"])
        self.assertEqual([row["state"] for row in self.hub.connections()], ["open"] * 3)

    def test_read_latest_and_wait_get_only_new_events_for_the_selected_port(self):
        prefix = [sys.executable, str(Path(__file__).with_name("serial_bridge.py")), "read", "COM3"]
        env = dict(os.environ, LOCALAPPDATA=str(self.profile))
        for _ in range(520):
            add_rx(self.hub.journal, "COM3", b"earlier boot\r\n")
        latest = subprocess.run([*prefix, "--latest"], capture_output=True, text=True,
                                encoding="utf-8", timeout=10, env=env)
        self.assertEqual(latest.returncode, 0, latest.stderr)
        page = json.loads(latest.stdout)
        self.assertEqual(page, {"cursor": 520, "dropped": 0, "events": []})

        waiting = threading.Event()
        wait = self.hub.journal._changed.wait

        def wait_for_event(timeout):
            waiting.set()
            return wait(timeout)

        with patch.object(self.hub.journal._changed, "wait", wait_for_event), subprocess.Popen(
            [*prefix, "--after", str(page["cursor"]), "--wait", "8", "--limit", "16"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", env=env,
        ) as reader:
            self.assertTrue(waiting.wait(8), "CLI did not start waiting for events")
            add_rx(self.hub.journal, "COM7", b"another port\n")
            add_rx(self.hub.journal, "COM3", b"new boot\r\n")
            stdout, stderr = reader.communicate(timeout=5)

        self.assertEqual(reader.returncode, 0, stderr)
        received = json.loads(stdout)
        self.assertEqual(received["cursor"], 522)
        self.assertEqual(event_bytes(received["events"], "rx"), b"new boot\r\n")
        self.assertEqual(received["dropped"], 0)

        idle = subprocess.run([*prefix, "--latest", "--wait", "0.05"], capture_output=True, text=True,
                              encoding="utf-8", timeout=10, env=env)
        self.assertEqual(idle.returncode, 0, idle.stderr)
        self.assertEqual(json.loads(idle.stdout), {"cursor": 522, "dropped": 0, "events": []})

    def test_probe_runner_reports_lifecycle_and_exit_code(self):
        release = self.profile / "finish-probe"
        script = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "release = Path(sys.argv[1])\n"
            "deadline = time.monotonic() + 5\n"
            "while not release.exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.02)\n"
            "sys.exit(7 if release.exists() else 9)\n"
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(run_probe, self.client, "linkserver",
                                 [sys.executable, "-c", script, str(release)])
            try:
                deadline = time.monotonic() + 3
                while True:
                    snapshot = self.client.request("/probes")
                    calls = snapshot["calls"]
                    if any(call["state"] == "running" for call in calls) or time.monotonic() >= deadline:
                        break
                    time.sleep(0.02)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["state"], "running")
                self.assertIsNone(calls[0]["exit_code"])
                self.assertIn(
                    dict(pid=calls[0]["pid"], tool=Path(sys.executable).name, kind="LinkServer", source="managed"),
                    snapshot["processes"],
                )
            finally:
                release.touch()
            self.assertEqual(result.result(timeout=5), 7)
        finished = self.client.request("/probes")["calls"][0]
        self.assertEqual(finished["pid"], calls[0]["pid"])
        self.assertEqual((finished["kind"], finished["state"], finished["exit_code"]),
                         ("linkserver", "finished", 7))
        self.assertGreaterEqual(finished["elapsed_seconds"], calls[0]["elapsed_seconds"])

    def test_failed_debug_launch_keeps_a_call_record(self):
        executable = self.profile / "does-not-exist.exe"
        with self.assertRaisesRegex(BridgeError, "启动 .* 失败"):
            run_probe(self.client, "jlink", [str(executable)])
        call = self.client.request("/probes")["calls"][0]
        self.assertEqual(call["state"], "failed")
        self.assertIsNone(call["pid"])
        self.assertIsNone(call["exit_code"])
        self.assertIn(executable.name, call["error"])

    def test_commander_read_details_save_script_and_both_streams(self):
        command_file = self.profile / "read memory.jlink"
        command_file.write_text("mem32 0x20200000 2\nexit\n", encoding="ascii")
        vendor = "import sys; print('20200000 = 01020304 05060708'); sys.stderr.write('probe warning')"
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("serial_bridge.py")), "probe-run", "jlink", "--",
             sys.executable, "-c", vendor, "-CommandFile", str(command_file)],
            capture_output=True, text=True, encoding="utf-8", timeout=10,
            env=dict(os.environ, LOCALAPPDATA=str(self.profile)),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "20200000 = 01020304 05060708\n")
        self.assertEqual(result.stderr, "probe warning")
        call = self.client.request("/probes")["calls"][0]
        self.assertNotIn("output", call)
        self.assertIsNone(call["progress"])
        details = self.hub.probes.details(call["id"])
        self.assertIn(f'"{command_file}"', details["context"])
        self.assertIn("mem32 0x20200000 2", details["context"])
        self.assertIn(result.stdout, details["output"])
        self.assertIn(result.stderr, details["output"])
        self.assertEqual(details["exit_code"], 0)

    def test_managed_download_reports_programmer_progress_while_running(self):
        release = self.profile / "finish-download"
        script = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "print('Erasing sector: 42%', flush=True)\n"
            "release = Path(sys.argv[1])\n"
            "deadline = time.monotonic() + 5\n"
            "while not release.exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.02)\n"
            "print('Verifying image', flush=True)\n"
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(run_probe, self.client, "linkserver",
                                 [sys.executable, "-c", script, str(release)], capture=True)
            try:
                deadline = time.monotonic() + 3
                progress = None
                while time.monotonic() < deadline:
                    calls = self.client.request("/probes")["calls"]
                    progress = calls[0]["progress"] if calls else None
                    if progress is not None:
                        break
                    time.sleep(0.02)
                self.assertEqual(progress, {"phase": "擦除", "percent": 42})
                self.assertEqual(calls[0]["state"], "running")
            finally:
                release.touch()
            self.assertEqual(result.result(timeout=5), 0)
        finished = self.client.request("/probes")["calls"][0]
        self.assertEqual(finished["progress"], {"phase": "校验", "percent": None})
        self.assertEqual(finished["exit_code"], 0)

    def test_verbose_managed_calls_batch_output_without_losing_the_tail(self):
        unit = "下载 \x01 \U0001f600\n"
        count = 12_000
        command = [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({unit.encode()!r} * {count})"]
        with patch.object(self.client, "request", wraps=self.client.request) as requests, \
             redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(run_probe(self.client, "pyocd", command), 0)

        payload = unit * count
        self.assertEqual(stdout.getvalue(), payload)
        reports = [call.kwargs["data"]["text"] for call in requests.call_args_list if call.args == ("/probe/output",)]
        self.assertLess(len(reports), len(payload) / (2 * PROBE_OUTPUT_CHUNK))
        self.assertEqual("".join(reports), payload)
        details = self.hub.probes.details(self.hub.probes.snapshot()["calls"][0]["id"])
        self.assertEqual(details["output"], payload[-65_536:])
        self.assertEqual(details["discarded"], len(payload) - 65_536)
        self.assertEqual(details["exit_code"], 0)

    def test_managed_output_still_works_with_an_older_running_gui(self):
        post = LocalHandler._post

        def legacy_post(handler, path, data):
            if path == "/probe/output" and len(data["text"]) > PROBE_OUTPUT_CHUNK:
                raise BridgeError("旧版调用记录不接受批量输出。")
            result = post(handler, path, data)
            if path == "/probe/start":
                return {"id": result["id"]}
            return result

        with patch.object(LocalHandler, "_post", legacy_post), redirect_stdout(io.StringIO()):
            code = run_probe(self.client, "pyocd", [sys.executable, "-c", "print('x' * 8192)"])

        self.assertEqual(code, 0)
        details = self.hub.probes.details(self.hub.probes.snapshot()["calls"][0]["id"])
        self.assertEqual(details["output"], "x" * 8192 + "\n")

    def test_window_renders_shared_serial_data_and_probe_status(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(gc.collect)
        self.addCleanup(root.destroy)

        def cancel_callbacks():
            for callback in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(callback)

        self.addCleanup(cancel_callbacks)
        attached = [
            dict(kind="J-Link", name="J-Link", vid="1366", pid="0101"),
            dict(kind="CMSIS-DAP", name="MCU-LINK CMSIS-DAP", vid="1FC9", pid="0143"),
        ]
        scanning, release_scan = threading.Event(), threading.Event()

        def delayed_scan():
            scanning.set()
            if not release_scan.wait(5):
                raise OSError("test probe scan was not released")
            return {91: "JLinkGDBServerCL.exe"}

        self.addCleanup(release_scan.set)
        self.hub.probes = ProbeBook(delayed_scan, lambda: attached[:])
        invocation = self.hub.probes.start("jlink", "JLink.exe", 91, context="读取地址：0x20200000")
        self.hub.probes.append_output(invocation, "20200000 = 01020304\n")
        self.hub.probes.finish(invocation, 0)
        enumerator = patch("serial_bridge_ui.available_ports", return_value=[
            {"port": "COM3", "description": "USB-SERIAL CH340 (COM3)"},
            {"port": "COM7", "description": "MCU-Link VCom Port (COM7)"},
            {"port": "COM8", "description": "USB Serial Device (COM8)"},
        ])
        enumerator.start()
        self.addCleanup(enumerator.stop)
        terminal = Terminal(root, self.hub, self.port)
        self.assertTrue(scanning.wait(1))
        self.assertTrue(terminal.probe_scan_pending)
        workspace = terminal.workspace

        def wait_until(condition):
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                root.update()
                if condition():
                    return
                time.sleep(0.01)
            self.fail("Desktop state did not update before the deadline")

        self.assertTrue(terminal.mode_buttons["ai"].instate(("selected",)))
        self.assertFalse(terminal.connections_card.winfo_manager())
        terminal.mode_buttons["manual"].invoke()
        wait_until(lambda: "COM3 · USB-SERIAL CH340" in terminal.choose_port["values"])
        terminal.choose_port.set("COM3 · USB-SERIAL CH340")
        terminal._open()
        wait_until(lambda: workspace.docked == ("COM3",))
        self.assertEqual(terminal.ports.selection(), ("COM3",))
        self.assertEqual(terminal.send_target.get(), "发送目标：COM3 · USB-SERIAL CH340")
        terminal.choose_port.set("COM7 · MCU-Link VCom Port")
        terminal._open()
        wait_until(lambda: workspace.docked == ("COM3", "COM7"))
        self.assertEqual(terminal.ports.set("COM7", "设备"), "MCU-Link VCom Port")
        self.assertTrue(terminal.probe_scan_pending)
        release_scan.set()
        wait_until(lambda: terminal.calls.exists(invocation))
        terminal.calls.selection_set(invocation)
        terminal._show_call_details()
        details = terminal.call_details
        self.assertIn("读取地址：0x20200000", details.text.get("1.0", "end"))
        self.assertIn("20200000 = 01020304", details.text.get("1.0", "end"))
        self.assertIn("退出码 0", details.summary.get())
        terminal._switch_language()
        self.assertEqual(terminal.ports.heading("设备", "text"), "Device")
        self.assertEqual(terminal.ports.selection(), ("COM3",))
        self.assertEqual(terminal.calls.selection(), (invocation,))
        self.assertEqual(terminal.calls.set(invocation, "状态"), "Exited")
        self.assertIn("Exit code 0", details.summary.get())
        self.assertIn("20200000 = 01020304", details.text.get("1.0", "end"))
        self.assertEqual(self.hub.mode, "manual")
        terminal._switch_language()
        details.destroy()

        first, second = workspace.views["COM3"].log, workspace.views["COM7"].log
        terminal.send_input.insert(0, "local")
        terminal._send()
        wait_until(lambda: "COM3 TX (手动)  local" in first.get("1.0", "end")
                   and "COM3 RX  local" in first.get("1.0", "end"))
        self.assertEqual(workspace.views["COM3"].displayed_text(), "local\nlocal\n")
        terminal.show_timestamps.set(True)
        terminal.show_prefixes.set(True)
        terminal._update_log_display()
        terminal.display.set("HEX")
        terminal.mode_buttons["ai"].invoke()
        for control in (terminal.connections_card, terminal.log_controls, terminal.send_controls):
            self.assertFalse(control.winfo_manager())
        self.client.request("/open", data={"port": "COM8"})
        wait_until(lambda: workspace.docked == ("COM3", "COM7", "COM8"))
        self.client.request("/send", data={"port": "COM3", "data_b64": "aGVsbG8="})
        for fragment in (b"\x1b[1;", b"31mER", b"ROR", b"\x1b[0m ", b"WA", b"RN\r", b"\nPASS\n"):
            add_rx(self.hub.journal, "COM7", fragment)
        wait_until(lambda: "COM3 RX  localhello" in first.get("1.0", "end")
                   and "COM7 RX  PASS" in second.get("1.0", "end"))
        log = first.get("1.0", "end")
        log7 = second.get("1.0", "end")
        self.assertIn("COM3 TX (AI)  hello", log)
        self.assertIn("COM3 TX (手动)  local", log)
        self.assertEqual(log.count("COM3 RX  localhello"), 1)
        self.assertNotIn("COM7", log)
        self.assertNotIn("COM3", log7)
        self.assertEqual(log7.count("COM7 RX  ERROR WARN"), 1)
        self.assertNotIn("\x1b", log7)
        error = second.search("ERROR", "1.0", stopindex="end")
        self.assertIn("ansi-foreground-1", second.tag_names(error))
        self.assertIn("bold", second.tag_names(error))
        warning = second.search("WARN", error, stopindex="end")
        self.assertIn("warning", second.tag_names(warning))
        success = second.search("PASS", warning, stopindex="end")
        self.assertIn("success", second.tag_names(success))

        terminal.show_timestamps.set(False)
        terminal._update_log_display()
        self.assertIn("COM7 RX  ERROR WARN", workspace.views["COM7"].displayed_text())
        self.assertNotIn("[", workspace.views["COM7"].displayed_text())
        terminal.show_prefixes.set(False)
        terminal._update_log_display()
        self.assertEqual(workspace.views["COM7"].displayed_text(), "ERROR WARN\nPASS\n")
        exported = self.profile / "visible.log"
        with patch("serial_bridge_ui.filedialog.asksaveasfilename", return_value=str(exported)):
            terminal._save_log("COM7")
        wait_until(lambda: exported.is_file() and exported.read_text(encoding="utf-8") == "ERROR WARN\nPASS\n")
        terminal.show_timestamps.set(True)
        terminal.show_prefixes.set(True)
        terminal._update_log_display()
        self.assertEqual(second.get("1.0", "end"), log7)

        workspace.show_only("COM3")
        self.assertEqual(workspace.docked, ("COM3",))
        workspace.detach("COM7")
        view = workspace.views["COM7"]
        self.assertIn("MCU-Link", view.title())
        self.assertEqual(workspace.floating, {"COM7"})
        add_rx(self.hub.journal, "COM7", b"popup data\n")
        wait_until(lambda: "COM7 RX  popup data" in second.get("1.0", "end"))
        self.assertIn(log7.rstrip(), second.get("1.0", "end"))
        workspace.return_view("COM7", dock=True)
        self.assertEqual(workspace.docked, ("COM3", "COM7"))
        self.assertIs(workspace.views["COM7"].log, second)
        workspace.detach("COM7")
        root.tk.call(view.protocol("WM_DELETE_WINDOW"))
        self.assertEqual(workspace.docked, ("COM3",))
        self.assertFalse(workspace.floating)
        self.assertEqual(self.hub.connections()[1]["state"], "open")
        workspace.show_auto()
        self.assertEqual(workspace.docked, ("COM3", "COM7", "COM8"))

        styles = ttk.Style(root)
        light_card = styles.lookup("Card.TFrame", "background")
        light_console = first.cget("background")
        light_ansi = second.tag_cget("ansi-foreground-1", "foreground")
        light_icon = terminal.theme_button.cget("image")
        terminal.theme_button.invoke()
        self.assertNotEqual(styles.lookup("Card.TFrame", "background"), light_card)
        self.assertNotEqual(first.cget("background"), light_console)
        self.assertNotEqual(second.tag_cget("ansi-foreground-1", "foreground"), light_ansi)
        self.assertNotEqual(terminal.theme_button.cget("image"), light_icon)
        self.assertEqual(first.get("1.0", "end"), log)
        self.assertTrue(terminal.mode_buttons["ai"].instate(("selected",)))
        terminal.theme_button.invoke()
        self.assertEqual(styles.lookup("Card.TFrame", "background"), light_card)
        self.assertEqual(first.cget("background"), light_console)
        self.assertEqual(second.tag_cget("ansi-foreground-1", "foreground"), light_ansi)
        self.assertEqual(first.get("1.0", "end"), log)
        add_rx(self.hub.journal, "COM7", b"\x1b[31mold text")
        wait_until(lambda: "old text" in second.get("1.0", "end"))
        workspace.views["COM7"].clear_display(self.hub.journal.read()["cursor"])
        add_rx(self.hub.journal, "COM7", b"after clear\r\n")
        wait_until(lambda: "after clear" in second.get("1.0", "end"))
        at = second.search("after clear", "1.0")
        self.assertIn("ansi-foreground-1", second.tag_names(at))
        workspace.views["COM7"].clear_display(self.hub.journal.read()["cursor"], reset=True)
        add_rx(self.hub.journal, "COM7", b"after reset\r\n")
        wait_until(lambda: "after reset" in second.get("1.0", "end"))
        at = second.search("after reset", "1.0")
        self.assertNotIn("ansi-foreground-1", second.tag_names(at))
        self.assertIn(b"old text", event_bytes(self.hub.journal.read(after=0, port="COM7")["events"], "rx"))
        self.assertEqual(self.client.request("/probes")["devices"], attached)
        self.assertEqual(
            {terminal.devices.set(row, "VID:PID") for row in terminal.devices.get_children()},
            {"1366:0101", "1FC9:0143"},
        )
        self.assertIn({"pid": 91, "tool": "JLinkGDBServerCL.exe", "kind": "J-Link", "source": "detected"},
                      self.client.request("/probes")["processes"])
        pending = self.hub.probes.start("jlink", "JLinkGDBServerCL.exe", 91)
        self.hub.probes.progress(pending, "写入", None)
        terminal._show_probes(self.hub.probes.snapshot())
        self.assertIn("工具未报告百分比", terminal.download_detail.get())
        self.assertEqual(str(terminal.download_bar["mode"]), "indeterminate")
        self.assertEqual(terminal.download_bar.winfo_manager(), "pack")
        terminal.debug_buttons["hide"].invoke()
        self.assertNotIn(str(terminal.debug_pane), tuple(map(str, terminal.panes.panes())))
        self.assertFalse(terminal.download_bar.winfo_manager())
        self.hub.probes.progress(pending, "写入", 57)
        terminal._show_probes(self.hub.probes.snapshot())
        self.assertIn("57%", terminal.download_status.get())
        terminal.debug_restore.invoke()
        self.assertIn(str(terminal.debug_pane), tuple(map(str, terminal.panes.panes())))
        self.assertEqual(str(terminal.download_bar["mode"]), "determinate")
        self.assertEqual(float(str(terminal.download_bar["value"])), 57)
        self.hub.probes.finish(pending, 0)
        terminal._show_probes(self.hub.probes.snapshot())
        self.assertIn("下载完成", terminal.download_detail.get())
        self.assertFalse(terminal.download_bar.winfo_manager())
        before_language = workspace.views["COM7"].displayed_text()
        terminal._switch_language()
        self.assertIn("Download complete", terminal.download_detail.get())
        self.assertEqual(workspace.views["COM7"].displayed_text(), before_language)
        terminal.mode_buttons["manual"].invoke()
        for control in (terminal.connections_card, terminal.log_controls, terminal.send_controls):
            self.assertEqual(control.winfo_manager(), "pack")
        self.assertEqual(terminal.display.get(), "HEX")
        self.assertTrue(workspace.hex_display)
        self.assertEqual(terminal.calls.set(invocation, "退出码"), "0")

        attached.pop()
        deadline = time.monotonic() + 2
        while len(terminal.devices.get_children()) == 2 and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        self.assertEqual(
            [terminal.devices.set(row, "VID:PID") for row in terminal.devices.get_children()],
            ["1366:0101"],
        )


class TerminalLayoutTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(gc.collect)

    def private_workbench(self, *, dpi=None):
        root = tk.Tk()
        root.withdraw()
        root.attributes("-alpha", 0.0, "-disabled", 1)
        if dpi is not None:
            root.tk.call("tk", "scaling", dpi / 72)
        hub = SerialHub(loop_serial)
        self.addCleanup(hub.shutdown)
        self.addCleanup(root.destroy)

        def cancel_callbacks():
            for callback in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(callback)

        self.addCleanup(cancel_callbacks)
        with patch.object(Terminal, "_refresh_probes"), patch.object(Terminal, "_refresh_available"):
            app = Terminal(root, hub, 12345)
        app.next_port_scan = app.next_refresh = float("inf")
        return root, app

    def test_header_controls_fit_after_switching_language_at_minimum_width(self):
        root, app = self.private_workbench(dpi=120)
        root.deiconify()
        root.update()
        app.debug_buttons["hide"].invoke()
        width, height = root.minsize()
        root.geometry(f"{width}x{height}")
        root.update()
        app._switch_language()
        root.update()
        for widget in (*app.brand.winfo_children(), *app.settings.winfo_children()):
            self.assertTrue(widget.winfo_ismapped())
            self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
            self.assertGreaterEqual(widget.winfo_height(), widget.winfo_reqheight())

    def test_settings_buttons_align_and_keep_language_width_in_fullscreen(self):
        root, app = self.private_workbench(dpi=96)
        root.deiconify()
        root.update()
        width = app.language_button.winfo_width()
        self.assertEqual(width, app.fullscreen_button.winfo_width())
        app.debug_buttons["hide"].invoke()
        for fullscreen in (False, True, False):
            app._set_fullscreen(fullscreen)
            for language in ("zh", "en"):
                with self.subTest(fullscreen=fullscreen, language=language):
                    if app.locale.language != language:
                        app.language_button.invoke()
                    root.update()
                    controls = (app.language_button, app.fullscreen_button, app.theme_button, app.debug_restore)
                    self.assertTrue(all(control.winfo_ismapped() for control in controls))
                    self.assertEqual(len({(control.winfo_rooty(), control.winfo_height()) for control in controls}), 1)
                    self.assertEqual(app.language_button.winfo_width(), width)

    def test_combobox_corner_overlays_cover_the_arrow_side_without_blocking_it(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        root.attributes("-alpha", 0.0, "-disabled", 1)
        themes = WorkbenchThemes(root)
        field = ttk.Combobox(root, values=("Text", "HEX"), state="readonly")
        field.current(1)
        field.pack(padx=10, pady=10)
        root.deiconify()
        for palette in (LIGHT, DARK):
            with self.subTest(palette=palette):
                themes.use(palette)
                root.update()
                right, bottom = field.winfo_width() - 1, field.winfo_height() - 1
                self.assertTrue(field.identify(right, 0).endswith(".top_right"))
                self.assertTrue(field.identify(right, bottom).endswith(".bottom_right"))
                self.assertEqual(field.identify(right - 5, bottom // 2), "downarrow")
                self.assertEqual(field.get(), "HEX")

    def test_fullscreen_moves_controls_out_of_hidden_header_and_restores_window(self):
        root, app = self.private_workbench()
        root.geometry("1180x740+40+40")
        root.deiconify()
        root.update()
        original_geometry = root.geometry()
        app.debug_buttons["hide"].invoke()
        app.fullscreen_button.invoke()
        root.update()
        self.assertTrue(root.attributes("-fullscreen"))
        self.assertFalse(app.header.winfo_ismapped())
        self.assertEqual(app.settings.pack_info()["in"], app.status_bar)
        self.assertTrue(app.fullscreen_button.winfo_ismapped())
        self.assertTrue(app.theme_button.winfo_ismapped())
        self.assertTrue(app.debug_restore.winfo_ismapped())
        app.debug_restore.invoke()
        self.assertEqual(app.debug_state, "docked")
        app._exit_fullscreen()
        root.update()
        self.assertFalse(root.attributes("-fullscreen"))
        self.assertTrue(app.header.winfo_ismapped())
        self.assertEqual(app.settings.pack_info()["in"], app.header)
        self.assertEqual(root.geometry(), original_geometry)
        root.state("zoomed")
        root.update()
        app._toggle_fullscreen()
        root.update()
        app._toggle_fullscreen()
        root.update()
        self.assertEqual(root.state(), "zoomed")
        root.state("normal")
        root.update()
        self.assertEqual(root.geometry(), original_geometry)

    def test_log_text_theme_recolors_existing_and_new_lines_without_rewriting(self):
        root, app = self.private_workbench()
        workspace = app.workspace
        workspace.set_connections(("COM7",))
        view = workspace.views["COM7"]
        row = b'12:34:56.123 INFO if ready=true addr=0x20000000 value=-3.5 text="hello" // comment\n'
        add_rx(app.hub.journal, "COM7", row)
        add_rx(app.hub.journal, "COM7", b"\x1b[31mERROR\x1b[0m\n")
        workspace.poll()
        log = view.log
        for token, tag in (("12:34:56.123", "timestamp"), ("INFO", "info"), ("if", "keyword"),
                           ("ready", "field"), ("true", "literal"), ("0x20000000", "address"),
                           ("-3.5", "number"), ('"hello"', "string"), ("// comment", "comment"),
                           ("ERROR", "ansi-foreground-1")):
            with self.subTest(token=token):
                position = log.search(token, "1.0", stopindex="end")
                self.assertIn(tag, log.tag_names(position))
                self.assertTrue(log.tag_cget(tag, "foreground"))
        ansi = log.tag_cget("ansi-foreground-1", "foreground")

        menu = tk.Menu(root, tearoff=False)
        app._log_actions(menu, "COM7")
        themes = menu.nametowidget(menu.entrycget(2, "menu"))
        themes.invoke(1)
        self.assertFalse(log.tag_cget("address", "foreground"))
        self.assertEqual(log.tag_cget("ansi-foreground-1", "foreground"), ansi)
        self.assertEqual(view.displayed_text(), row.decode() + "ERROR\n")
        add_rx(app.hub.journal, "COM7", b"size=42\n")
        workspace.poll()
        themes.invoke(0)
        self.assertTrue(log.tag_cget("number", "foreground"))
        self.assertIn("number", log.tag_names(log.search("42", "3.0", stopindex="end")))
        self.assertEqual(view.displayed_text(), row.decode() + "ERROR\nsize=42\n")

    def test_sash_preview_uses_fixed_track_and_applies_size_only_on_release(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        root.attributes("-alpha", 0.0, "-disabled", 1)
        root.geometry("600x420")
        split = SplitWindow(root, sashwidth=8, borderwidth=0, proxybackground="#1764bd")
        first, second = ttk.Frame(split, width=160, height=160), ttk.Frame(split, width=160, height=160)
        split.pack(fill="both", expand=True)
        for pane in (first, second):
            split.add(pane, stretch="always", minsize=62)
        root.deiconify()
        for axis in ("horizontal", "vertical"):
            with self.subTest(axis=axis):
                split.configure(orient=axis)
                root.update()
                horizontal = axis == "horizontal"
                x, y = split.sash_coord(0)
                x, y = (x + 3, 60) if horizontal else (60, y + 3)
                extent = first.winfo_width if horizontal else first.winfo_height
                before, native_proxy = extent(), split.proxy_coord()
                split.event_generate("<ButtonPress-1>", x=x, y=y)
                root.update()
                self.assertTrue(split.guide.winfo_ismapped())
                track = split.guide.winfo_geometry()
                marker = split.guide.coords(split._marker)
                target_x, target_y = (x - 30, y) if horizontal else (x, y - 30)
                split.event_generate("<B1-Motion>", x=target_x, y=target_y)
                root.update()
                self.assertEqual(split.guide.winfo_geometry(), track)
                self.assertNotEqual(split.guide.coords(split._marker), marker)
                self.assertEqual(split.proxy_coord(), native_proxy)
                self.assertEqual(extent(), before)
                split.event_generate("<ButtonRelease-1>", x=target_x, y=target_y)
                root.update()
                self.assertFalse(split.guide.winfo_ismapped())
                self.assertEqual(extent(), before - 30)

    def test_debug_sash_previews_and_monitor_can_float_without_resizing_terminal(self):
        root = tk.Tk()
        root.withdraw()
        root.attributes("-alpha", 0.0, "-disabled", 1)
        hub = SerialHub(loop_serial)
        self.addCleanup(hub.shutdown)
        self.addCleanup(root.destroy)

        def cancel_callbacks():
            for callback in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(callback)

        self.addCleanup(cancel_callbacks)
        hub.probes = ProbeBook(lambda: {}, lambda: [])
        earlier = hub.probes.start("jlink", "JLink.exe")
        hub.probes.finish(earlier, 0)
        with patch("serial_bridge_ui.available_ports", return_value=[]), patch.object(Terminal, "_refresh_probes"):
            app = Terminal(root, hub, 12345)
            root.geometry("1500x820")
            root.deiconify()
            root.update()
            app._show_probes(hub.probes.snapshot())
            self.assertEqual(root.title(), "Agent Debugger Bridge")
            for button in app.mode_buttons.values():
                self.assertIs(button.master.master, app.console_heading)
            for button in app.debug_buttons.values():
                self.assertIs(button.master.master.master, app.debug_content)
                self.assertTrue(button.winfo_ismapped())
            self.assertFalse(app.debug_restore.winfo_manager())

            split = app.panes
            x = split.sash_coord(0)[0] + 3
            y = 60
            before = app.serial_pane.winfo_width()
            split.event_generate("<ButtonPress-1>", x=x, y=y)
            self.assertTrue(split.adjusting)
            for delta in (20, 45, 80):
                split.event_generate("<B1-Motion>", x=x - delta, y=y)
                root.update()
                self.assertEqual(app.serial_pane.winfo_width(), before)
            split.event_generate("<ButtonRelease-1>", x=x - 80, y=y)
            root.update()
            self.assertEqual(app.serial_pane.winfo_width(), before - 80)
            docked_width = app.debug_pane.winfo_width()

            app.calls.selection_set(earlier)
            table = app.calls
            root.withdraw()
            app.debug_buttons["float"].invoke()
            pane = app.debug_pane
            pane.attributes("-alpha", 0.0, "-disabled", 1)
            root.deiconify()
            pane.deiconify()
            root.update()
            self.assertNotIn(str(pane), tuple(map(str, split.panes())))
            self.assertIs(app.calls, table)
            self.assertEqual(table.selection(), (earlier,))
            self.assertEqual(pane.title(), "调试监控 - Agent Debugger Bridge")

            expanded_width = app.serial_pane.winfo_width()
            pane.geometry("620x560+75+95")
            root.update()
            pane.geometry("540x500+130+120")
            root.update()
            self.assertEqual(app.serial_pane.winfo_width(), expanded_width)

            app.debug_buttons["float"].invoke()
            root.update()
            self.assertEqual(app.debug_pane.winfo_width(), docked_width)
            self.assertEqual(table.selection(), (earlier,))
            root.withdraw()
            app._float_debug()
            root.tk.call(pane.protocol("WM_DELETE_WINDOW"))
            self.assertEqual(app.debug_state, "hidden")
            self.assertEqual(app.debug_restore_text.get(), "恢复调试")
            self.assertTrue(app.debug_restore.winfo_manager())
            latest = hub.probes.start("jlink", "JLink.exe")
            hub.probes.finish(latest, 7)
            app._show_probes(hub.probes.snapshot())
            self.assertFalse(table.exists(latest))
            root.deiconify()
            app.debug_restore.invoke()
            root.update()
            self.assertEqual(table.set(latest, "退出码"), "7")
            self.assertEqual(app.debug_pane.winfo_width(), docked_width)
            self.assertFalse(app.debug_restore.winfo_manager())

    def test_call_table_refresh_changes_only_the_updated_row(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        view = StatusTable(root, columns=("state",))
        rows = {str(i): ("已退出",) for i in range(100)}
        view.show_rows(rows)
        view.selection_set("42")
        with patch.object(view, "item", wraps=view.item) as item, patch.object(view, "move", wraps=view.move) as move:
            view.show_rows({**rows, "15": ("运行中",)})
            item.assert_called_once_with("15", values=("运行中",))
            move.assert_not_called()
        self.assertEqual(view.set("15", "state"), "运行中")
        self.assertEqual(view.selection(), ("42",))

    def test_flasher_buttons_remain_visible_at_minimum_size_with_long_filename(self):
        root = tk.Tk()
        root.withdraw()
        root.attributes("-alpha", 0.0, "-disabled", 1)
        hub = SerialHub()
        self.addCleanup(hub.shutdown)
        self.addCleanup(root.destroy)
        root.tk.call("tk", "scaling", 192 / 72)
        style_workbench(root, LIGHT)
        flasher = FlashWindow(root, hub, None, None, LIGHT, str(ASSETS / "serial_bridge.ico"))
        flasher.attributes("-alpha", 0.0, "-disabled", 1)
        width, height = flasher.minsize()
        flasher.geometry(f"{width}x{height}")
        flasher.file_label.set("long-firmware-image-" * 8 + "cm7.axf")
        flasher.preview_label.set("BIN · 33,554,432 B 数据 · 第 16384/16384 页 · 文件偏移（下载前须填有效地址）")
        flasher.bar.grid()
        root.deiconify()
        flasher.deiconify()
        root.update()
        for language in ("zh", "en"):
            if language == "en":
                flasher.locale.switch()
                flasher.refresh_language()
                root.update()
                width, height = flasher.minsize()
                flasher.geometry(f"{width}x{height}")
                root.update()
                self.assertIn("Firmware flasher", flasher.title())
            for widget in (flasher.choose_image, flasher.first_page, flasher.last_page,
                           flasher.jump_field, flasher.jump_button, flasher.write_button):
                with self.subTest(language=language, widget=widget):
                    x = widget.winfo_rootx() - flasher.winfo_rootx()
                    y = widget.winfo_rooty() - flasher.winfo_rooty()
                    self.assertTrue(widget.winfo_ismapped())
                    self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                    self.assertGreaterEqual(widget.winfo_height(), widget.winfo_reqheight())
                    self.assertLessEqual(x + widget.winfo_width(), flasher.winfo_width())
                    self.assertLessEqual(y + widget.winfo_height(), flasher.winfo_height())

    def test_new_docked_terminals_split_evenly_and_keep_dragged_position(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        root.attributes("-alpha", 0.0, "-disabled", 1)
        root.geometry("901x601")
        workspace = TerminalWorkspace(root, root, Journal(), LIGHT, ("Segoe UI", 10),
                                      6, "", lambda _port: None, lambda *_: None)
        workspace.pack(fill="both", expand=True)
        root.deiconify()

        one, two = "COM39", "COM40"
        workspace.set_connections((one,))
        root.update_idletasks()
        workspace.set_connections((one, two))
        root.update_idletasks()
        first, second = workspace.views[one], workspace.views[two]
        self.assertGreater(first.winfo_height(), 62)
        self.assertLessEqual(abs(first.winfo_height() - second.winfo_height()), 1)
        self.assertLess(first.winfo_rooty(), second.winfo_rooty())

        x, y = workspace.split.sash_coord(0)
        workspace.split.sash_place(0, x, y + 72)
        root.update_idletasks()
        dragged = workspace.split.sash_coord(0)
        self.assertNotEqual(dragged, (x, y))
        workspace.set_connections((one, two))
        root.update_idletasks()
        self.assertEqual(workspace.split.sash_coord(0), dragged)

        workspace.axis.set("horizontal")
        workspace._layout()
        root.update_idletasks()
        self.assertGreater(first.winfo_width(), 62)
        self.assertLessEqual(abs(first.winfo_width() - second.winfo_width()), 1)
        self.assertLess(first.winfo_rootx(), second.winfo_rootx())
        self.assertIs(workspace.views[one], first)
        self.assertIs(workspace.views[two], second)

    def test_window_moves_defer_paint_without_falling_behind_the_journal(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        root.attributes("-alpha", 0.0, "-disabled", 1)
        root.geometry("901x601+50+50")
        journal = Journal(capacity=8)
        workspace = TerminalWorkspace(root, root, journal, LIGHT, ("Segoe UI", 10),
                                      6, "", lambda _port: None, lambda *_: None)
        workspace.pack(fill="both", expand=True)
        workspace.set_connections(("COM39", "COM40"))
        with patch("terminal_workspace.monotonic", return_value=10.0) as clock:
            root.deiconify()
            root.update()
            first, second = workspace.views["COM39"], workspace.views["COM40"]
            for index in range(16):
                clock.return_value += 0.02
                root.geometry(f"+{80 + index * 5}+50")
                root.update()
                self.assertTrue(workspace.root_motion.active)
                add_rx(journal, "COM39", f"准备\U0001f600 INFO first {index:02}\n".encode())
                add_rx(journal, "COM40", f"second {index:02}\n".encode())
                workspace.poll()
                self.assertEqual(first.displayed_text(), "")
                self.assertEqual(second.displayed_text(), "")

            self.assertGreater(journal.read(after=0)["dropped"], 0)
            clock.return_value += 0.2
            while workspace.poll():
                pass
        self.assertEqual(first.displayed_text().splitlines(), [f"准备\U0001f600 INFO first {i:02}" for i in range(16)])
        self.assertEqual(second.displayed_text().splitlines(), [f"second {i:02}" for i in range(16)])
        at = first.log.search("INFO", "1.0", stopindex="end")
        self.assertIn("info", first.log.tag_names(at))
        self.assertNotIn("info", first.log.tag_names(f"{at}+4c"))


class SerialEdgeTests(unittest.TestCase):
    def test_slow_driver_does_not_block_status_or_opening_a_different_port(self):
        started, release = threading.Event(), threading.Event()

        def factory(**options):
            if options["port"] == "COM3":
                started.set()
                if not release.wait(5):
                    raise OSError("test serial driver was not released")
            return loop_serial(**options)

        hub = SerialHub(factory)
        self.addCleanup(hub.shutdown)
        with ThreadPoolExecutor(max_workers=2) as pool:
            slow = pool.submit(hub.open, "COM3", Settings(), "ai")
            try:
                self.assertTrue(started.wait(1))
                self.assertEqual(pool.submit(hub.connections).result(timeout=1), [])
                other = pool.submit(hub.open, "COM7", Settings(), "ai")
                self.assertEqual(other.result(timeout=1)["port"], "COM7")
                with self.assertRaisesRegex(BridgeError, "正在打开"):
                    hub.open("COM3", Settings(), "ai")
            finally:
                release.set()
            self.assertEqual(slow.result(timeout=2)["port"], "COM3")
        self.assertEqual([row["port"] for row in hub.connections()], ["COM3", "COM7"])

    def test_filtered_reads_page_without_skipping_and_report_truncation(self):
        journal = Journal(capacity=3)
        for port in ("COM3", "COM7", "COM7", "COM3", "COM3"):
            journal.add(port, "rx", "serial")
        first = journal.read(after=0, port="COM3", limit=1)
        self.assertEqual(first["dropped"], 2)
        self.assertEqual([event["seq"] for event in first["events"]], [4])
        second = journal.read(after=first["cursor"], port="COM3", limit=1)
        self.assertEqual([event["seq"] for event in second["events"]], [5])
        self.assertEqual(second["dropped"], 0)

    def test_device_removal_is_visible_and_releases_port(self):
        class RemovedDevice:
            closed = False

            @property
            def in_waiting(self):
                raise serial.SerialException("device removed")

            def close(self):
                self.closed = True

        device = RemovedDevice()
        hub = SerialHub(lambda **_: device)
        self.addCleanup(hub.shutdown)
        hub.open("COM6", Settings(), "ai")
        report = hub.journal.read(after=1, wait=2)
        hub.shutdown()
        errors = [event for event in report["events"] if event["type"] == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("device removed", errors[0]["message"])
        self.assertEqual(hub.connections()[0]["state"], "error")
        self.assertTrue(device.closed)


class TerminalOutputTests(unittest.TestCase):
    def test_partial_text_stays_separate_by_port_and_flushes_on_close(self):
        journal = Journal()
        for port, fragment in (
            ("COM40", b"\x00hel"), ("COM39", b"other\n"), ("COM40", b"lo world.\r"),
            ("COM40", b"\nRT11"), ("COM40", b"80> "),
            ("COM40", b"\x1b]0;ignored title"), ("COM40", b"\x07ready"),
        ):
            add_rx(journal, port, fragment)
        output = TerminalOutput()
        rendered = [row for event in journal.read(after=0)["events"] for row in output.feed(event)]

        def contents(rows):
            return [(row.port, "".join(text for text, _ in row.runs)) for row in rows]

        self.assertEqual(contents(rendered), [("COM39", "other"), ("COM40", "hello world.")])
        self.assertEqual(contents(output.pending()), [("COM40", "RT1180> ready")])
        journal.add("COM40", "closed", "ai")
        closed = list(output.feed(journal.read(after=7)["events"][0]))
        self.assertEqual(contents(closed), [("COM40", "RT1180> ready"), ("COM40", "")])
        self.assertEqual(output.pending(), [])

    def test_hex_groups_the_same_raw_bytes_across_reads(self):
        journal = Journal()
        data = bytes(range(17)) + b"\x1b\xff"
        for offset in range(0, len(data), 3):
            add_rx(journal, "COM40", data[offset:offset + 3])
        output = TerminalOutput(hex_display=True)
        completed = [row for event in journal.read(after=0)["events"] for row in output.feed(event)]
        rows = ["".join(text for text, _ in row.runs) for row in completed + output.pending()]
        self.assertEqual(rows, [data[:16].hex(" ").upper(), data[16:].hex(" ").upper()])


class LoggingTests(unittest.TestCase):
    def test_auto_capture_separates_ports_and_flushes_partial_text_on_stop(self):
        with tempfile.TemporaryDirectory() as output:
            journal = Journal()
            add_rx(journal, "COM39", b"earlier\n")
            capture = AutoLog(journal, output, LogDisplay(False, False), lambda *_: None)
            try:
                journal.add("COM39", "opened", "ai")
                add_rx(journal, "COM39", b"\x1b[31mfirst")
                add_rx(journal, "COM39", b"\x1b[0m\r\n")
                add_rx(journal, "COM40", "终端提示> ".encode())
                capture.stop()
                add_rx(journal, "COM39", b"after stop\n")
                capture.wait()
                self.assertEqual((capture.directory / "COM39.log").read_text(encoding="utf-8"), "first\n")
                self.assertEqual((capture.directory / "COM40.log").read_text(encoding="utf-8"), "终端提示> \n")
            finally:
                capture.stop()
                capture.wait()


class FlashImageTests(unittest.TestCase):
    def test_downloader_details_record_original_image_address_and_vendor_result(self):
        hub = SerialHub()
        self.addCleanup(hub.shutdown)
        with tempfile.TemporaryDirectory() as output:
            path = Path(output) / "original-firmware.bin"
            path.write_bytes(b"test")
            job = FlashJob.create("jlink", "TARGET", "TEST123", read_image(path), "0x28000000")
            vendor = [sys.executable, "-c", "print('Programming flash 37%'); print('Verifying image')"]
            ids = []
            with patch("flash_tools.resolve", return_value=Path(sys.executable)), \
                 patch.object(FlashJob, "command", return_value=vendor):
                self.assertEqual(download(hub, job, ids.append), 0)
            details = hub.probes.details(ids[0])
            self.assertIn("original-firmware.bin", details["context"])
            self.assertIn("0x28000000 – 0x28000003", details["context"])
            self.assertIn("TEST123", details["context"])
            self.assertEqual(details["output"], "Programming flash 37%\nVerifying image\n")
            self.assertEqual(details["progress"], {"phase": "校验", "percent": None})

    def test_bin_requires_explicit_address_and_stages_safe_vendor_arguments(self):
        with tempfile.TemporaryDirectory() as output:
            root = Path(output)
            path = root / "binary.bin"
            path.write_bytes(b"\x10\x20\x30\x40")
            image = read_image(path)
            with self.assertRaises(BridgeError):
                image.load_regions("")
            with self.assertRaisesRegex(BridgeError, "32 位"):
                image.load_regions("0xFFFFFFFE")
            for kind in ("jlink", "pyocd", "linkserver"):
                target = "MIMXRT1189:MIMXRT1180-EVK" if kind == "linkserver" else "MIMXRT1189XXX8_M7"
                job = FlashJob.create(kind, target, "ABC123", image, "0x28000000")
                self.assertEqual(job.regions, (Region(0x28000000, 0x28000004),))
                args = job.command(Path("vendor.exe"), root)
                self.assertEqual((root / "image.bin").read_bytes(), image.data)
                self.assertNotIn("--erase-all", args)
                if kind == "jlink":
                    self.assertIn("-ExitOnError", args)
                    self.assertEqual((root / "download.jlink").read_text(encoding="ascii"),
                                     "loadfile image.bin 0x28000000\nexit\n")
                else:
                    self.assertIn("0x28000000", args)
                    self.assertIn("--no-reset", args)
                    self.assertIn("auto_unlock=false" if kind == "pyocd" else "none", args)

    def test_hex_loads_sparse_addresses_and_rejects_bad_checksum(self):
        with tempfile.TemporaryDirectory() as output:
            path = Path(output) / "sparse.mcs"
            path.write_bytes(b":020000042800D2\n:020010001122BB\n:02002000334467\n:00000001FF\n")
            image = read_image(path)
            self.assertEqual(image.load_regions(""), (Region(0x28000010, 0x28000012), Region(0x28000020, 0x28000022)))
            self.assertEqual(list(ImagePreview(image).rows(0)),
                             [(0x28000010, b"\x11\x22"), (0x28000020, b"\x33\x44")])
            with self.assertRaisesRegex(BridgeError, "数据区"):
                ImagePreview(image).page_at(0x28000012)
            path.write_bytes(image.data.replace(b"1122BB", b"1122AA"))
            with self.assertRaisesRegex(BridgeError, "校验和"):
                read_image(path)

    def test_axf_previews_physical_load_segment_and_rejects_truncation(self):
        with tempfile.TemporaryDirectory() as output:
            path = Path(output) / "demo.axf"
            ident = b"\x7fELF\x01\x01\x01" + bytes(9)
            header = struct.pack("<16sHHIIIIIHHHHHH", ident, 2, 40, 1, 0, 52, 0, 0, 52, 32, 2, 0, 0, 0)
            first = struct.pack("<IIIIIIII", 1, 116, 0x20400000, 0x28000100, 3, 5, 5, 4)
            second = struct.pack("<IIIIIIII", 1, 119, 0x20500000, 0x28001000, 4, 8, 5, 4)
            path.write_bytes(header + first + second + b"elfnext")
            image = read_image(path)
            self.assertEqual(image.load_regions(""), (Region(0x28000100, 0x28000103), Region(0x28001000, 0x28001004)))
            self.assertEqual(list(ImagePreview(image).rows(0)),
                             [(0x28000100, b"elf"), (0x28001000, b"next")])
            path.write_bytes(image.data[:-1])
            with self.assertRaisesRegex(BridgeError, "不完整"):
                read_image(path)

    def test_srec_aliases_and_pyocd_conversion_preserve_sparse_data_and_entry(self):
        def record(kind, width, address, payload=b""):
            body = bytes([width + len(payload) + 1]) + address.to_bytes(width, "big") + payload
            return f"S{kind}".encode("ascii") + (body + bytes([~sum(body) & 0xFF])).hex().upper().encode() + b"\n"

        with tempfile.TemporaryDirectory() as output:
            root = Path(output)
            data = (record(1, 2, 0x0010, b"A") + record(2, 3, 0x018000, b"BC")
                    + record(3, 4, 0x2800FFFE, b"CDEF") + record(5, 2, 3) + record(7, 4, 0x2800FFFE))
            expected = [(0x0010, b"A"), (0x018000, b"BC"), (0x2800FFFE, b"CDEF")]
            for suffix in ("mot", "srec", "s19", "s28", "s37", "s"):
                with self.subTest(suffix=suffix):
                    path = root / f"demo.{suffix}"
                    path.write_bytes(data)
                    self.assertEqual(list(ImagePreview(read_image(path)).rows(0)), expected)
            image = read_image(path)
            job = FlashJob.create("pyocd", "TARGET", "ABC", image, "")
            args = job.command(Path("pyocd.exe"), root)
            self.assertEqual(args[args.index("--format") + 1], "hex")
            converted = read_image(root / "image.hex")
            self.assertEqual(converted.regions, image.regions)
            self.assertEqual(b"".join(block.data for block in converted.blocks), b"ABCCDEF")
            self.assertIn(b":040000052800FFFE", (root / "image.hex").read_bytes())
            FlashJob.create("jlink", "TARGET", "ABC", image, "").command(Path("JLink.exe"), root)
            self.assertEqual((root / "image.srec").read_bytes(), data)
            path.write_bytes(data[:11] + b"FF" + data[13:])
            with self.assertRaisesRegex(BridgeError, "Motorola S-record"):
                read_image(path)

    def test_ti_txt_converts_for_every_backend_without_filling_gaps(self):
        with tempfile.TemporaryDirectory() as output:
            root = Path(output)
            path = root / "firmware.txt"
            path.write_bytes(b"@28000010\r\nAB CD\r\n@28000030\r\nFF 90\r\nq\r\n")
            image = read_image(path)
            self.assertEqual(image.load_regions(""), (Region(0x28000010, 0x28000012),
                                                       Region(0x28000030, 0x28000032)))
            for kind in ("jlink", "pyocd", "linkserver"):
                with self.subTest(kind=kind):
                    job = FlashJob.create(kind, "TARGET", "XYZ", image, "")
                    args = job.command(Path("vendor.exe"), root)
                    converted = read_image(root / "image.hex")
                    self.assertEqual(converted.regions, image.regions)
                    self.assertEqual(list(ImagePreview(converted).rows(0)), list(ImagePreview(image).rows(0)))
                    self.assertNotIn("--addr", args)
                    self.assertNotIn("--base-address", args)
            path.write_bytes(b"@28000010\nAB CD\n")
            with self.assertRaisesRegex(BridgeError, "q 结束"):
                read_image(path)

    def test_raw_preview_reads_every_page_and_can_locate_the_final_byte(self):
        with tempfile.TemporaryDirectory() as output:
            path = Path(output) / "large.raw"
            data = bytes(range(256)) * 29 + b"END"
            path.write_bytes(data)
            image = read_image(path)
            preview = ImagePreview(image)
            self.assertGreater(preview.page_count, 1)
            addr = 0x28000000
            rows = [row for page in range(preview.page_count) for row in preview.rows(page, base=addr)]
            self.assertEqual(rows[0][0], addr)
            self.assertEqual(b"".join(payload for _, payload in rows), data)
            self.assertEqual(preview.page_at(addr + len(data) - 1, base=addr), preview.page_count - 1)
            self.assertEqual(list(preview.rows(preview.page_count - 1, base=addr))[-1],
                             (addr + len(data) - 3, b"END"))

    def test_percentage_comes_from_vendor_output_not_inferred(self):
        stage = parse_progress("Programming flash")
        self.assertEqual(stage, DownloadProgress("写入", None))
        self.assertEqual(parse_progress("[#####   ] 68%", stage), DownloadProgress("写入", 68))
        self.assertEqual(parse_progress("Verifying image", stage), DownloadProgress("校验", None))
        self.assertIsNone(parse_progress("Build finished with no download status"))
        self.assertIsNone(parse_progress("J-Link: Flash download: Total: 8.125s (Erase, Program, Verify)"))


class ProbeToolTests(unittest.TestCase):
    def test_verbose_debug_output_keeps_a_bounded_tail_and_counts_discarded_text(self):
        book = ProbeBook(lambda: {91: "JLink.exe"}, lambda: [])
        verbose = book.start("jlink", "JLink.exe", 91, context="verbose job")
        other = book.start("jlink", "JLink.exe", 91, context="other job")
        book.append_output(verbose, "first line\n")
        for _ in range(40):
            book.append_output(verbose, "x" * 2048)
        book.append_output(verbose, "\nlast line")
        book.append_output(other, "separate output")
        details = book.details(verbose)
        self.assertEqual(len(details["output"]), 65536)
        self.assertTrue(details["output"].endswith("\nlast line"))
        self.assertEqual(details["discarded"], 40 * 2048 + len("first line\n\nlast line") - 65536)
        self.assertEqual(book.details(other)["output"], "separate output")

    def test_jlink_download_recognition_excludes_read_only_scripts_and_help(self):
        with tempfile.TemporaryDirectory() as output:
            script = Path(output) / "job.jlink"
            args = ["-NoGui", "1", "-CommandFile", str(script)]
            script.write_text("/*\nloadfile ignored.hex\n*/\n// loadbin ignored.bin 0x0\nmem 0 4\n", encoding="utf-8")
            self.assertFalse(is_download("jlink", args))
            script.write_text('  LoadFile "app image.out"\nexit\n', encoding="utf-8-sig")
            self.assertTrue(is_download("jlink", args))
            self.assertFalse(is_download("jlink", ["-?", *args]))
            self.assertTrue(is_download("linkserver", ["flash", "DEVICE", "load", "app.hex"]))
            self.assertFalse(is_download("linkserver", ["flash", "DEVICE", "verify", "app.hex"]))

    def test_jlink_resolution_never_confuses_java_with_segger(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            java = root / "Java"
            segger = root / "SEGGER" / "JLink"
            java.mkdir()
            segger.mkdir(parents=True)
            java_exe, commander = java / "jlink.exe", segger / "JLink.exe"
            java_exe.touch()
            commander.touch()
            (segger / "JLinkARM.dll").touch()
            with patch.dict(os.environ, {"ProgramFiles": str(root), "PATH": str(java),
                                         "SERIAL_BRIDGE_JLINK": str(java_exe)}):
                with self.assertRaisesRegex(BridgeError, "有效"):
                    resolve("jlink")
                del os.environ["SERIAL_BRIDGE_JLINK"]
                self.assertEqual(resolve("jlink"), commander)


class UsbProbeTests(unittest.TestCase):
    def test_lists_physical_probes_without_counting_composite_interfaces(self):
        names = {
            r"USB\VID_1366&PID_0101\A": ("J-Link", "J-Link driver"),
            r"USB\VID_1FC9&PID_0143\B": ("MCU-LINK CMSIS-DAP", "USB Composite Device"),
            r"USB\VID_1FC9&PID_0143&MI_00\C": ("MCU-LINK CMSIS-DAP", ""),
            r"USB\VID_1FC9&PID_0143&MI_02\D": ("VCOM", "MCU-Link VCom Port"),
            r"USB\VID_0D28&PID_0204\E": ("mbed CMSIS-DAP", ""),
            r"USB\VID_1234&PID_0001\F": ("Keyboard", "USB Input Device"),
        }
        probes = find_debug_probes(names, names.get)
        self.assertEqual(
            [(probe["kind"], probe["vid"], probe["pid"]) for probe in probes],
            [("CMSIS-DAP", "1FC9", "0143"), ("DAPLink", "0D28", "0204"), ("J-Link", "1366", "0101")],
        )

    def test_usb_scan_error_is_independent_of_process_status(self):
        def unavailable():
            raise OSError("PnP unavailable")

        snapshot = ProbeBook(lambda: {91: "JLinkGDBServerCL.exe"}, unavailable).snapshot()
        self.assertEqual(snapshot["devices"], [])
        self.assertIn("PnP unavailable", snapshot["device_scan_error"])
        self.assertIsNone(snapshot["scan_error"])
        self.assertEqual(snapshot["processes"][0]["kind"], "J-Link")


if __name__ == "__main__":
    unittest.main()
