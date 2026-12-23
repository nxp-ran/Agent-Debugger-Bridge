import os
import re
from pathlib import Path

from serial_hub import BridgeError


EXECUTABLES = {"jlink": "JLink.exe", "pyocd": "pyocd.exe", "linkserver": "LinkServer.exe"}


def _versioned(parent, prefix):
    return sorted(parent.glob(f"{prefix}*"),
                  key=lambda path: tuple(map(int, re.findall(r"\d+", path.name))), reverse=True)


def _candidates(kind):
    program_files = [Path(os.environ[key]) for key in ("ProgramFiles", "ProgramFiles(x86)") if key in os.environ]
    if kind == "jlink":
        for folder in program_files:
            segger = folder / "SEGGER"
            for path in (segger / "JLink", *_versioned(segger, "JLink_")):
                yield path / EXECUTABLES[kind]
    elif kind == "linkserver":
        vendor_roots = [folder / "NXP" for folder in program_files]
        vendor_roots.append(Path(os.environ.get("SystemDrive", "C:") + "\\") / "NXP")
        for vendor in vendor_roots:
            for path in _versioned(vendor, "LinkServer"):
                yield path / EXECUTABLES[kind]
                yield path / "bin" / EXECUTABLES[kind]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        directory = Path(os.path.expandvars(entry.strip('"')))
        if directory.is_absolute():
            yield directory / EXECUTABLES[kind]
    if kind == "pyocd" and "LOCALAPPDATA" in os.environ:
        python = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Python"
        for path in _versioned(python, "Python"):
            yield path / "Scripts" / EXECUTABLES[kind]


def _matches(kind, path):
    if not path.is_absolute() or path.name.casefold() != EXECUTABLES[kind].casefold() or not path.is_file():
        return False
    # The JDK also ships jlink.exe; only a Commander beside SEGGER's DLL is valid.
    return kind != "jlink" or any(path.with_name(name).is_file() for name in ("JLinkARM.dll", "JLink_x64.dll"))


def resolve(kind, override=None):
    setting = f"SERIAL_BRIDGE_{kind.upper()}"
    configured = override if override is not None else os.environ.get(setting)
    if configured is not None:
        path = Path(configured)
        if not _matches(kind, path):
            raise BridgeError(f"{setting} / --exe 必须指向有效的 {EXECUTABLES[kind]} 绝对路径。")
        return path
    for path in _candidates(kind):
        if _matches(kind, path):
            return path
    raise BridgeError(f"未找到 {EXECUTABLES[kind]}。请安装厂商工具，或指定 {setting} / --exe。")


def discover():
    tools = {}
    for kind in EXECUTABLES:
        try:
            tools[kind] = dict(path=str(resolve(kind)), error=None)
        except BridgeError as exc:
            tools[kind] = dict(path=None, error=str(exc))
    return tools
