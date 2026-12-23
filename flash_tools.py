import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from flash_image import FlashImage, Region
from probe_runner import run_managed, vendor_dll_search
from probe_tools import resolve
from serial_hub import BridgeError


BACKENDS = {"jlink": "J-Link Commander", "pyocd": "pyOCD (CMSIS-DAP / DAPLink)",
            "linkserver": "LinkServer (MCU-Link)"}
JLINK_TARGETS = ("MIMXRT1189XXX8_M7", "MIMXRT1189XXX8_M33")


def describe_ranges(regions, limit, *, more="另有 {count} 个加载区域"):
    lines = [f"0x{region.start:08X} – 0x{region.end - 1:08X}  ({region.end - region.start:,} B)"
             for region in regions[:limit]]
    if len(regions) > limit:
        lines.append(more.format(count=len(regions) - limit))
    return "\n".join(lines)


def _catalog_text(command):
    try:
        with vendor_dll_search():
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                                       text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        raise BridgeError(f"无法启动厂商设备列表命令：{exc}") from exc
    try:
        stdout, stderr = process.communicate(timeout=20)
    except subprocess.TimeoutExpired as exc:
        process.terminate()
        process.communicate()
        raise BridgeError("厂商设备列表命令超时。") from exc
    if process.returncode:
        raise BridgeError(f"读取设备列表失败（{process.returncode}）：{(stderr or stdout).strip()[-300:]}")
    return stdout


def devices(kind):
    if kind == "jlink":
        return JLINK_TARGETS
    exe = str(resolve(kind))
    if kind == "pyocd":
        stdout = _catalog_text([exe, "json", "--no-config", "--targets"])
        try:
            targets = json.loads(stdout)["targets"]
            return tuple(sorted({item["name"] for item in targets if item["name"]}))
        except (ValueError, KeyError, TypeError) as exc:
            raise BridgeError("pyOCD 返回的设备列表格式无效。") from exc
    if kind == "linkserver":
        rows = _catalog_text([exe, "devices"]).splitlines()
        for i, line in enumerate(rows):
            header = re.match(r"\s*Family\s+(Device)\s+(Board)\s+(Cores)\b", line)
            if header:
                start, middle, end = (header.start(column) for column in (1, 2, 3))
                choices = []
                for row in rows[i + 2:]:
                    chip = row[start:middle].strip()
                    board = row[middle:end].strip()
                    if chip:
                        choices.append(f"{chip}:{board}" if board and board != "-" else chip)
                return tuple(sorted(set(choices), key=str.casefold))
        raise BridgeError("无法识别 LinkServer 的设备列表。")
    raise BridgeError("未知下载后端。")


@dataclass(frozen=True, slots=True)
class FlashJob:
    kind: str
    target: str
    probe: str
    image: FlashImage
    regions: tuple[Region, ...]

    @classmethod
    def create(cls, kind, target, probe, image, address):
        target, probe = target.strip(), probe.strip()
        if kind not in BACKENDS:
            raise BridgeError("请选择下载后端。")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:+ /-]{0,159}", target):
            raise BridgeError("请选择或输入厂商工具识别的目标设备名称。")
        if probe and not re.fullmatch(r"#?[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}", probe):
            raise BridgeError("探针标识格式无效。")
        if kind != "linkserver" and probe.startswith("#"):
            raise BridgeError("只有 LinkServer 支持用 # 加编号选择探针。")
        return cls(kind, target, probe, image, image.load_regions(address))

    def command(self, exe, directory):
        convert = self.image.kind == "ti-txt" or (self.image.kind == "srec" and self.kind == "pyocd")
        file_format = "hex" if convert else self.image.kind
        image_name = f"image.{file_format}"
        address = f"0x{self.regions[0].start:08X}" if self.image.kind == "bin" else None
        if convert:
            with (directory / image_name).open("wb") as stream:
                stream.writelines(self.image.intel_hex())
        else:
            (directory / image_name).write_bytes(self.image.data)
        exe = str(exe)
        if self.kind == "jlink":
            load = f"loadfile {image_name}" + (f" {address}" if address else "")
            (directory / "download.jlink").write_text(f"{load}\nexit\n", encoding="ascii")
            probe = ["-USB", self.probe] if self.probe else []
            return [exe, *probe, "-Device", self.target, "-If", "SWD", "-Speed", "4000", "-AutoConnect", "1",
                    "-NoGui", "1", "-ExitOnError", "1", "-CommandFile", "download.jlink"]
        if self.kind == "pyocd":
            probe = ["--uid", self.probe] if self.probe else []
            base = ["--base-address", address] if address else []
            return [exe, "load", "--no-config", "--no-wait", "-O", "auto_unlock=false", "--target", self.target, *probe,
                    "--erase", "sector", "--no-reset", "--format", file_format, *base, image_name]
        probe = ["--probe", self.probe] if self.probe else []
        base = ["--addr", address] if address else []
        return [exe, "flash", "--update-mode", "none", *probe, self.target,
                "load", "--no-reset", *base, image_name]


def download(hub, job, on_reserved):
    exe = resolve(job.kind)
    if not job.probe:
        devices = hub.probes.snapshot()
        kinds = {
            "jlink": ("J-Link",),
            "pyocd": ("J-Link", "DAPLink", "CMSIS-DAP"),
            "linkserver": ("DAPLink", "CMSIS-DAP"),
        }[job.kind]
        count = sum(device["kind"] in kinds for device in devices["devices"])
        if devices["device_scan_error"] or count != 1:
            raise BridgeError("无法确认唯一可用探针，请明确指定探针序列号或编号。")
    try:
        with tempfile.TemporaryDirectory(prefix="serial-bridge-flash-") as name:
            directory = Path(name)
            command = job.command(exe, directory)
            size = sum(region.end - region.start for region in job.regions)
            context = (f"设备：{job.target}\n探针：{job.probe or '自动选择'}\n"
                       f"原始镜像：{job.image.name}（{job.image.kind.upper()}，加载 {size:,} 字节）\n"
                       f"计划加载地址：\n{describe_ranges(job.regions, 16)}")
            return run_managed(hub.probes, job.kind, command, cwd=directory, interactive=False, flash=True,
                               on_reserved=on_reserved, context=context)
    except OSError as exc:
        raise BridgeError(f"无法准备下载镜像：{exc}") from exc
