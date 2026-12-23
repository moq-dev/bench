"""Write processor I420 frames to a single-size epoch-1 capture."""

from collections import Counter
import struct

from PIL import Image


def append(stream, data):
    """Store a native frame and return its decoded dimensions in file order."""
    width, height = struct.unpack_from("<HH", data)
    chroma = ((width + 1) // 2) * ((height + 1) // 2)
    if not 0 < width <= 1280 or not 0 < height <= 720 or len(data) != 4 + width * height + 2 * chroma:
        raise ValueError("invalid I420 frame")
    stream.write(memoryview(data)[4:])
    return width, height


def finish(stream, sizes, output):
    """Write the largest received geometry and return native counts for adapter.json."""
    width, height = max(sizes, key=lambda size: size[0] * size[1], default=(1280, 720))
    # grader.y4m.Video requires 192x120. Keep a 16:9 canvas for tiny layers.
    if width < 192 or height < 120:
        width, height = max(width, 320), max(height, 180)
    width += width % 2
    height += height % 2
    stream.seek(0)
    output.write(f"YUV4MPEG2 W{width} H{height} F30:1 Ip A1:1 C420jpeg\n".encode())
    for w, h in sizes:
        output.write(b"FRAME\n")
        # Y4M has one geometry. Preserve matching frames byte for byte.
        if (w, h) == (width, height):
            output.write(stream.read(w * h * 3 // 2))
            continue
        for divisor in (1, 2, 2):
            size = (w + divisor - 1) // divisor, (h + divisor - 1) // divisor
            plane = Image.frombytes("L", size, stream.read(size[0] * size[1]))
            target = width // divisor, height // divisor
            output.write(plane.resize(target, Image.Resampling.BILINEAR).tobytes())
    return dict(Counter(f"{w}x{h}" for w, h in sizes))
