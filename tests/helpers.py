from __future__ import annotations

import os
import struct
from datetime import datetime
from pathlib import Path


def local_timestamp(year: int, month: int, day: int, hour: int, minute: int = 0) -> float:
    return datetime(year, month, day, hour, minute).timestamp()


def _date_field(date_text: str) -> bytes:
    return (date_text.encode("ascii") + b"\x00").ljust(20, b"\x00")[:20]


def _tiff_header(endian: str) -> bytes:
    order = b"II" if endian == "<" else b"MM"
    return order + struct.pack(endian + "HI", 42, 8)


def make_tiff_with_datetime_original(date_text: str, *, endian: str = "<") -> bytes:
    ifd0_offset = 8
    ifd0_size = 2 + 12 + 4
    exif_ifd_offset = ifd0_offset + ifd0_size
    exif_ifd_size = 2 + 12 + 4
    data_offset = exif_ifd_offset + exif_ifd_size

    ifd0 = (
        struct.pack(endian + "H", 1)
        + struct.pack(endian + "HHII", 0x8769, 4, 1, exif_ifd_offset)
        + struct.pack(endian + "I", 0)
    )
    exif_ifd = (
        struct.pack(endian + "H", 1)
        + struct.pack(endian + "HHII", 0x9003, 2, 20, data_offset)
        + struct.pack(endian + "I", 0)
    )
    return _tiff_header(endian) + ifd0 + exif_ifd + _date_field(date_text)


def make_tiff_with_ifd0_datetime(date_text: str, *, endian: str = "<") -> bytes:
    ifd0_offset = 8
    ifd0_size = 2 + 12 + 4
    data_offset = ifd0_offset + ifd0_size
    ifd0 = (
        struct.pack(endian + "H", 1)
        + struct.pack(endian + "HHII", 0x0132, 2, 20, data_offset)
        + struct.pack(endian + "I", 0)
    )
    return _tiff_header(endian) + ifd0 + _date_field(date_text)


def make_tiff_with_both(date_original: str, ifd0_datetime: str, *, endian: str = "<") -> bytes:
    ifd0_offset = 8
    ifd0_size = 2 + 24 + 4
    exif_ifd_offset = ifd0_offset + ifd0_size
    exif_ifd_size = 2 + 12 + 4
    ifd0_data_offset = exif_ifd_offset + exif_ifd_size
    exif_data_offset = ifd0_data_offset + 20

    ifd0 = (
        struct.pack(endian + "H", 2)
        + struct.pack(endian + "HHII", 0x0132, 2, 20, ifd0_data_offset)
        + struct.pack(endian + "HHII", 0x8769, 4, 1, exif_ifd_offset)
        + struct.pack(endian + "I", 0)
    )
    exif_ifd = (
        struct.pack(endian + "H", 1)
        + struct.pack(endian + "HHII", 0x9003, 2, 20, exif_data_offset)
        + struct.pack(endian + "I", 0)
    )
    return (
        _tiff_header(endian)
        + ifd0
        + exif_ifd
        + _date_field(ifd0_datetime)
        + _date_field(date_original)
    )


def wrap_jpeg(tiff: bytes, *, leading_xmp: bool = False) -> bytes:
    segments = b""
    if leading_xmp:
        payload = b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta/>"
        segments += b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload
    payload = b"Exif\x00\x00" + tiff
    segments += b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload
    return b"\xff\xd8" + segments + b"\xff\xd9"


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return len(data).to_bytes(4, "big") + kind + data + b"\x00\x00\x00\x00"


def wrap_png(tiff: bytes) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", b"\x00" * 13)
        + _png_chunk(b"eXIf", tiff)
        + _png_chunk(b"IEND", b"")
    )


def wrap_webp(tiff: bytes) -> bytes:
    payload = b"Exif\x00\x00" + tiff
    padding = b"\x00" if len(payload) % 2 else b""
    body = (
        b"WEBP"
        + b"EXIF"
        + len(payload).to_bytes(4, "little")
        + payload
        + padding
    )
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def write_photo(path: Path, content: bytes, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def snapshot_tree(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }
