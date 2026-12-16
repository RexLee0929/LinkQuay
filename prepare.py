import json
import re
import subprocess
from pathlib import Path

from icon import SIZES, png_size
from app.server import PREFIX
from registrar import APP_NAME, SOCKET_NAME

root = Path(__file__).resolve().parent
ui = root / 'app/ui'

for size in SIZES:
    png = (ui / 'images' / f'main_{size}.png').read_bytes()
    assert png_size(png) == (size, size)
    if size in (64, 256):
        assert (root / ('ICON.PNG' if size == 64 else 'ICON_256.PNG')).read_bytes() == png

entries = json.loads((ui / 'config').read_bytes())['.url']
manifest = dict(line.split('=', 1) for line in (root / 'manifest').read_text(encoding='utf-8').splitlines() if '=' in line)
app_name = manifest['appname']
assert manifest['display_name'] in ('LinkQuay', f"LinkQuay {manifest['version']} Dev")
assert manifest['desktop_applaunchname'] == f'{app_name}.Panel'
assert len(manifest['desktop_applaunchname']) <= 32
assert list(entries) == [manifest['desktop_applaunchname']]
entry = entries[manifest['desktop_applaunchname']]
if not re.fullmatch(r'[A-Za-z0-9_-]+', app_name):
    raise SystemExit('Use a URL-safe package identifier without dots for the supported fnOS gateway')
if app_name != APP_NAME or not entry['url'] == entry['gatewayPrefix'] == PREFIX == f'/app/{app_name}':
    raise SystemExit('fnOS package name, launcher URL, gateway prefix and backend route must agree')
privilege = json.loads((root / 'config/privilege').read_bytes())
if privilege != {'defaults': {'run-as': 'root'}, 'username': 'linkquay', 'groupname': 'linkquay'}:
    raise SystemExit('LinkQuay requires a root registration worker and a separate linkquay panel account')
if json.loads((root / 'config/resource').read_bytes()) != {}:
    raise SystemExit('LinkQuay does not require fnOS shared resources')
if manifest.get('disable_authorization_path') != 'true' or 'service_port' in manifest:
    raise SystemExit('LinkQuay uses the gateway only and does not request NAS directory access')
assert manifest['os_min_version'] == '1.2.1102' and manifest['ctl_stop'] == 'true'
assert entry['gatewaySocket'] == SOCKET_NAME and entry['type'] == 'iframe'
assert 'port' not in entry and entry.get('protocol', '') == ''
assert entry['control']['accessPerm'] == 'readonly'
page = (ui.parent / 'index.html').read_bytes()
assert f"const base='{PREFIX}'".encode() in page
assert f'{PREFIX}/brand-icon.png'.encode() in page
assert entry['allUsers'] is True and entry['title'] == manifest['display_name']
assert entry['icon'] == 'images/main_{0}.png'
for p in (root / 'cmd').iterdir():
    p.chmod(0o755)
subprocess.run(['node', '--check'], input=(ui.parent / 'index.html').read_bytes().split(b'<script>')[1].split(b'</script>')[0], check=True)
print('LinkQuay icons, desktop entry and JS checks passed')
