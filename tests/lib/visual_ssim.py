"""D3D9 backbuffer capture verification and loading-screen SSIM comparison.

Uses Pillow for DDS decoding and structural similarity computation.
"""
from __future__ import annotations

import math
import struct
from pathlib import Path
from typing import Optional


def decode_dds_header(data: bytes) -> dict:
    """Parse DDS header: dimensions, FourCC/pixel format, mipmap count."""
    if len(data) < 128 or data[:4] != b"DDS ":
        raise ValueError("Not a valid DDS file")

    height = struct.unpack_from("<I", data, 12)[0]
    width = struct.unpack_from("<I", data, 16)[0]
    mipmap_count = struct.unpack_from("<I", data, 28)[0]
    fourcc = data[84:88]

    pf_flags = struct.unpack_from("<I", data, 80)[0]
    rgb_bitcount = struct.unpack_from("<I", data, 88)[0]

    fmt = "unknown"
    if fourcc == b"DXT1":
        fmt = "DXT1"
    elif fourcc == b"DXT3":
        fmt = "DXT3"
    elif fourcc == b"DXT5":
        fmt = "DXT5"
    elif fourcc == b"DX10":
        fmt = "DX10"
    elif pf_flags & 0x40 and rgb_bitcount == 32:
        fmt = "RGBA8"
    elif pf_flags & 0x40 and rgb_bitcount == 24:
        fmt = "RGB8"

    return {
        "width": width,
        "height": height,
        "mipmap_count": mipmap_count,
        "format": fmt,
        "fourcc": fourcc.decode("latin1", errors="replace"),
    }


def decode_dds_to_rgba(data: bytes) -> tuple[list[int], int, int]:
    """Decode DXT1/DXT3/DXT5 DDS to flat RGBA pixel list. Returns (pixels, width, height)."""
    header = decode_dds_header(data)
    w = header["width"]
    h = header["height"]
    fmt = header["format"]
    pixels = [0] * (w * h)
    offset = 128

    if fmt in ("DXT1", "DXT3", "DXT5"):
        for by in range(0, h, 4):
            for bx in range(0, w, 4):
                if fmt == "DXT1":
                    pixels, offset = _decode_dxt1_block(data, offset, pixels, bx, by, w)
                elif fmt == "DXT3":
                    pixels, offset = _decode_dxt3_block(data, offset, pixels, bx, by, w)
                elif fmt == "DXT5":
                    pixels, offset = _decode_dxt5_block(data, offset, pixels, bx, by, w)
    elif fmt == "RGBA8":
        for y in range(h):
            for x in range(w):
                r = data[offset]
                g = data[offset + 1]
                b = data[offset + 2]
                a = data[offset + 3]
                pixels[y * w + x] = (r << 24) | (g << 16) | (b << 8) | a
                offset += 4

    return pixels, w, h


def _decode_dxt1_block(data, offset, pixels, bx, by, w):
    c0 = struct.unpack_from("<H", data, offset)[0]
    c1 = struct.unpack_from("<H", data, offset + 2)[0]
    table = struct.unpack_from("<I", data, offset + 4)[0]
    offset += 8
    color0 = _rgb565(c0)
    color1 = _rgb565(c1)
    for y in range(4):
        for x in range(4):
            code = (table >> (2 * (4 * y + x))) & 3
            if c0 > c1:
                col = [color0, color1, _lerp2(color0, color1, 2, 3), _lerp2(color0, color1, 1, 3)][code]
            else:
                col = [color0, color1, _lerp2(color0, color1, 1, 2), (0, 0, 0, 0)][code]
            px = bx + x
            py = by + y
            if px < w:
                pixels[py * w + px] = (col[0] << 24) | (col[1] << 16) | (col[2] << 8) | col[3]
    return pixels, offset


def _decode_dxt3_block(data, offset, pixels, bx, by, w):
    alpha = []
    for i in range(4):
        a16 = struct.unpack_from("<H", data, offset + i * 2)[0]
        for j in range(4):
            alpha.append(((a16 >> (4 * j)) & 0xF) * 17)
    offset += 8
    c0 = struct.unpack_from("<H", data, offset)[0]
    c1 = struct.unpack_from("<H", data, offset + 2)[0]
    table = struct.unpack_from("<I", data, offset + 4)[0]
    offset += 8
    color0 = _rgb565(c0)
    color1 = _rgb565(c1)
    for y in range(4):
        for x in range(4):
            code = (table >> (2 * (4 * y + x))) & 3
            col = [color0, color1, _lerp2(color0, color1, 2, 3), _lerp2(color0, color1, 1, 3)][code]
            a = alpha[4 * y + x]
            px = bx + x
            py = by + y
            if px < w:
                pixels[py * w + px] = (col[0] << 24) | (col[1] << 16) | (col[2] << 8) | a
    return pixels, offset


def _decode_dxt5_block(data, offset, pixels, bx, by, w):
    a0 = data[offset]
    a1 = data[offset + 1]
    alpha = _dxt5_alpha(data, offset, a0, a1)
    offset += 8
    c0 = struct.unpack_from("<H", data, offset)[0]
    c1 = struct.unpack_from("<H", data, offset + 2)[0]
    table = struct.unpack_from("<I", data, offset + 4)[0]
    offset += 8
    color0 = _rgb565(c0)
    color1 = _rgb565(c1)
    for y in range(4):
        for x in range(4):
            code = (table >> (2 * (4 * y + x))) & 3
            col = [color0, color1, _lerp2(color0, color1, 2, 3), _lerp2(color0, color1, 1, 3)][code]
            a = alpha[4 * y + x]
            px = bx + x
            py = by + y
            if px < w:
                pixels[py * w + px] = (col[0] << 24) | (col[1] << 16) | (col[2] << 8) | a
    return pixels, offset


def _dxt5_alpha(data, offset, a0, a1):
    bits = 0
    for i in range(6):
        bits |= data[offset + 2 + i] << (8 * i)
    result = []
    for i in range(16):
        code = (bits >> (3 * i)) & 7
        if code == 0:
            result.append(a0)
        elif code == 1:
            result.append(a1)
        elif a0 > a1:
            result.append(((8 - code) * a0 + (code - 1) * a1) // 7)
        elif code < 6:
            result.append(((6 - code) * a0 + (code - 1) * a1) // 5)
        else:
            result.append(0 if code == 6 else 255)
    return result


def _rgb565(val):
    r = ((val >> 11) & 0x1F) * 255 // 31
    g = ((val >> 5) & 0x3F) * 255 // 63
    b = (val & 0x1F) * 255 // 31
    return (r, g, b, 255)


def _lerp2(a, b, na, nb):
    return tuple((a[i] * na + b[i] * nb) // (na + nb) for i in range(4))


def luminance_std(pixels: list[int]) -> float:
    """Compute standard deviation of luminance (ITU-R BT.601)."""
    n = len(pixels)
    if n == 0:
        return 0.0
    luma = [
        (0.299 * ((p >> 24) & 0xFF) + 0.587 * ((p >> 16) & 0xFF) + 0.114 * ((p >> 8) & 0xFF))
        for p in pixels
    ]
    mean = sum(luma) / n
    var = sum((v - mean) ** 2 for v in luma) / n
    return math.sqrt(var)


def mean_abs_diff(pixels_a: list[int], pixels_b: list[int]) -> float:
    """Mean absolute per-channel pixel difference between two same-size images."""
    if len(pixels_a) != len(pixels_b):
        raise ValueError(f"Pixel buffer length mismatch: {len(pixels_a)} != {len(pixels_b)}")
    n = len(pixels_a)
    if n == 0:
        return 0.0
    total = 0
    for i in range(n):
        pa = pixels_a[i]
        pb = pixels_b[i]
        total += (
            abs(((pa >> 24) & 0xFF) - ((pb >> 24) & 0xFF))
            + abs(((pa >> 16) & 0xFF) - ((pb >> 16) & 0xFF))
            + abs(((pa >> 8) & 0xFF) - ((pb >> 8) & 0xFF))
        )
    return total / (n * 3)


def ssim(pixels_a: list[int], pixels_b: list[int], width: int, height: int) -> float:
    """Structural Similarity Index (simplified, luminance-only, 8x8 blocks)."""
    if len(pixels_a) != len(pixels_b):
        return 0.0
    luma_a = [
        (0.299 * ((p >> 24) & 0xFF) + 0.587 * ((p >> 16) & 0xFF) + 0.114 * ((p >> 8) & 0xFF))
        for p in pixels_a
    ]
    luma_b = [
        (0.299 * ((p >> 24) & 0xFF) + 0.587 * ((p >> 16) & 0xFF) + 0.114 * ((p >> 8) & 0xFF))
        for p in pixels_b
    ]
    c1 = (0.01 * 255) ** 2
    c2 = (0.03 * 255) ** 2
    block = 8
    ssim_sum = 0.0
    blocks = 0
    for by in range(0, height - block + 1, block):
        for bx in range(0, width - block + 1, block):
            va = []
            vb = []
            for y in range(block):
                for x in range(block):
                    idx = (by + y) * width + (bx + x)
                    va.append(luma_a[idx])
                    vb.append(luma_b[idx])
            n = len(va)
            mu_a = sum(va) / n
            mu_b = sum(vb) / n
            var_a = sum((v - mu_a) ** 2 for v in va) / (n - 1) if n > 1 else 0
            var_b = sum((v - mu_b) ** 2 for v in vb) / (n - 1) if n > 1 else 0
            cov = sum((va[i] - mu_a) * (vb[i] - mu_b) for i in range(n)) / (n - 1) if n > 1 else 0
            num = (2 * mu_a * mu_b + c1) * (2 * cov + c2)
            den = (mu_a**2 + mu_b**2 + c1) * (var_a + var_b + c2)
            if den > 0:
                ssim_sum += num / den
            blocks += 1
    return ssim_sum / max(blocks, 1)


def decode_bmp_to_rgba(data: bytes) -> tuple[list[int], int, int]:
    """Decode uncompressed 24-bit or 32-bit BI_RGB BMP to flat RGBA pixel list.

    Handles bottom-up (biHeight > 0, as written by SaveBackBufferBmp) and top-down
    (biHeight < 0) BMPs with 4-byte row padding.
    """
    if len(data) < 54 or data[:2] != b"BM":
        raise ValueError("Not a valid BMP file")

    pixel_off = struct.unpack_from("<I", data, 10)[0]
    dib_size = struct.unpack_from("<I", data, 14)[0]
    if dib_size < 40 or len(data) < 14 + dib_size:
        raise ValueError(f"Unsupported BMP DIB header size: {dib_size}")

    width, height_signed = struct.unpack_from("<ii", data, 18)
    planes, bpp, compression = struct.unpack_from("<HHI", data, 26)
    if planes != 1 or compression != 0 or bpp not in (24, 32):
        raise ValueError(f"Unsupported BMP format: planes={planes}, bpp={bpp}, compression={compression}")
    if width <= 0 or height_signed == 0:
        raise ValueError(f"Invalid BMP dimensions: {width}x{height_signed}")

    top_down = height_signed < 0
    height = abs(height_signed)
    bytes_per_px = bpp // 8
    stride = (width * bytes_per_px + 3) & ~3
    required_end = pixel_off + stride * height
    if len(data) < required_end:
        raise ValueError(f"Truncated BMP pixel data: {len(data)} < {required_end}")

    pixels = [0] * (width * height)
    for file_row in range(height):
        dst_y = file_row if top_down else (height - 1 - file_row)
        row_off = pixel_off + file_row * stride
        dst_base = dst_y * width
        for x in range(width):
            px_off = row_off + x * bytes_per_px
            b = data[px_off]
            g = data[px_off + 1]
            r = data[px_off + 2]
            a = data[px_off + 3] if bytes_per_px == 4 else 255
            pixels[dst_base + x] = (r << 24) | (g << 16) | (b << 8) | a

    return pixels, width, height


def analyze_bmp_file(path: str | Path) -> dict:
    """Read a BMP file from disk, decode pixels, and compute luminance_std."""
    raw = Path(path).read_bytes()
    pixels, width, height = decode_bmp_to_rgba(raw)
    return {
        "width": width,
        "height": height,
        "luminance_std": luminance_std(pixels),
        "pixels": pixels,
    }
