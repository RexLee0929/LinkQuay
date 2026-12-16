"""Install the approved LinkQuay PNG assets into the fnOS source tree."""
import struct
import subprocess
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 72, 96, 128, 192, 256)


def png_size(data):
    if data[:16] != bytes.fromhex('89504e470d0a1a0a0000000d49484452'):
        raise ValueError('Invalid PNG header')
    return struct.unpack('>II', data[16:24])


def write_all(root):
    root = Path(root)
    brand = root / 'artifacts' / 'LinkQuay-Brand'
    images = root / 'app' / 'ui' / 'images'
    supplied = {32: brand / 'linkquay-favicon.png',
                64: brand / 'fnos/ICON.PNG', 256: brand / 'fnos/ICON_256.PNG'}
    icons = {size: path.read_bytes() for size, path in supplied.items()}
    for size in SIZES:
        if size not in icons:
            icons[size] = subprocess.check_output([
                'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                '-i', str(supplied[256]), '-vf', f'scale={size}:{size}:flags=lanczos',
                '-frames:v', '1', '-pix_fmt', 'rgba', '-c:v', 'png',
                '-f', 'image2pipe', 'pipe:1',
            ])
        if png_size(icons[size]) != (size, size):
            raise ValueError(f'Unexpected PNG dimensions for {size}px')
    for size, data in icons.items():
        (images / f'main_{size}.png').write_bytes(data)
    (root / 'ICON.PNG').write_bytes(icons[64])
    (root / 'ICON_256.PNG').write_bytes(icons[256])


if __name__ == '__main__':
    write_all(Path(__file__).resolve().parent)
