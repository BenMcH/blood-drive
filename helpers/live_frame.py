#!/usr/bin/env python3
"""Tag and resize a live screen frame for blood-drive.

Reads a PNG file, optionally downscales it to --max-width, appends a black
footer with a large 8-digit frame id (the model copies these digits into
`propose_desktop_actions.frameId`), writes the tagged PNG and prints a JSON
metadata line on stdout.

Uses Pillow when available (fast path) and falls back to a small stdlib-only
PNG codec otherwise. No project dependency is required.
"""
import argparse
import base64
import io
import json
import os
import struct
import sys
import zlib

DIGITS = {
    "0": [14, 17, 17, 17, 17, 17, 14],
    "1": [2, 6, 10, 18, 31, 2, 2],
    "2": [31, 16, 16, 30, 1, 1, 30],
    "3": [14, 17, 16, 30, 17, 17, 14],
    "4": [2, 6, 10, 18, 31, 2, 2],
    "5": [14, 16, 16, 14, 17, 17, 14],
    "6": [31, 16, 16, 30, 17, 17, 30],
    "7": [31, 1, 2, 4, 8, 8, 8],
    "8": [14, 17, 17, 14, 17, 17, 14],
    "9": [14, 17, 17, 15, 1, 1, 14],
}

PNG_SIG = b"\x89PNG\r\n\x1a\n"


def footer_scale(width):
    # Footer fits 8 digits at six columns per digit plus a margin.
    return max(1, min(4, width // (8 * 6 + 2)))


def draw_digits_rgb(buf, width, content_height, footer_height, scale, frame_id):
    left = max(0, (width - (len(frame_id) * 6 - 1) * scale) // 2)
    top = content_height
    for y in range(footer_height):
        row = (top + y) * width * 3
        buf[row:row + width * 3] = b"\x00" * (width * 3)
    for i, ch in enumerate(frame_id):
        glyph = DIGITS.get(ch)
        if glyph is None:
            continue
        for row, bits in enumerate(glyph):
            for col in range(5):
                if not (bits & (16 >> col)):
                    continue
                for sy in range(scale):
                    py = top + (row + 1) * scale + sy
                    if py >= content_height + footer_height:
                        continue
                    px0 = left + (i * 6 + col) * scale
                    px1 = min(width, px0 + scale)
                    if px1 <= px0:
                        continue
                    off = (py * width + px0) * 3
                    buf[off:off + (px1 - px0) * 3] = b"\xff" * ((px1 - px0) * 3)


def _unfilter(raw, height, stride, bpp):
    out = bytearray()
    prev = bytearray(stride)
    pos = 0
    for _ in range(height):
        if pos >= len(raw):
            raise ValueError("truncated PNG image data")
        ftype = raw[pos]
        pos += 1
        row = bytearray(raw[pos:pos + stride])
        pos += stride
        if len(row) < stride:
            raise ValueError("truncated PNG row")
        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa = abs(p - a)
                pb = abs(p - b)
                pc = abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 0xFF
        elif ftype != 0:
            raise ValueError("unsupported PNG filter %d" % ftype)
        out.extend(row)
        prev = row
    return out


def _samples(row, depth, count):
    if depth == 8:
        return list(row[:count])
    if depth == 16:
        return [row[i * 2] for i in range(count)]
    mask = (1 << depth) - 1
    maxv = mask
    per_byte = 8 // depth
    out = []
    for i in range(count):
        byte = row[i // per_byte]
        shift = 8 - depth * ((i % per_byte) + 1)
        val = (byte >> shift) & mask
        out.append(val * 255 // maxv if maxv else 0)
    return out


def decode_png(data):
    """Decode a non-interlaced PNG into (width, height, RGB bytearray)."""
    if data[:8] != PNG_SIG:
        raise ValueError("not a PNG image")
    pos = 8
    idat = bytearray()
    plte = None
    width = height = depth = ctype = interlace = None
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, ctype, _comp, _filt, interlace = struct.unpack(">IIBBBBB", body[:13])
        elif kind == b"PLTE":
            plte = body
        elif kind == b"IDAT":
            idat.extend(body)
        elif kind == b"IEND":
            break
    if not width or not height or interlace != 0:
        raise ValueError("unsupported PNG (interlaced or empty)")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if channels is None:
        raise ValueError("unsupported PNG color type %s" % ctype)
    bits_pp = channels * depth
    stride = (width * bits_pp + 7) // 8
    bpp = max(1, (bits_pp + 7) // 8)
    raw = zlib.decompress(bytes(idat))
    rows = _unfilter(raw, height, stride, bpp)
    rgb = bytearray(width * height * 3)
    out = 0
    for y in range(height):
        row = rows[y * stride:(y + 1) * stride]
        if ctype == 2 and depth == 8:
            rgb[out:out + width * 3] = row[:width * 3]
            out += width * 3
            continue
        if ctype == 6 and depth == 8:
            for x in range(width):
                p = x * 4
                rgb[out:out + 3] = row[p:p + 3]
                out += 3
            continue
        if ctype == 3:
            idx = _samples(row, depth, width)
            if plte is None:
                raise ValueError("indexed PNG without palette")
            for i in idx:
                p = i * 3
                rgb[out:out + 3] = (plte[p:p + 3] if p + 3 <= len(plte) else b"\x00\x00\x00")
                out += 3
            continue
        samples = _samples(row, depth, width * channels)
        if ctype == 0:  # gray
            for x in range(width):
                g = samples[x]
                rgb[out] = g
                rgb[out + 1] = g
                rgb[out + 2] = g
                out += 3
        elif ctype == 2:  # RGB (16-bit reduced in _samples)
            for x in range(width):
                p = x * 3
                rgb[out:out + 3] = bytes(samples[p:p + 3])
                out += 3
        elif ctype == 4:  # gray + alpha
            for x in range(width):
                g = samples[x * 2]
                rgb[out] = g
                rgb[out + 1] = g
                rgb[out + 2] = g
                out += 3
        elif ctype == 6:  # RGBA (16-bit reduced)
            for x in range(width):
                p = x * 4
                rgb[out:out + 3] = bytes(samples[p:p + 3])
                out += 3
    return width, height, rgb


def encode_png(width, height, rgb):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    stride = width * 3
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(rgb[y * stride:(y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return PNG_SIG + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")


def resize_nearest(rgb, sw, sh, dw, dh):
    out = bytearray(dw * dh * 3)
    for y in range(dh):
        sy = min(sh - 1, y * sh // dh)
        srow = sy * sw * 3
        drow = y * dw * 3
        for x in range(dw):
            sx = min(sw - 1, x * sw // dw)
            out[drow + x * 3:drow + x * 3 + 3] = rgb[srow + sx * 3:srow + sx * 3 + 3]
    return out


def process_with_pillow(data, max_width, frame_id):
    from PIL import Image, ImageDraw

    img = Image.open(io.BytesIO(data)).convert("RGB")
    width, height = img.size
    if max_width and width > max_width:
        height = max(1, int(round(height * max_width / width)))
        width = max_width
        img = img.resize((width, height), Image.Resampling.BILINEAR)
    scale = footer_scale(width)
    footer = 9 * scale
    canvas = Image.new("RGB", (width, height + footer), (0, 0, 0))
    canvas.paste(img, (0, 0))
    draw = ImageDraw.Draw(canvas)
    left = max(0, (width - (len(frame_id) * 6 - 1) * scale) // 2)
    top = height
    for i, ch in enumerate(frame_id):
        glyph = DIGITS.get(ch)
        if glyph is None:
            continue
        for row, bits in enumerate(glyph):
            for col in range(5):
                if not (bits & (16 >> col)):
                    continue
                x0 = left + (i * 6 + col) * scale
                y0 = top + (row + 1) * scale
                draw.rectangle([x0, y0, x0 + scale - 1, y0 + scale - 1], fill=(255, 255, 255))
    out = io.BytesIO()
    canvas.save(out, format="PNG", compress_level=6)
    return width, height + footer, height, footer, out.getvalue()


def process_stdlib(data, max_width, frame_id):
    sw, sh, rgb = decode_png(data)
    width, height = sw, sh
    if max_width and width > max_width:
        height = max(1, int(round(height * max_width / width)))
        width = max_width
        rgb = resize_nearest(rgb, sw, sh, width, height)
    scale = footer_scale(width)
    footer = 9 * scale
    out = bytearray(rgb)
    out.extend(b"\x00" * (width * footer * 3))
    draw_digits_rgb(out, width, height, footer, scale, frame_id)
    return width, height + footer, height, footer, encode_png(width, height + footer, out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--frame-id", required=True)
    ap.add_argument("--max-width", type=int, default=1280)
    ap.add_argument("--no-tag", action="store_true")
    args = ap.parse_args()

    frame_id = "".join(c for c in args.frame_id if c.isdigit())[:8]
    if not frame_id:
        print(json.dumps({"error": "frame id must contain digits"}), flush=True)
        return 2
    with open(args.input, "rb") as f:
        data = f.read()

    content_width, content_height = 0, 0
    width = height = 0
    footer = 0
    out = data
    if not args.no_tag:
        try:
            width, height, content_height, footer, out = process_with_pillow(data, args.max_width, frame_id)
        except ImportError:
            try:
                width, height, content_height, footer, out = process_stdlib(data, args.max_width, frame_id)
            except Exception as exc:
                print(json.dumps({"error": "frame helper failed: %s" % exc}), flush=True)
                return 1
        except Exception as exc:
            print(json.dumps({"error": "frame helper failed: %s" % exc}), flush=True)
            return 1
        content_width = width
    else:
        try:
            width, height, _ = decode_png(data)
        except Exception:
            width, height = 0, 0
        content_width, content_height = width, height
        out = data

    with open(args.output, "wb") as f:
        f.write(out)
    if content_height <= 1:
        scale_y = 1.0
    else:
        scale_y = (height - 1.0) / (content_height - 1.0)
    print(json.dumps({
        "width": width,
        "height": height,
        "content_width": content_width,
        "content_height": content_height,
        "footer": footer,
        "scale_y": scale_y,
        "frame_id": frame_id,
        "bytes": len(out),
    }), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
