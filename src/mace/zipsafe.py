"""Bounded ZIP member reading.

Sizes in ZIP headers are attacker data. ``ZipFile.read`` inflates the complete
compressed stream before it applies the declared size, so a small archive can
allocate gigabytes. These helpers inflate under a hard cap and reject members
whose stream does not match the declared size and checksum.
"""

import struct
import zipfile
import zlib

from .errors import MaceError

CHUNK = 1024 * 1024


def read_entry(payload, info, keep=True):
    """Return one member's bytes (or its verified size when ``keep`` is false)."""
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise MaceError("UNSUPPORTED_FORMAT", "Archive uses an unsupported compression method.")
    view = memoryview(payload)
    header = view[info.header_offset : info.header_offset + 30]
    if len(header) != 30 or bytes(header[:4]) != b"PK\x03\x04":
        raise zipfile.BadZipFile("Missing local file header.")
    name_length, extra_length = struct.unpack("<HH", header[26:30])
    start = info.header_offset + 30 + name_length + extra_length
    raw = view[start : start + info.compress_size]
    if len(raw) != info.compress_size:
        raise zipfile.BadZipFile("Truncated archive member.")
    output, size, checksum = bytearray(), 0, 0
    if info.compress_type == zipfile.ZIP_STORED:
        if info.compress_size != info.file_size:
            raise zipfile.BadZipFile("Stored member size mismatch.")
        size, checksum = len(raw), zlib.crc32(raw)
        if keep:
            output += raw
    else:
        inflater = zlib.decompressobj(-zlib.MAX_WBITS)
        pending = raw
        while not inflater.eof:
            block = inflater.decompress(pending, CHUNK)
            size += len(block)
            if size > info.file_size:
                raise zipfile.BadZipFile("Member inflates beyond its declared size.")
            checksum = zlib.crc32(block, checksum)
            if keep:
                output += block
            pending = inflater.unconsumed_tail
            if not block and not pending:
                break
        if not inflater.eof or size != info.file_size:
            raise zipfile.BadZipFile("Member size does not match its header.")
    if checksum != info.CRC:
        raise zipfile.BadZipFile("Member checksum mismatch.")
    return bytes(output) if keep else size
