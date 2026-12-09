"""Upload validation: trust the file's bytes, never its name."""
import struct
from pathlib import Path

ALLOWED_IMAGE_SUFFIXES = ('.jpg', '.jpeg', '.png')
MAX_IMAGE_PIXELS = 25_000_000
JPEG_SIGNATURE = b'\xff\xd8\xff'
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
# JPEG "start of frame" markers carry the image size (C4, C8 and CC are not frames).
_JPEG_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
READABLE_ERROR = 'The uploaded file is not a readable JPG or PNG image.'
TOO_LARGE_ERROR = 'Image dimensions exceed the 25-megapixel limit.'


def _png_size(handle):
    handle.seek(16)
    data = handle.read(8)
    return struct.unpack('>II', data) if len(data) == 8 else None


def _jpeg_size(handle):
    handle.seek(2)
    while True:
        byte = handle.read(1)
        if not byte:
            return None
        if byte != b'\xff':
            continue
        marker = handle.read(1)
        while marker == b'\xff':  # fill bytes
            marker = handle.read(1)
        if not marker:
            return None
        code = marker[0]
        if code in (0x00, 0x01) or 0xD0 <= code <= 0xD9:
            continue  # markers without a length field
        length = handle.read(2)
        if len(length) < 2:
            return None
        size = struct.unpack('>H', length)[0]
        if code in _JPEG_SOF:
            data = handle.read(5)
            if len(data) < 5:
                return None
            _precision, height, width = struct.unpack('>BHH', data)
            return width, height
        handle.seek(size - 2, 1)


def image_dimensions(path, suffix):
    """``(width, height)`` read from the file header, or ``None`` when the bytes do not match ``suffix``.

    Reading only the header means a tiny file that *claims* to be enormous is
    rejected before any decoder allocates memory for it.
    """
    with Path(path).open('rb') as handle:
        head = handle.read(len(PNG_SIGNATURE))
        if suffix == '.png':
            return _png_size(handle) if head == PNG_SIGNATURE else None
        return _jpeg_size(handle) if head.startswith(JPEG_SIGNATURE) else None


def check_image_file(path, suffix):
    """Raise ``ValueError`` unless ``path`` is a genuine, reasonably sized JPG/PNG.

    Order matters: magic bytes + header size first (cheap, no decoding), then a
    full decode to make sure the pixel data itself is valid.
    """
    size = image_dimensions(path, suffix)
    if size is None or size[0] <= 0 or size[1] <= 0:
        raise ValueError(READABLE_ERROR)
    if size[0] * size[1] > MAX_IMAGE_PIXELS:
        raise ValueError(TOO_LARGE_ERROR)
    import cv2
    if cv2.imread(str(path)) is None:
        raise ValueError(READABLE_ERROR)
