"""Index planar YUV420 video and stamp redundant frame IDs into luma."""

from binascii import crc_hqx
from pathlib import Path

import numpy as np

FPS = 30
FRAME_MS = 1000 / FPS
# Exclude an extra 12 lines from VMAF for ringing around the strip.
STRIP = 36
CROP = 48
# At 180p each band starts on a 4x4 transform boundary, with 4 pixels per bit.
COPIES = 5
COLUMNS = 16 * COPIES
ID_ROWS = 16


def header(stream) -> tuple[int, int, str]:
    """Read a Y4M header and return its width, height and frame rate."""
    magic, *tags = stream.readline().decode("ascii").split()
    fields = {tag[0]: tag[1:] for tag in tags}
    w, h = int(fields["W"]), int(fields["H"])
    if (
        magic != "YUV4MPEG2"
        or w % 2
        or h % 2
        or w < 192
        or h < 120
        or fields.get("C", "420") not in {"420", "420jpeg", "420mpeg2", "420paldv"}
    ):
        raise ValueError("expected even-sized 8-bit Y4M 4:2:0")
    return w, h, fields["F"]


def markers(stream):
    """Yield after each frame's header, for the caller to read or skip the frame."""
    while marker := stream.readline():
        if not marker.endswith(b"\n") or marker.split()[0] != b"FRAME":
            raise ValueError("invalid Y4M frame header")
        yield


class Stream:
    """Y4M frames from a pipe, each read once and in order."""

    def __init__(self, stream):
        self.stream = stream
        self.width, self.height, self.rate = header(stream)

    def __iter__(self):
        size = self.width * self.height * 3 // 2
        for _ in markers(self.stream):
            frame = self.stream.read(size)
            if len(frame) != size:
                raise ValueError("truncated Y4M frame")
            yield frame


class Video:
    """Random access to Y4M frames without loading the full recording into RAM."""

    def __init__(self, path: Path):
        with path.open("rb") as stream:
            self.width, self.height, self.rate = header(stream)
            self.size = self.width * self.height * 3 // 2
            self.offsets = []
            for _ in markers(stream):
                self.offsets.append(stream.tell())
                stream.seek(self.size, 1)
            if stream.tell() != path.stat().st_size:
                raise ValueError("truncated Y4M frame")
        self.data = np.memmap(path, dtype=np.uint8, mode="r")

    def __len__(self):
        return len(self.offsets)

    def __getitem__(self, index):
        pos = self.offsets[index]
        return self.data[pos : pos + self.size]


def barcode(index: int, width: int) -> bytes:
    """Put the ID above its CRC, repeating both across the width."""
    payload = index.to_bytes(2)
    word = payload + crc_hqx(payload, 0xFFFF).to_bytes(2)
    bits = np.unpackbits(np.frombuffer(word, dtype=np.uint8)).reshape(2, 16)
    columns = np.arange(width) * COLUMNS // width % 16
    top, bottom = np.where(bits[:, columns], 235, 16).astype(np.uint8)
    return top.tobytes() * ID_ROWS + bottom.tobytes() * (STRIP - ID_ROWS)


def decode(video: Video, index: int) -> int | None:
    """Vote on cell interiors away from scaling bleed, then require a valid CRC."""
    w = video.width
    split = round(video.height * ID_ROWS / 720)
    rows = round(video.height * STRIP / 720)
    strip = video[index][: rows * w].reshape(rows, w)
    # Sample the middle half of each cell in both axes.
    x = np.arange(w)
    interior = np.abs((x + 0.5) * COLUMNS / w % 1 - 0.5) < 0.25
    columns = x[interior] * COLUMNS // w
    bands = []
    for band in (strip[:split], strip[split:]):
        margin = len(band) // 4
        luma = band[margin : len(band) - margin, interior].mean(axis=0)
        bits = np.bincount(columns, luma - 125) > 0
        bands.append(bits.reshape(COPIES, 16).sum(axis=0) > COPIES // 2)
    word = np.packbits(bands).tobytes()
    if crc_hqx(word[:2], 0xFFFF) != int.from_bytes(word[2:]):
        return None
    return int.from_bytes(word[:2])
