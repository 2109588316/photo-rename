"""只读提取常见图片格式中的 EXIF 拍摄时间。"""

from __future__ import annotations

import struct
from datetime import datetime
from pathlib import Path

EXIF_READ_LIMIT = 2 * 1024 * 1024


def _parse_exif_datetime(value: str) -> datetime | None:
    cleaned = value.strip("\x00 ").strip()
    if len(cleaned) < 19:
        return None
    for date_format in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(cleaned[:19], date_format)
        except ValueError:
            continue
    return None


def _read_ifd(
    data: bytes,
    offset: int,
    endian: str,
) -> dict[int, tuple[int, int, bytes]] | None:
    if offset < 0 or offset + 2 > len(data):
        return None
    entry_count = struct.unpack_from(endian + "H", data, offset)[0]
    entries_start = offset + 2
    if entries_start + entry_count * 12 > len(data):
        return None

    entries: dict[int, tuple[int, int, bytes]] = {}
    for index in range(entry_count):
        position = entries_start + index * 12
        tag, value_type, count = struct.unpack_from(endian + "HHI", data, position)
        value_field = data[position + 8 : position + 12]
        entries.setdefault(tag, (value_type, count, value_field))
    return entries


def _read_pointer(entry: tuple[int, int, bytes], endian: str) -> int | None:
    value_type, count, value_field = entry
    if count != 1:
        return None
    if value_type == 4:
        return struct.unpack(endian + "I", value_field)[0]
    if value_type == 3:
        return struct.unpack(endian + "H", value_field[:2])[0]
    return None


def _read_ascii_entry(
    data: bytes,
    entry: tuple[int, int, bytes],
    endian: str,
) -> str | None:
    value_type, count, value_field = entry
    if value_type != 2 or count <= 0:
        return None
    if count <= 4:
        raw = value_field[:count]
    else:
        offset = struct.unpack(endian + "I", value_field)[0]
        if offset + count > len(data):
            return None
        raw = data[offset : offset + count]
    return raw.split(b"\x00", 1)[0].decode("ascii", errors="ignore")


def _extract_tiff_datetime(data: bytes) -> datetime | None:
    if len(data) < 8:
        return None
    if data[:2] == b"II":
        endian = "<"
    elif data[:2] == b"MM":
        endian = ">"
    else:
        return None

    magic, ifd0_offset = struct.unpack_from(endian + "HI", data, 2)
    if magic != 42:
        return None

    ifd0 = _read_ifd(data, ifd0_offset, endian)
    if ifd0 is None:
        return None

    exif_pointer = ifd0.get(0x8769)
    if exif_pointer is not None:
        exif_offset = _read_pointer(exif_pointer, endian)
        if exif_offset is not None:
            exif_ifd = _read_ifd(data, exif_offset, endian)
            if exif_ifd:
                for tag in (0x9003, 0x9004):
                    entry = exif_ifd.get(tag)
                    if entry is None:
                        continue
                    text = _read_ascii_entry(data, entry, endian)
                    if text is None:
                        continue
                    parsed = _parse_exif_datetime(text)
                    if parsed is not None:
                        return parsed

    for tag in (0x0132, 0x9003):
        entry = ifd0.get(tag)
        if entry is None:
            continue
        text = _read_ascii_entry(data, entry, endian)
        if text is None:
            continue
        parsed = _parse_exif_datetime(text)
        if parsed is not None:
            return parsed

    return None


def _extract_jpeg_exif(data: bytes) -> datetime | None:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None

    position = 2
    while position + 1 < len(data):
        if data[position] != 0xFF:
            position += 1
            continue
        while position < len(data) and data[position] == 0xFF:
            position += 1
        if position >= len(data):
            break

        marker = data[position]
        position += 1
        if marker in (0xD9, 0xDA):
            break
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
            continue
        if position + 2 > len(data):
            break

        length = int.from_bytes(data[position : position + 2], "big")
        if length < 2 or position + length > len(data):
            break
        payload = data[position + 2 : position + length]
        if marker == 0xE1 and payload.startswith(b"Exif\x00\x00"):
            parsed = _extract_tiff_datetime(payload[6:])
            if parsed is not None:
                return parsed
        position += length

    return None


def _extract_png_exif(data: bytes) -> datetime | None:
    if len(data) < 8 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None

    position = 8
    while position + 8 <= len(data):
        length = int.from_bytes(data[position : position + 4], "big")
        chunk_type = data[position + 4 : position + 8]
        payload_start = position + 8
        payload_end = payload_start + length
        if payload_end + 4 > len(data):
            break
        if chunk_type == b"eXIf":
            payload = data[payload_start:payload_end]
            if payload.startswith(b"Exif\x00\x00"):
                payload = payload[6:]
            parsed = _extract_tiff_datetime(payload)
            if parsed is not None:
                return parsed
        if chunk_type == b"IEND":
            break
        position = payload_end + 4

    return None


def _extract_webp_exif(data: bytes) -> datetime | None:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None

    position = 12
    while position + 8 <= len(data):
        fourcc = data[position : position + 4]
        length = int.from_bytes(data[position + 4 : position + 8], "little")
        payload_start = position + 8
        payload_end = payload_start + length
        if payload_end > len(data):
            break
        if fourcc == b"EXIF":
            payload = data[payload_start:payload_end]
            if payload.startswith(b"Exif\x00\x00"):
                payload = payload[6:]
            parsed = _extract_tiff_datetime(payload)
            if parsed is not None:
                return parsed
        position = payload_end + (length & 1)

    return None


def extract_exif_datetime(path: Path) -> datetime | None:
    """从 JPEG / PNG / WebP / TIFF 中读取 EXIF 拍摄时间；读不到返回 None。"""
    try:
        with path.open("rb") as handle:
            data = handle.read(EXIF_READ_LIMIT)
    except OSError:
        return None

    if data.startswith(b"\xff\xd8"):
        return _extract_jpeg_exif(data)
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return _extract_png_exif(data)
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _extract_webp_exif(data)
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return _extract_tiff_datetime(data)
    return None
