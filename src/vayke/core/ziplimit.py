"""Reading a zip member with a hard limit on what decompression may produce.

``zipfile`` caps Deflate output per read (it passes ``max_length``), but it hands BZIP2 and LZMA
data to their decompressors whole: one read of a few kilobytes from a forged archive can grow to
hundreds of megabytes in memory before anything is checked. Here every decompressor call gives at
most ``chunk`` bytes, the total never passes the size the archive declares (or the caller's limit),
and the CRC is checked at the end.
"""
from __future__ import annotations

import bz2
import copy
import lzma
import struct
import zipfile
import zlib
from typing import Iterator

CHUNK = 64 * 1024
SUPPORTED = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA})


class ZipLimitError(Exception):
    """A member is larger than allowed, damaged, or compressed in a way that is not read here."""


def iter_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, *, limit: int | None = None,
                chunk: int = CHUNK) -> Iterator[bytes]:
    """The member's bytes, ``chunk`` at most at a time. Raises ``ZipLimitError`` past ``limit``
    (default: the size the archive declares) and for a damaged or unsupported member."""
    cap = info.file_size if limit is None else min(limit, info.file_size)
    if limit is not None and info.file_size > limit:
        raise ZipLimitError("too large")
    kind = info.compress_type
    if kind not in SUPPORTED:
        raise ZipLimitError("unsupported compression")
    total = 0
    try:
        if kind in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            # zipfile itself never decompresses more than asked for here, and stops at the declared size
            with zf.open(info) as f:
                while True:
                    block = f.read(chunk)
                    if not block:
                        return
                    total += len(block)
                    if total > cap:
                        raise ZipLimitError("too large")
                    yield block
        yield from _iter_compressed(zf, info, cap, chunk)
    except (zipfile.BadZipFile, EOFError, OSError, zlib.error, lzma.LZMAError, RuntimeError, ValueError,
            NotImplementedError, struct.error) as exc:
        raise ZipLimitError("damaged") from exc


def _iter_compressed(zf: zipfile.ZipFile, info: zipfile.ZipInfo, cap: int, chunk: int) -> Iterator[bytes]:
    # The raw compressed bytes: the same member read as "stored", with its compressed size and no CRC
    # check (the CRC is of the decompressed data, checked below).
    raw = copy.copy(info)
    raw.compress_type = zipfile.ZIP_STORED
    raw.file_size = info.compress_size
    raw.CRC = None
    with zf.open(raw) as f:
        if info.compress_type == zipfile.ZIP_BZIP2:
            decomp = bz2.BZ2Decompressor()
        else:
            head = f.read(4)  # LZMA SDK version, then the size of the properties that follow
            if len(head) < 4:
                raise ZipLimitError("damaged")
            (size,) = struct.unpack("<H", head[2:4])
            props = f.read(size)
            decomp = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[
                lzma._decode_filter_properties(lzma.FILTER_LZMA1, props)])  # as zipfile itself does
        total, crc = 0, 0
        while not decomp.eof:
            if decomp.needs_input:
                data = f.read(chunk)
                if not data:
                    break
            else:
                data = b""  # output is still waiting from earlier input
            out = decomp.decompress(data, max_length=chunk)
            total += len(out)
            if total > cap:
                raise ZipLimitError("too large")
            crc = zlib.crc32(out, crc)
            if out:
                yield out
        if total != info.file_size or (info.CRC is not None and crc != info.CRC):
            raise ZipLimitError("damaged")


def read_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    """The whole member, never more than ``limit`` bytes in memory. Raises ``ZipLimitError``."""
    return b"".join(iter_member(zf, info, limit=limit))
