"""Write processor I420 frames to a 1280x720 epoch-1 capture."""

from collections import Counter
import struct

from PIL import Image

CANVAS = 1280, 720
MARKER = b"FRAME\n"

HEADER = b"YUV4MPEG2 W1280 H720 F30:1 Ip A1:1 C420jpeg\n"
SLOT = len(MARKER) + CANVAS[0] * CANVAS[1] * 3 // 2


def append(stream, data):
    """Store a native frame in its 720p slot, and return its decoded dimensions."""
    width, height = struct.unpack_from("<HH", data)
    chroma = ((width + 1) // 2) * ((height + 1) // 2)
    if not 0 < width <= CANVAS[0] or not 0 < height <= CANVAS[1] or len(data) != 4 + width * height + 2 * chroma:
        raise ValueError("invalid I420 frame")
    start = stream.tell() or len(HEADER)
    stream.seek(start)
    stream.write(MARKER)
    stream.write(memoryview(data)[4:])
    stream.seek(start + SLOT)
    return width, height


def finish(stream, sizes):
    """Enlarge smaller frames in place. Return native counts for adapter.json.

    Bilinear, because Chromium's compositor and MoQ's player window both enlarge that way.
    """
    stream.seek(0)
    stream.write(HEADER)
    for index, (width, height) in enumerate(sizes):
        # Keep native frames byte for byte.
        if (width, height) == CANVAS:
            continue
        start = len(HEADER) + index * SLOT + len(MARKER)
        stream.seek(start)
        planes = []
        for divisor in (1, 2, 2):
            size = (width + divisor - 1) // divisor, (height + divisor - 1) // divisor
            plane = Image.frombytes("L", size, stream.read(size[0] * size[1]))
            target = CANVAS[0] // divisor, CANVAS[1] // divisor
            planes.append(plane.resize(target, Image.Resampling.BILINEAR).tobytes())
        stream.seek(start)
        stream.writelines(planes)
    stream.truncate(len(HEADER) + len(sizes) * SLOT)
    return dict(Counter(f"{width}x{height}" for width, height in sizes))
