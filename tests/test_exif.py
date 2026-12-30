from __future__ import annotations

from datetime import datetime

from helpers import (
    make_tiff_with_both,
    make_tiff_with_datetime_original,
    make_tiff_with_ifd0_datetime,
    wrap_jpeg,
    wrap_png,
    wrap_webp,
    write_photo,
)

from photo_rename import extract_exif_datetime

EXPECTED = datetime(2026, 12, 28, 12, 0, 0)


def test_extracts_datetime_original_from_jpeg_little_endian(tmp_path):
    path = write_photo(
        tmp_path / "photo.jpg",
        wrap_jpeg(make_tiff_with_datetime_original("2026:12:28 12:00:00")),
    )
    assert extract_exif_datetime(path) == EXPECTED


def test_extracts_datetime_original_from_jpeg_big_endian(tmp_path):
    path = write_photo(
        tmp_path / "photo.jpg",
        wrap_jpeg(make_tiff_with_datetime_original("2026:12:28 12:00:00", endian=">")),
    )
    assert extract_exif_datetime(path) == EXPECTED


def test_jpeg_skips_leading_xmp_segment(tmp_path):
    path = write_photo(
        tmp_path / "photo.jpg",
        wrap_jpeg(
            make_tiff_with_datetime_original("2026:12:28 12:00:00"),
            leading_xmp=True,
        ),
    )
    assert extract_exif_datetime(path) == EXPECTED


def test_extracts_datetime_original_from_png_webp_and_tiff(tmp_path):
    tiff = make_tiff_with_datetime_original("2026:12:28 12:00:00")
    png_path = write_photo(tmp_path / "photo.png", wrap_png(tiff))
    webp_path = write_photo(tmp_path / "photo.webp", wrap_webp(tiff))
    tiff_path = write_photo(tmp_path / "photo.tiff", tiff)

    assert extract_exif_datetime(png_path) == EXPECTED
    assert extract_exif_datetime(webp_path) == EXPECTED
    assert extract_exif_datetime(tiff_path) == EXPECTED


def test_ifd0_datetime_is_fallback(tmp_path):
    path = write_photo(
        tmp_path / "photo.jpg",
        wrap_jpeg(make_tiff_with_ifd0_datetime("2026:12:28 12:00:00")),
    )
    assert extract_exif_datetime(path) == EXPECTED


def test_datetime_original_has_priority_over_ifd0_datetime(tmp_path):
    tiff = make_tiff_with_both("2026:12:28 12:00:00", "2020:01:01 00:00:00")
    path = write_photo(tmp_path / "photo.jpg", wrap_jpeg(tiff))
    assert extract_exif_datetime(path) == EXPECTED


def test_missing_or_malformed_exif_returns_none(tmp_path):
    plain_jpeg = write_photo(tmp_path / "plain.jpg", b"\xff\xd8\xff\xd9")
    malformed = write_photo(tmp_path / "bad.jpg", b"\xff\xd8\xff\xe1\x00\x20Exif\x00\x00bad")
    empty = write_photo(tmp_path / "empty.jpg", b"")
    text_file = write_photo(tmp_path / "notes.jpg", b"not an image")

    assert extract_exif_datetime(plain_jpeg) is None
    assert extract_exif_datetime(malformed) is None
    assert extract_exif_datetime(empty) is None
    assert extract_exif_datetime(text_file) is None
    assert extract_exif_datetime(tmp_path / "missing.jpg") is None
