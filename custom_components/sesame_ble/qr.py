"""Local screenshot reader: one upright byte-mode QR.

Use Core's Pillow, not a platform-specific barcode library or an external
service. ISO/IEC 18004 Model 2, versions 3..12 only. No camera detection,
perspective correction or general error correction. Treat the central app
icon as known erasures and require consistent parity in every block.
"""

import re
from io import BytesIO
from itertools import product
from threading import Lock
from zlib import crc32

from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.core import HomeAssistant
from PIL import Image

_MAX_FILE = 5 * 1024 * 1024
_DECODING = Lock()


def read_upload(hass: HomeAssistant, file_id: str) -> str | None:
    """Consume a Core token on the executor. Never return raw decoder errors."""
    try:
        with process_uploaded_file(hass, file_id) as path:
            if not _DECODING.acquire(blocking=False):
                return None
            try:
                with path.open("rb") as stream:
                    raw = stream.read(_MAX_FILE + 1)
                return _decode(_pixels(raw))
            finally:
                _DECODING.release()
    except Exception:  # noqa: BLE001
        # Includes missing/expired uploads and malformed image/plugin errors.
        # Exceptions may include filenames, image metadata or credential bytes.
        return None


def _dimensions(width: int, height: int) -> None:
    if (
        min(width, height) < 100
        or max(width, height) > 4096
        or width * height > 6_000_000
    ):
        raise ValueError


def _check_tail(raw: bytes, end: int) -> None:
    """Allow Samsung's SEF envelope without reading its metadata records."""
    if end == len(raw):
        return
    size = int.from_bytes(raw[-8:-4], "little")
    index = len(raw) - 8 - size
    if (
        not raw.endswith(b"SEFT")
        or index <= end
        or size < 24
        or raw[index : index + 4] != b"SEFH"
        or size != 12 + 12 * int.from_bytes(raw[index + 8 : index + 12], "little")
    ):
        raise ValueError


def _png(raw: bytes) -> BytesIO:
    # Strip ancillary metadata before Pillow can expand compressed profiles or
    # log arbitrary chunk names. Bound dimensions before opening the image.
    if raw[:8] != b"\x89PNG\r\n\x1a\n" or raw[8:16] != b"\x00\x00\x00\rIHDR":
        raise ValueError
    _dimensions(int.from_bytes(raw[16:20]), int.from_bytes(raw[20:24]))
    clean = BytesIO(raw[:8])
    clean.seek(8)
    pos = 8
    for _ in range(512):
        end = pos + 12 + int.from_bytes(raw[pos : pos + 4])
        kind = raw[pos + 4 : pos + 8]
        if end > len(raw) or crc32(raw[pos + 4 : end - 4]) != int.from_bytes(
            raw[end - 4 : end]
        ):
            raise ValueError
        if (
            kind in (b"acTL", b"fcTL", b"fdAT")
            or (pos != 8 and kind == b"IHDR")
            or (kind == b"IEND" and end != pos + 12)
            or (kind == b"PLTE" and end - pos > 780)
            or (kind == b"tRNS" and end - pos > 268)
        ):
            raise ValueError
        if kind in (b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"):
            clean.write(raw[pos:end])
        elif not kind[0] & 32:
            raise ValueError
        pos = end
        if kind == b"IEND":
            _check_tail(raw, end)
            return clean
    raise ValueError


def _jpeg(raw: bytes) -> BytesIO:
    """Keep only encoding segments. Drop EXIF, profiles, comments and thumbnails."""
    clean = BytesIO()
    clean.write(raw[:2])
    pos = 2
    frame = False
    scans = 0
    for _ in range(256):
        if pos + 2 > len(raw) or raw[pos] != 255:
            raise ValueError
        marker = raw[pos + 1]
        if marker == 0xD9 and scans:
            _check_tail(raw, pos + 2)
            clean.write(raw[pos : pos + 2])
            return clean
        length = int.from_bytes(raw[pos + 2 : pos + 4])
        end = pos + 2 + length
        if length < 2 or end > len(raw):
            raise ValueError
        if marker in (0xC0, 0xC2):  # baseline or progressive, grayscale or RGB
            if (
                frame
                or length not in (11, 17)
                or raw[pos + 4] != 8
                or length != 8 + 3 * raw[pos + 9]
            ):
                raise ValueError
            _dimensions(
                int.from_bytes(raw[pos + 7 : pos + 9]),
                int.from_bytes(raw[pos + 5 : pos + 7]),
            )
            frame = True
        elif marker == 0xDA:
            scans += 1
            if not frame or scans > 16:
                raise ValueError
            # Entropy bytes include escaped FF and restart markers.
            match = re.compile(rb"\xff[^\x00\xd0-\xd7]").search(raw, end)
            if not match or match.start() == end:
                raise ValueError
            end = match.start()
        elif 0xE0 <= marker <= 0xEF or marker == 0xFE:
            pos = end
            continue
        elif marker not in (0xC4, 0xDB, 0xDD):
            raise ValueError
        clean.write(raw[pos:end])
        pos = end
    raise ValueError


def _pixels(raw: bytes) -> Image.Image:
    if len(raw) > _MAX_FILE:
        raise ValueError
    jpeg = raw.startswith(b"\xff\xd8")
    clean = _jpeg(raw) if jpeg else _png(raw)
    with Image.open(clean, formats=["JPEG" if jpeg else "PNG"]) as image:
        if image.has_transparency_data:
            rgba = image.convert("RGBA")
            gray = rgba.convert("L")
            gray.paste(255, mask=rgba.getchannel("A").point(lambda a: 255 - a))
        else:
            gray = image.convert("L")
    return _locate(gray.point(lambda v: int(v < 128)))


def _finder(line: bytes, center: int) -> tuple[int, int] | None:
    """Measure the five contiguous runs through a finder (1:1:3:1:1)."""
    left = line.rfind(b"\0", 0, center) + 1
    right = line.find(b"\0", center)
    if right - left < 3:
        return None
    a = line.rfind(b"\1", 0, left) + 1
    b = line.find(b"\1", right)
    if not a or b == -1:
        return None
    start = line.rfind(b"\0", 0, a) + 1
    end = line.find(b"\0", b)
    if end == -1:
        end = len(line)
    pitch = (end - start) / 7
    if all(
        abs(width - pitch) <= min(1.5, pitch * 0.5)
        for width in (a - start, left - a, b - right, end - b)
    ):
        return start, end
    return None


def _locate(dark: Image.Image) -> Image.Image:
    """Require exactly three square bullseyes, including across unrelated codes."""
    rows = dark.tobytes()
    cols = dark.transpose(Image.Transpose.TRANSPOSE).tobytes()
    w, h = dark.size
    found = []
    probes = 0
    # Every three-module center crosses a sampled row, even at one pixel/module.
    for y in range(0, h, 3):
        row = rows[y * w : (y + 1) * w]
        for run in re.finditer(rb"\x01{3,}", row):
            probes += 1
            if probes > 100_000:
                raise ValueError
            x = (run.start() + run.end()) // 2
            if not (horizontal := _finder(row, x)):
                continue
            if not (vertical := _finder(cols[x * h : (x + 1) * h], y)):
                continue
            lft, right = horizontal
            top, bottom = vertical
            side = right - lft
            box = (lft, top, right, bottom)
            if abs(bottom - top - side) > 2 or side > min(w, h) // 3:
                continue
            # JPEG ringing can move a thresholded edge by a pixel between rows.
            if any(all(abs(a - b) <= 1 for a, b in zip(box, old)) for old in found):
                continue
            if abs(2 * y - top - bottom) > side * 0.5:
                continue
            # Check all rings, not just a pair of intersecting data runs.
            if all(
                dark.getpixel(
                    (
                        lft + (2 * i + 1) * side // 14,
                        top + (2 * j + 1) * (bottom - top) // 14,
                    )
                )
                == (max(abs(i - 3), abs(j - 3)) != 2)
                for i, j in product(range(7), repeat=2)
            ):
                found.append(box)
                if len(found) > 3:
                    raise ValueError
    if len(found) != 3:
        raise ValueError
    tl, tr, bl = sorted(found, key=lambda box: box[0] + box[1])
    if tr[0] < bl[0]:
        tr, bl = bl, tr
    left, top, right, bottom = tl[0], tl[1], tr[2], bl[3]
    if (
        abs(left - bl[0]) > 2
        or abs(top - tr[1]) > 2
        or abs(right - left - (bottom - top)) > 2
    ):
        raise ValueError
    return dark.crop((left, top, right, bottom))


# (number of blocks, parity bytes per block), indexed by format bits
# M, L, H, Q. Longer blocks follow shorter blocks (one more data byte).
_BLOCKS = {
    3: ((1, 26), (1, 15), (2, 22), (2, 18)),
    4: ((2, 18), (1, 20), (4, 16), (2, 26)),
    5: ((2, 24), (1, 26), (4, 22), (4, 18)),
    6: ((4, 16), (2, 18), (4, 28), (4, 24)),
    7: ((4, 18), (2, 20), (5, 26), (6, 18)),
    8: ((4, 22), (2, 24), (6, 26), (6, 22)),
    9: ((5, 22), (2, 30), (8, 24), (8, 20)),
    10: ((5, 26), (4, 18), (8, 28), (8, 24)),
    11: ((5, 30), (4, 20), (11, 24), (8, 28)),
    12: ((8, 22), (4, 24), (11, 28), (10, 26)),
}


def _format(grid: Image.Image) -> int:
    # The two timing lines identify the module pitch within the detected square.
    n = grid.width
    for i in range(8, n - 8):
        if grid.getpixel((6, i)) != 1 - i % 2 or grid.getpixel((i, 6)) != 1 - i % 2:
            raise ValueError
    coords = [(8, y) for y in (0, 1, 2, 3, 4, 5, 7, 8)] + [
        (x, 8) for x in (7, 5, 4, 3, 2, 1, 0)
    ]
    word = sum(grid.getpixel(xy) << i for i, xy in enumerate(coords)) ^ 0x5412
    remainder = word
    while remainder.bit_length() > 10:
        remainder ^= 0x537 << (remainder.bit_length() - 11)
    if remainder:
        raise ValueError
    return word >> 10


def _positions(n: int):
    """Zigzag in two-column stripes, skipping all function patterns."""
    reserved = set()
    for x, y in ((0, 0), (n - 8, 0), (0, n - 8)):
        reserved.update(product(range(x, min(n, x + 9)), range(y, min(n, y + 9))))
    centers = [6, n - 7]
    if n >= 45:  # v7+ also carries version information in two 3x6 areas
        centers.append(n // 2)
        for x, y in product(range(6), range(n - 11, n - 8)):
            reserved.update(((x, y), (y, x)))
    for x, y in product(centers, repeat=2):
        if (x, y) not in reserved:
            reserved.update(product(range(x - 2, x + 3), range(y - 2, y + 3)))
    rows = range(n - 1, -1, -1)
    for right in range(n - 1, 0, -2):
        if right <= 6:
            right -= 1
        for y in rows:
            for x in (right, right - 1):
                if y != 6 and (x, y) not in reserved:
                    yield x, y
        rows = rows[::-1]


def _words(grid: Image.Image, mask: int):
    n = grid.width
    bits = iter(_positions(n))
    for group in zip(*[bits] * 8):
        value = 0
        radius = n
        for x, y in group:
            a, b = x * y % 2, x * y % 3
            flip = (
                (x + y) % 2,
                y % 2,
                x % 3,
                (x + y) % 3,
                (y // 2 + x // 3) % 2,
                a + b,
                (a + b) % 2,
                ((x + y) % 2 + b) % 2,
            )[mask] == 0
            value = value * 2 + (grid.getpixel((x, y)) ^ flip)
            dx, dy = abs(x - n // 2), abs(y - n // 2)
            # The four corners of a 7x7 square are outside the round icon.
            # At v3-L including them costs 12 erasures; only 11 are safe.
            if n == 29 and dx == dy == 3:
                continue
            radius = min(radius, max(dx, dy))
        yield value, radius


# QR Reed-Solomon field: powers of the primitive element 2.
_EXP = [1]
for _ in range(254):
    _EXP.append((_EXP[-1] << 1) ^ (0x11D if _EXP[-1] & 128 else 0))
_LOG = {v: i for i, v in enumerate(_EXP)}


def _mul(a: int, b: int) -> int:
    return _EXP[(_LOG[a] + _LOG[b]) % 255] if a and b else 0


def _repair(block, parity: int, radius: int) -> bytes:
    values = [v for v, _ in block]
    # Each parity root gives one equation in the missing central symbols.
    sums = []
    for root in _EXP[:parity]:
        s = 0
        for v in values:
            s = _mul(s, root) ^ v
        sums.append(s)
    if any(sums):
        missing = [i for i, (_, r) in enumerate(block) if r <= radius]
        if not missing or len(missing) > parity - 4:
            raise ValueError
        rows = [
            [_EXP[(k * (len(values) - 1 - i)) % 255] for i in missing] + [s]
            for k, s in enumerate(sums)
        ]
        # Distinct symbol positions give a Vandermonde system. Keep at least
        # four independent parity checks beyond those needed for the icon.
        for col in range(len(missing)):
            inv = _EXP[-_LOG[rows[col][col]]]
            pivot = rows[col] = [_mul(v, inv) for v in rows[col]]
            for j, row in enumerate(rows):
                if j != col and row[col]:
                    rows[j] = [a ^ _mul(row[col], b) for a, b in zip(row, pivot)]
        if any(row[-1] for row in rows[len(missing) :]):
            raise ValueError
        for i, row in zip(missing, rows):
            values[i] ^= row[-1]
    return bytes(values[:-parity])


def _decode(image: Image.Image) -> str:
    for version, layouts in _BLOCKS.items():
        n = 17 + 4 * version
        if image.width < 3 * n:
            break
        grid = image.resize((n, n), Image.Resampling.NEAREST)
        try:
            fmt = _format(grid)
        except ValueError:
            continue
        count, parity = layouts[fmt >> 3]
        words = list(_words(grid, fmt % 8))
        short, extra = divmod(len(words), count)
        blocks = [[] for _ in range(count)]
        source = iter(words)
        for col in range(short + 1):
            for j, block in enumerate(blocks):
                if col != short - parity or j >= count - extra:
                    block.append(next(source))
        # Keep four spare checks even in the single low-parity v4-L block.
        radius = 3 if version == 4 else n // 8
        data = b"".join(_repair(block, parity, radius) for block in blocks)
        bits = "".join(f"{v:08b}" for v in data)
        bits = bits.removeprefix("011100011010")  # optional UTF-8 ECI 26
        start = 12 if version < 10 else 20
        end = start + 8 * int(bits[4:start], 2)
        if bits[:4] != "0100" or end > len(bits) or "1" in bits[end : end + 4]:
            raise ValueError
        text = bytes(int(bits[i : i + 8], 2) for i in range(start, end, 8)).decode()
        if not text.startswith("ssm://UI?"):
            raise ValueError
        return text
    raise ValueError
