"""Bounded image input. Inspect container headers without decoding pixels."""

import base64
import struct
from dataclasses import dataclass

MAX_BYTES = 3 << 20
MAX_PIXELS = 40_000_000


@dataclass
class ToolResult:
    content: str
    images: list[str]


def image_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _dimensions(data: bytes, mime: str | None) -> tuple[int, int]:
    if mime == "image/png" and data[8:16] == b"\0\0\0\rIHDR" and data.endswith(b"IEND\xaeB\x60\x82"):
        return struct.unpack_from(">II", data, 16)
    if mime == "image/gif" and len(data) > 13 and data.endswith(b";"):
        return struct.unpack_from("<HH", data, 6)
    if mime == "image/webp" and len(data) >= 25 and int.from_bytes(data[4:8], "little") + 8 == len(data):
        chunk = data[12:16]
        if chunk == b"VP8X" and len(data) >= 30:
            return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
        if chunk == b"VP8L" and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a" and len(data) >= 30:
            width, height = struct.unpack_from("<HH", data, 26)
            return width & 0x3FFF, height & 0x3FFF
    if mime == "image/jpeg" and data.endswith(b"\xff\xd9"):
        pos = 2
        while pos + 4 <= len(data) and data[pos] == 0xFF:
            marker = data[pos + 1]
            if marker == 0xFF:
                pos += 1
                continue
            size = int.from_bytes(data[pos + 2:pos + 4], "big")
            if size < 2 or pos + 2 + size > len(data) or marker == 0xDA:
                break
            if size >= 8 and 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height, width = struct.unpack_from(">HH", data, pos + 5)
                return width, height
            pos += 2 + size
    raise ValueError("invalid or unsupported image")


def prepare_image(data: bytes) -> tuple[str, str]:
    if len(data) > MAX_BYTES:
        raise ValueError("image exceeds 3 MiB limit")
    mime = image_type(data)
    width, height = _dimensions(data, mime)
    if not width or not height or width * height > MAX_PIXELS:
        raise ValueError("invalid image dimensions or more than 40 million pixels")
    encoded = base64.b64encode(data).decode("ascii")
    return f"[image: {mime}, {width}x{height}]", f"data:{mime};base64,{encoded}"
