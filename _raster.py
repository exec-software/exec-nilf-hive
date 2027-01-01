"""Convert the SDK's lossless picture formats to top-down BGR24 scanlines."""

import struct

_TGA = struct.Struct("<BBB9xHHBB")
_IHDR = struct.Struct(">IIBBBBB")


def tga_header(width, height):
    return _TGA.pack(0, 0, 2, width, height, 24, 32)


def decode_tga(data, layout):
    """Accept only Stillwater's uncompressed, top-left, 24-bit TGA layout."""
    if len(data) < _TGA.size:
        raise ValueError("truncated TGA header")
    width, height = struct.unpack_from("<HH", data, 12)
    size = 3 * width * height
    layout("bgr24", width, height, size)
    if data[:_TGA.size] != tga_header(width, height) or len(data) != _TGA.size + size:
        raise ValueError("expected a complete top-left BGR24 TGA with no extra fields")
    return width, height, data[_TGA.size:]


def _paeth(left, above, corner):
    # https://www.w3.org/TR/png-3/#Filtering specifies the tie order.
    prediction = left + above - corner
    a, b, c = abs(prediction - left), abs(prediction - above), abs(prediction - corner)
    if a <= b and a <= c:
        return left
    return above if b <= c else corner


def _unfilter(scanlines, stride, height):
    # Predict in RGB order. Only the output buffer uses BGR order.
    previous = bytes(stride)
    pixels = bytearray(stride * height)
    for y in range(height):
        start = y * (stride + 1)
        mode = scanlines[start]
        if mode > 4:
            raise ValueError("unknown PNG scanline filter")
        row = bytearray(scanlines[start + 1:start + 1 + stride])
        if mode:
            for i in range(stride):
                left = row[i - 3] if i >= 3 else 0
                above = previous[i]
                if mode == 1:
                    delta = left
                elif mode == 2:
                    delta = above
                elif mode == 3:
                    delta = (left + above) // 2
                else:
                    delta = _paeth(left, above, previous[i - 3] if i >= 3 else 0)
                row[i] = (row[i] + delta) & 255
        pos = y * stride
        for channel in range(3):
            pixels[pos + channel:pos + stride:3] = row[2 - channel::3]
        previous = row
    return bytes(pixels)


def decode_png(data, layout):
    """Decode a bounded, opaque RGB8 PNG with only IHDR, IDAT and IEND."""
    import zlib

    view = memoryview(data)

    def chunk(pos):
        if pos + 12 > len(data):
            raise ValueError("truncated PNG chunk")
        size, tag = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + size
        if end + 4 > len(data):
            raise ValueError("truncated PNG payload")
        if zlib.crc32(view[pos + 4:end]) != struct.unpack_from(">I", data, end)[0]:
            raise ValueError("PNG chunk checksum mismatch")
        return tag, view[pos + 8:end], end + 4

    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("expected a PNG signature")
    tag, header, pos = chunk(8)
    if tag != b"IHDR" or len(header) != _IHDR.size:
        raise ValueError("expected a PNG header")
    width, height, depth, color, compression, filtering, interlace = _IHDR.unpack(header)
    if (depth, color, compression, filtering, interlace) != (8, 2, 0, 0, 0):
        raise ValueError("expected a noninterlaced RGB8 PNG")
    stride = width * 3
    layout("bgr24", width, height, stride * height)
    compressed = bytearray()
    tag, body, pos = chunk(pos)
    while tag == b"IDAT":
        compressed.extend(body)
        tag, body, pos = chunk(pos)
    if not compressed or tag != b"IEND" or body or pos != len(data):
        raise ValueError("expected only consecutive PNG data chunks followed by IEND")

    expected = (stride + 1) * height
    decoder = zlib.decompressobj()
    try:
        scanlines = decoder.decompress(compressed, expected + 1)
    except zlib.error as exc:
        raise ValueError("invalid compressed PNG data") from exc
    if (len(scanlines) != expected or not decoder.eof
            or decoder.unused_data or decoder.unconsumed_tail):
        raise ValueError("expected one complete PNG stream with the declared dimensions")
    return width, height, _unfilter(scanlines, stride, height)
