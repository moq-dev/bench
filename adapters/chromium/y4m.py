"""Write processor I420 frames to a single-size epoch-1 capture."""

from collections import Counter
import struct

from PIL import Image

LARGEST = 1280, 720
MARKER = b"FRAME\n"


def header(width, height):
    return f"YUV4MPEG2 W{width} H{height} F30:1 Ip A1:1 C420jpeg\n".encode()


def offset(size, index):
    """Where a frame starts in a capture whose frames all have this size."""
    width, height = size
    return len(header(width, height)) + index * (len(MARKER) + width * height * 3 // 2)


def append(stream, data):
    """Store a native frame where a 720p capture holds it, and return its decoded dimensions."""
    width, height = struct.unpack_from("<HH", data)
    chroma = ((width + 1) // 2) * ((height + 1) // 2)
    if not 0 < width <= LARGEST[0] or not 0 < height <= LARGEST[1] or len(data) != 4 + width * height + 2 * chroma:
        raise ValueError("invalid I420 frame")
    start = stream.tell() or offset(LARGEST, 0)
    stream.seek(start)
    stream.write(MARKER)
    stream.write(memoryview(data)[4:])
    stream.seek(start + offset(LARGEST, 1) - offset(LARGEST, 0))
    return width, height


def finish(stream, sizes, top=(0, 0)):
    """Give all frames the largest received geometry, or the ladder's top, in place. Return native counts for adapter.json."""
    width, height = max(sizes, key=lambda size: size[0] * size[1], default=LARGEST)
    width, height = max(width, top[0]), max(height, top[1])
    # grader.y4m.Video requires 192x120. Keep a 16:9 canvas for tiny layers.
    if width < 192 or height < 120:
        width, height = max(width, 320), max(height, 180)
    canvas = width + width % 2, height + height % 2
    stream.seek(0)
    stream.write(header(*canvas))
    for index, (w, h) in enumerate(sizes):
        # Y4M has one geometry. Preserve matching frames byte for byte.
        if (w, h) == canvas == LARGEST:
            continue
        # No frame ends past where the next one was stored, so read each before writing it.
        stream.seek(offset(LARGEST, index) + len(MARKER))
        planes = []
        for divisor in (1, 2, 2):
            size = (w + divisor - 1) // divisor, (h + divisor - 1) // divisor
            plane = stream.read(size[0] * size[1])
            if (w, h) != canvas:
                target = canvas[0] // divisor, canvas[1] // divisor
                plane = Image.frombytes("L", size, plane).resize(target, Image.Resampling.BILINEAR).tobytes()
            planes.append(plane)
        stream.seek(offset(canvas, index))
        stream.writelines([MARKER, *planes])
    stream.truncate(offset(canvas, len(sizes)))
    return dict(Counter(f"{w}x{h}" for w, h in sizes))
