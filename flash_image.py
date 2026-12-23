import binascii
import io
import re
import struct
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path

from serial_hub import BridgeError


_GROUPS = (
    ("Motorola S-record", "srec", (".mot", ".srec", ".s19", ".s28", ".s37", ".s")),
    ("Intel HEX", "hex", (".hex", ".mcs")),
    ("TI-TXT", "ti-txt", (".txt",)),
    ("Binary", "bin", (".bin", ".raw")),
    ("ELF / AXF", "elf", (".elf", ".axf")),
    ("OUT (ELF)", "elf", (".out",)),
)
_FORMATS = {suffix: kind for _, kind, suffixes in _GROUPS for suffix in suffixes}
IMAGE_FILE_TYPES = (
    ("支持的镜像", " ".join(f"*{suffix}" for suffix in _FORMATS)),
    *((label, " ".join(f"*{suffix}" for suffix in suffixes)) for label, _, suffixes in _GROUPS),
    ("所有文件", "*.*"),
)
_MAX_FILE = 64 * 1024 * 1024
_ADDRESS_LIMIT = 1 << 32
_ROW_BYTES = 16
_PAGE_ROWS = 128


@dataclass(frozen=True, slots=True)
class Region:
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class ImageBlock:
    start: int
    data: bytes | memoryview

    @property
    def end(self):
        return self.start + len(self.data)


@dataclass(frozen=True, slots=True)
class FlashImage:
    name: str
    kind: str
    data: bytes
    blocks: tuple[ImageBlock, ...]
    regions: tuple[Region, ...]
    entry: int | None = None

    def load_regions(self, address):
        if self.kind != "bin":
            return self.regions
        start = hex_address(address, "BIN / RAW 必须明确指定 32 位十六进制下载地址。")
        return _regions([(start, start + len(self.data))])

    def intel_hex(self):
        upper = None
        for block in self.blocks:
            offset = 0
            while offset < len(block.data):
                position = block.start + offset
                bank, low = divmod(position, 0x10000)
                if bank != upper:
                    yield _hex_record(4, 0, bank.to_bytes(2, "big"))
                    upper = bank
                size = min(32, len(block.data) - offset, 0x10000 - low)
                yield _hex_record(0, low, bytes(block.data[offset:offset + size]))
                offset += size
        if self.entry is not None:
            yield _hex_record(5, 0, self.entry.to_bytes(4, "big"))
        yield _hex_record(1, 0, b"")


class ImagePreview:
    def __init__(self, image):
        self.blocks = image.blocks
        self._addresses = tuple(block.start for block in self.blocks)
        self._row_offsets = [0]
        self.byte_count = 0
        for block in self.blocks:
            self.byte_count += len(block.data)
            self._row_offsets.append(self._row_offsets[-1] + (len(block.data) + _ROW_BYTES - 1) // _ROW_BYTES)
        self.page_count = (self._row_offsets[-1] + _PAGE_ROWS - 1) // _PAGE_ROWS

    def rows(self, page, base=0):
        if not 0 <= page < self.page_count:
            raise BridgeError("镜像页超出范围。")
        for row in range(page * _PAGE_ROWS, min((page + 1) * _PAGE_ROWS, self._row_offsets[-1])):
            index = bisect_right(self._row_offsets, row) - 1
            block = self.blocks[index]
            offset = (row - self._row_offsets[index]) * _ROW_BYTES
            yield base + block.start + offset, block.data[offset:offset + _ROW_BYTES]

    def page_at(self, address, base=0):
        address -= base
        index = bisect_right(self._addresses, address) - 1
        if index < 0 or address >= self.blocks[index].end:
            raise BridgeError("该地址不在镜像的数据区内。")
        row = self._row_offsets[index] + (address - self.blocks[index].start) // _ROW_BYTES
        return row // _PAGE_ROWS


def hex_address(text, message="请输入 32 位十六进制地址。"):
    value = text.strip()
    if not re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]{1,8}", value):
        raise BridgeError(message)
    return int(value, 16)


def _regions(ranges):
    regions = []
    for start, end in sorted(ranges):
        if not 0 <= start < end <= _ADDRESS_LIMIT:
            raise BridgeError("镜像包含无效或超出 32 位范围的下载地址。")
        if regions and start < regions[-1].end:
            raise BridgeError("镜像包含重叠的下载区域，不能安全确定写入内容。")
        if regions and start == regions[-1].end:
            regions[-1] = Region(regions[-1].start, end)
        else:
            regions.append(Region(start, end))
    if not regions:
        raise BridgeError("镜像没有可下载的数据。")
    return tuple(regions)


def _append(chunks, start, payload):
    if payload:
        if chunks and chunks[-1][0] + len(chunks[-1][1]) == start:
            chunks[-1][1].extend(payload)
        else:
            chunks.append((start, bytearray(payload)))


def _blocks(chunks):
    return [ImageBlock(start, bytes(data)) for start, data in chunks]


def _hex_record(kind, offset, data):
    record = bytes([len(data)]) + offset.to_bytes(2, "big") + bytes([kind]) + data
    checksum = bytes([-sum(record) & 0xFF])
    return b":" + (record + checksum).hex().upper().encode("ascii") + b"\n"


def _hex(data):
    chunks = []
    base = 0
    eof = False
    for number, line in enumerate(io.BytesIO(data), start=1):
        line = line.strip()
        if not line:
            continue
        if eof or not line.startswith(b":") or len(line) > 521:
            raise BridgeError(f"Intel HEX 第 {number} 行记录无效。")
        try:
            record = binascii.unhexlify(line[1:])
        except binascii.Error as exc:
            raise BridgeError(f"Intel HEX 第 {number} 行不是有效十六进制记录。") from exc
        if len(record) < 5 or record[0] != len(record) - 5 or sum(record) & 0xFF:
            raise BridgeError(f"Intel HEX 第 {number} 行长度或校验和错误。")
        offset, kind, payload = int.from_bytes(record[1:3], "big"), record[3], record[4:-1]
        if kind == 0:
            if offset + len(payload) > 0x10000:
                raise BridgeError(f"Intel HEX 第 {number} 行的数据跨越扩展地址边界。")
            _append(chunks, base + offset, payload)
        elif kind == 1 and not (offset or payload):
            eof = True
        elif kind in (2, 4) and offset == 0 and len(payload) == 2:
            base = int.from_bytes(payload, "big") << (4 if kind == 2 else 16)
        elif kind not in (3, 5) or offset != 0 or len(payload) != 4:
            raise BridgeError(f"Intel HEX 第 {number} 行记录类型或地址无效。")
    if not eof:
        raise BridgeError("Intel HEX 镜像缺少结束记录。")
    return _blocks(chunks)


_SREC_ADDRESS_BYTES = {0: 2, 1: 2, 2: 3, 3: 4, 5: 2, 6: 3, 7: 4, 8: 3, 9: 2}


def _srec(data):
    chunks = []
    entry = None
    records = 0
    declared = None
    for number, line in enumerate(io.BytesIO(data), start=1):
        line = line.strip()
        if not line:
            continue
        if entry is not None or not re.fullmatch(rb"[Ss][012356789][0-9a-fA-F]{2,512}", line):
            raise BridgeError(f"Motorola S-record 第 {number} 行记录无效。")
        kind = int(line[1:2])
        width = _SREC_ADDRESS_BYTES[kind]
        try:
            record = binascii.unhexlify(line[2:])
        except binascii.Error as exc:
            raise BridgeError(f"Motorola S-record 第 {number} 行不是有效十六进制记录。") from exc
        if len(record) < width + 2 or record[0] != len(record) - 1 or (sum(record) & 0xFF) != 0xFF:
            raise BridgeError(f"Motorola S-record 第 {number} 行长度或校验和错误。")
        address = int.from_bytes(record[1:1 + width], "big")
        payload = record[1 + width:-1]
        if kind in (1, 2, 3):
            if declared is not None or address + len(payload) > 1 << (width * 8):
                raise BridgeError(f"Motorola S-record 第 {number} 行记录顺序或地址超出范围。")
            _append(chunks, address, payload)
            records += 1
        elif kind in (5, 6):
            if payload or declared is not None or address != records:
                raise BridgeError(f"Motorola S-record 第 {number} 行数据记录数量不匹配。")
            declared = address
        elif kind in (7, 8, 9):
            if payload:
                raise BridgeError(f"Motorola S-record 第 {number} 行结束记录无效。")
            entry = address
    return _blocks(chunks), entry


def _ti_txt(data):
    chunks = []
    address = None
    eof = False
    for number, line in enumerate(io.BytesIO(data.removeprefix(b"\xef\xbb\xbf")), start=1):
        line = line.strip()
        if not line:
            continue
        if eof:
            raise BridgeError(f"TI-TXT 第 {number} 行出现在结束标记之后。")
        if line.lower() == b"q":
            eof = True
        elif re.fullmatch(rb"@[0-9a-fA-F]{1,8}", line):
            address = int(line[1:], 16)
        else:
            if address is None or len(line) > 1024 or not re.fullmatch(rb"[0-9a-fA-F]{2}(?:[ \t]+[0-9a-fA-F]{2})*", line):
                raise BridgeError(f"TI-TXT 第 {number} 行地址或字节数据无效。")
            payload = binascii.unhexlify(b"".join(line.split()))
            _append(chunks, address, payload)
            address += len(payload)
    if not eof:
        raise BridgeError("TI-TXT 镜像缺少 q 结束标记。")
    return _blocks(chunks)


def _elf(data):
    if len(data) < 16 or data[:4] != b"\x7fELF" or data[4] not in (1, 2) or data[5] not in (1, 2) or data[6] != 1:
        raise BridgeError("文件不是 ELF 格式；AXF 和 OUT 只支持 ELF 可执行镜像。")
    wide = data[4] == 2
    endian = "<" if data[5] == 1 else ">"
    header = struct.Struct(endian + ("16sHHIQQQIHHHHHH" if wide else "16sHHIIIIIHHHHHH"))
    segment = struct.Struct(endian + ("IIQQQQQQ" if wide else "IIIIIIII"))
    if len(data) < header.size:
        raise BridgeError("ELF 镜像头不完整。")
    fields = header.unpack_from(data)
    phoff, entsize, count = fields[5], fields[9], fields[10]
    if fields[1] != 2 or not (header.size <= phoff <= len(data)) or entsize < segment.size \
            or not 1 <= count <= 4096 or phoff + entsize * count > len(data):
        raise BridgeError("ELF 不是带有效加载表的可执行镜像。")
    blocks = []
    content = memoryview(data)
    for i in range(count):
        values = segment.unpack_from(data, phoff + entsize * i)
        if wide:
            kind, _, offset, _, physical, stored, memory, _ = values
        else:
            kind, offset, _, physical, stored, memory, _, _ = values
        if kind != 1 or not stored:
            continue
        if stored > memory or offset + stored > len(data):
            raise BridgeError("ELF 加载数据不完整。")
        blocks.append(ImageBlock(physical, content[offset:offset + stored]))
    return blocks


def read_image(path):
    path = Path(path)
    kind = _FORMATS.get(path.suffix.lower())
    if kind is None:
        raise BridgeError("请选择 Motorola S-record、Intel HEX、TI-TXT、BIN/RAW 或 ELF/AXF/OUT 镜像。")
    try:
        with path.open("rb") as stream:
            data = stream.read(_MAX_FILE + 1)
    except OSError as exc:
        raise BridgeError(f"无法读取镜像：{exc}") from exc
    if not 1 <= len(data) <= _MAX_FILE:
        raise BridgeError("镜像为空或超出 64 MiB 预览限制。")
    if kind == "bin":
        return FlashImage(path.name, kind, data, (ImageBlock(0, memoryview(data)),), ())
    entry = None
    if kind == "srec":
        blocks, entry = _srec(data)
    else:
        blocks = {"hex": _hex, "ti-txt": _ti_txt, "elf": _elf}[kind](data)
    ordered = tuple(sorted(blocks, key=lambda block: block.start))
    return FlashImage(path.name, kind, data, ordered, _regions((block.start, block.end) for block in ordered), entry)
