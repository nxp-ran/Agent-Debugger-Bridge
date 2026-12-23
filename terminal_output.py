import base64
import re
from dataclasses import dataclass, field, replace


_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f-\x9f]")
_TEXT_PARTS = re.compile(r"[^\r\n]+|[\r\n]")
_SGR_PARAMS = re.compile(r"[0-9;]*")
_COLOR_LEVELS = (0, 95, 135, 175, 215, 255)
_ANSI_DARK = (
    "#738297", "#f2818c", "#78dba5", "#f1c775", "#87acff", "#d7a4ee", "#74d8e6", "#dfe8f3",
    "#a0adc0", "#ff9fa9", "#a3f2c5", "#ffe29d", "#abc7ff", "#edbcff", "#a9eef4", "#ffffff",
)
_ANSI_LIGHT = (
    "#26374b", "#af253a", "#176844", "#845000", "#235aaa", "#8542a0", "#086876", "#425872",
    "#526982", "#c02f45", "#17744e", "#8c5800", "#245cb7", "#9148a7", "#006e7e", "#3c5068",
)
_MAX_TEXT = 2048
_BYTES_PER_ROW = 16

SYNTAX = re.compile(
    r"(?P<failure>\b(?:err(?:or)?s?|fatal|fail(?:ed|ure)?|panic|assert)\b|错误|失败)"
    r"|(?P<warning>\bwarn(?:ing)?s?\b|警告)"
    r"|(?P<success>\b(?:ok|pass(?:ed)?|success(?:ful)?)\b|成功)"
    r"|(?P<info>\b(?:info|debug|trace)\b)"
    r"""|(?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')"""
    r"|(?P<comment>(?<!\S)(?://|#[ \t]).*)"
    r"|(?P<address>\b0x[0-9a-f]+\b|\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b)"
    r"|(?P<timestamp>\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b)"
    r"|(?P<literal>\b(?:true|false|null|none|nil)\b)"
    r"|(?P<keyword>\b(?:if|else|for|while|return|class|struct|void|int|bool|const|static|import|def)\b)"
    r"|(?P<field>\b[A-Za-z_][\w.-]*(?=[ \t]*[=:]))"
    r"|(?P<number>(?<![\w.])[-+]?(?:0b[01]+|0o[0-7]+|\d+(?:\.\d+)?(?:e[-+]?\d+)?)(?![\w.]))",
    re.IGNORECASE,
)


def ansi_color(index, *, dark):
    if index < len(_ANSI_DARK):
        return (_ANSI_DARK if dark else _ANSI_LIGHT)[index]
    if index >= 232:
        rgb = (8 + 10 * (index - 232),) * 3
    else:
        red, gb = divmod(index - 16, 36)
        green, blue = divmod(gb, 6)
        rgb = (_COLOR_LEVELS[red], _COLOR_LEVELS[green], _COLOR_LEVELS[blue])
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _cube_color(rgb):
    red, green, blue = (
        min(range(6), key=lambda index: abs(channel - _COLOR_LEVELS[index])) for channel in rgb
    )
    return 16 + 36 * red + 6 * green + blue


@dataclass(frozen=True, slots=True)
class Rendition:
    foreground: int | None = None
    background: int | None = None
    bold: bool = False


_PLAIN = Rendition()


class _Ansi:
    def __init__(self):
        self.style = _PLAIN
        self._state = "text"
        self._params = ""

    def _sgr(self):
        if self._params is None or not _SGR_PARAMS.fullmatch(self._params):
            return
        codes = [int(value or "0") for value in self._params.split(";")]
        index = 0
        style = self.style
        while index < len(codes):
            code = codes[index]
            index += 1
            if code == 0:
                style = _PLAIN
            elif code in (1, 22):
                style = replace(style, bold=(code == 1))
            elif code == 39:
                style = replace(style, foreground=None)
            elif code == 49:
                style = replace(style, background=None)
            elif 30 <= code <= 37 or 90 <= code <= 97:
                style = replace(style, foreground=code - (30 if code < 90 else 82))
            elif 40 <= code <= 47 or 100 <= code <= 107:
                style = replace(style, background=code - (40 if code < 100 else 92))
            elif code in (38, 48) and index < len(codes):
                mode = codes[index]
                count = 1 if mode == 5 else 3 if mode == 2 else 0
                values = codes[index + 1:index + 1 + count]
                if not count or len(values) != count:
                    break
                index += 1 + count
                if all(value <= 255 for value in values):
                    color = values[0] if count == 1 else _cube_color(values)
                    style = replace(style, foreground=color) if code == 38 else replace(style, background=color)
        self.style = style

    def runs(self, text):
        if self._state == "text" and not _CONTROLS.search(text):
            if text:
                yield text, self.style
            return
        run = []
        for char in text:
            state = self._state
            if state == "text":
                if not _CONTROLS.fullmatch(char):
                    run.append(char)
                    continue
                if run:
                    yield "".join(run), self.style
                    run.clear()
                if char == "\x1b":
                    self._state = "escape"
                elif char == "\x9b":
                    self._state, self._params = "csi", ""
                elif char in "\x90\x98\x9d\x9e\x9f":
                    self._state = "string"
            elif state in ("string", "string_end"):
                if char in "\x07\x9c" or (state == "string_end" and char == "\\"):
                    self._state = "text"
                elif char in "\r\n":
                    self._state = "text"
                    run.append(char)
                else:
                    self._state = "string_end" if char == "\x1b" else "string"
            elif char == "\x1b":
                self._state = "escape"
            elif char in "\r\n":
                self._state = "text"
                run.append(char)
            elif state == "escape":
                if char == "[":
                    self._state, self._params = "csi", ""
                elif char in "]PX^_":
                    self._state = "string"
                elif " " <= char <= "/":
                    self._state = "escape_intermediate"
                else:
                    self._state = "text"
            elif state == "escape_intermediate":
                if not " " <= char <= "/":
                    self._state = "text"
            elif "@" <= char <= "~":
                if char == "m":
                    self._sgr()
                self._state = "text"
            elif " " <= char <= "?":
                if self._params is not None:
                    self._params = self._params + char if len(self._params) < 64 else None
            else:
                self._state = "text"
        if run:
            yield "".join(run), self.style


@dataclass(slots=True)
class DisplayLine:
    seq: int
    timestamp: str
    port: str
    kind: str
    source: str
    runs: list[tuple[str, Rendition]] = field(default_factory=list)

    @classmethod
    def from_event(cls, event):
        return cls(event["seq"], event["timestamp"], event["port"], event["type"], event["source"])

    @property
    def time_prefix(self):
        return f"[{self.timestamp[11:23]}] "

    @property
    def direction_prefix(self):
        source = {"manual": " (手动)", "ai": " (AI)"}.get(self.source, "")
        return f"{self.port} {self.kind.upper()}{source}  "

    @property
    def connection_notice(self):
        return self.kind in ("opened", "closed")

    def append(self, text, style=_PLAIN):
        if self.runs and self.runs[-1][1] == style:
            previous, _ = self.runs[-1]
            self.runs[-1] = (previous + text, style)
        else:
            self.runs.append((text, style))


@dataclass(frozen=True, slots=True)
class LogDisplay:
    timestamps: bool = False
    prefixes: bool = False

    def text(self, row):
        if row.connection_notice and not (self.timestamps or self.prefixes):
            return ""
        stamp = row.time_prefix if self.timestamps else ""
        prefix = row.direction_prefix if self.prefixes else ""
        return stamp + prefix + "".join(text for text, _ in row.runs) + "\n"


class _Stream:
    def __init__(self, hex_display):
        self.line: DisplayLine | None = None
        self._length = 0
        self._skip_lf = False
        self._hex = hex_display
        self._ansi = _Ansi()

    def _current(self, event):
        if self.line is None:
            self.line = DisplayLine.from_event(event)
        return self.line

    def _finish(self, event):
        row = self._current(event)
        self.clear_line()
        return row

    def clear_line(self):
        self.line, self._length = None, 0

    def feed(self, event):
        if self._hex:
            data = base64.b64decode(event["data_b64"], validate=True)
            offset = 0
            while offset < len(data):
                end = offset + min(len(data) - offset, _BYTES_PER_ROW - self._length)
                prefix = " " if self._length else ""
                self._current(event).append(prefix + data[offset:end].hex(" ").upper())
                self._length += end - offset
                offset = end
                if self._length == _BYTES_PER_ROW:
                    yield self._finish(event)
            return
        for text, style in self._ansi.runs(event["text"]):
            for part in _TEXT_PARTS.findall(text):
                if part in ("\n", "\r"):
                    if not (part == "\n" and self._skip_lf):
                        yield self._finish(event)
                    self._skip_lf = (part == "\r")
                    continue
                self._skip_lf = False
                offset = 0
                while offset < len(part):
                    if self._length == _MAX_TEXT:
                        yield self._finish(event)
                    end = offset + min(len(part) - offset, _MAX_TEXT - self._length)
                    self._current(event).append(part[offset:end], style)
                    self._length += end - offset
                    offset = end


class TerminalOutput:
    def __init__(self, hex_display=False):
        self.hex_display = hex_display
        self._receivers: dict[str, _Stream] = {}

    def feed(self, event):
        kind, port = event["type"], event["port"]
        if kind == "rx":
            stream = self._receivers.get(port)
            if stream is None:
                stream = self._receivers[port] = _Stream(self.hex_display)
            yield from stream.feed(event)
        elif kind == "tx":
            stream = _Stream(self.hex_display)
            yield from stream.feed(event)
            if stream.line is not None:
                yield stream.line
        else:
            if kind in ("opened", "closed") or (kind == "error" and event["source"] == "serial"):
                stream = self._receivers.pop(port, None)
                if stream is not None and stream.line is not None:
                    yield stream.line
            row = DisplayLine.from_event(event)
            if "message" in event:
                row.append(" ".join(event["message"].splitlines()))
            yield row

    def pending(self):
        return sorted(
            (stream.line for stream in self._receivers.values() if stream.line is not None),
            key=lambda row: row.seq,
        )

    def discard_gap(self):
        rows = self.pending()
        self._receivers.clear()
        return rows

    def clear_pending(self):
        for stream in self._receivers.values():
            stream.clear_line()
