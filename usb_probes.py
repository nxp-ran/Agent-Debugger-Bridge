import ctypes
import re
import uuid
from ctypes import wintypes


_USB_DEVICE = re.compile(r"USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})\\[^\\]+", re.I)
_KNOWN_PROBES = {
    ("1366", "0101"): ("J-Link", "SEGGER J-Link"),
    ("0D28", "0204"): ("DAPLink", "Arm DAPLink"),
    ("1FC9", "0090"): ("CMSIS-DAP", "NXP LPC-Link2"),
    ("1FC9", "0143"): ("CMSIS-DAP", "NXP MCU-Link"),
}
_PROBE_NAMES = (
    (re.compile(r"\bJ[- ]?Link\b", re.I), "J-Link"),
    (re.compile(r"\bDAP[- ]?Link\b", re.I), "DAPLink"),
    (re.compile(r"\bCMSIS[-_ ]?DAP\b", re.I), "CMSIS-DAP"),
)

_ENUMERATOR_PRESENT = 0x00000001 | 0x00000100
_CR_BUFFER_SMALL = 0x1A
_CR_NO_SUCH_VALUE = 0x25
_REMOVED_NODE = (0x05, 0x0D, 0x24)
_DEVPROP_TYPE_STRING = 0x12


class DevicePropertyKey(ctypes.Structure):
    _fields_ = [("fmtid", ctypes.c_ubyte * 16), ("pid", wintypes.DWORD)]

    @classmethod
    def create(cls, guid, pid):
        return cls((ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le), pid)


_BUS_DESCRIPTION = DevicePropertyKey.create("540b947e-8b40-45bc-a8a2-6a0b894cbda2", 4)
_FRIENDLY_NAME = DevicePropertyKey.create("a45c254e-df1c-4efd-8020-67d146a850e0", 14)


def _check(status, operation):
    if status != 0:
        raise OSError(f"{operation}失败（CONFIGRET 0x{status:02X}）。")


def _usb_instance_ids(cfg):
    size = wintypes.ULONG()
    for _ in range(3):
        status = cfg.CM_Get_Device_ID_List_SizeW(ctypes.byref(size), "USB", _ENUMERATOR_PRESENT)
        _check(status, "读取 USB 设备列表长度")
        buffer = ctypes.create_unicode_buffer(size.value)
        status = cfg.CM_Get_Device_ID_ListW("USB", buffer, size.value, _ENUMERATOR_PRESENT)
        if status != _CR_BUFFER_SMALL:
            _check(status, "读取 USB 设备列表")
            return buffer[:].split("\0")
    _check(_CR_BUFFER_SMALL, "读取不断变化的 USB 设备列表")


def _device_string(cfg, node, key):
    size = wintypes.ULONG()
    data_type = wintypes.ULONG()
    args = (node, ctypes.byref(key), ctypes.byref(data_type))
    status = cfg.CM_Get_DevNode_PropertyW(*args, None, ctypes.byref(size), 0)
    if status == _CR_BUFFER_SMALL:
        data = ctypes.create_string_buffer(size.value)
        status = cfg.CM_Get_DevNode_PropertyW(*args, data, ctypes.byref(size), 0)
    else:
        data = None
    if status == _CR_NO_SUCH_VALUE or status in _REMOVED_NODE:
        return ""
    _check(status, "读取 USB 设备名称")
    if data_type.value != _DEVPROP_TYPE_STRING:
        raise OSError("Windows 返回的 USB 设备名称不是字符串。")
    if data is None:
        return ""
    return data.raw[:size.value].decode("utf-16-le", errors="replace").rstrip("\0").strip()


def _device_names(cfg, instance):
    node = wintypes.ULONG()
    status = cfg.CM_Locate_DevNodeW(ctypes.byref(node), instance, 0)
    if status in _REMOVED_NODE:
        return None
    _check(status, "定位 USB 设备")
    return (_device_string(cfg, node, _BUS_DESCRIPTION), _device_string(cfg, node, _FRIENDLY_NAME))


def find_debug_probes(instance_ids, device_names):
    devices = []
    for instance in instance_ids:
        physical = _USB_DEVICE.fullmatch(instance)
        if physical is None:
            continue
        vid, pid = (part.upper() for part in physical.groups())
        names = device_names(instance)
        if names is None:
            continue
        known = _KNOWN_PROBES.get((vid, pid))
        named = next(
            ((kind, name) for name in names for pattern, kind in _PROBE_NAMES if pattern.search(name)),
            None,
        )
        if known is not None:
            kind, default_name = known
            name = named[1] if named is not None else default_name
        elif named is not None:
            kind, name = named
        else:
            continue
        devices.append(dict(kind=kind, name=name, vid=vid, pid=pid))
    return sorted(devices, key=lambda row: (row["kind"], row["name"], row["vid"], row["pid"]))


def windows_usb_probes():
    cfg = ctypes.WinDLL("cfgmgr32.dll")
    ulong_pointer = ctypes.POINTER(wintypes.ULONG)
    functions = (
        (cfg.CM_Get_Device_ID_List_SizeW, (ulong_pointer, wintypes.LPCWSTR, wintypes.ULONG)),
        (cfg.CM_Get_Device_ID_ListW, (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.ULONG, wintypes.ULONG)),
        (cfg.CM_Locate_DevNodeW, (ulong_pointer, wintypes.LPCWSTR, wintypes.ULONG)),
        (cfg.CM_Get_DevNode_PropertyW, (
            wintypes.ULONG, ctypes.POINTER(DevicePropertyKey), ulong_pointer,
            ctypes.c_void_p, ulong_pointer, wintypes.ULONG,
        )),
    )
    for function, args in functions:
        function.argtypes = args
        function.restype = wintypes.ULONG
    return find_debug_probes(_usb_instance_ids(cfg), lambda instance: _device_names(cfg, instance))
