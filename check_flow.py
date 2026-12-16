"""Check an already-built LinkQuay FPK without deploying it."""
import argparse
import io
import json
import tarfile
from pathlib import Path

from registrar import APP_NAME

parser = argparse.ArgumentParser()
parser.add_argument('package', type=Path)
args = parser.parse_args()
root = Path(__file__).resolve().parent
with tarfile.open(args.package) as package:
    field = dict(tuple(x.strip() for x in line.split('=', 1))
                 for line in package.extractfile('manifest').read().decode().splitlines() if '=' in line)
    signed = 'META-INF/signature.json' in package.getnames()
    expected_title = APP_NAME if signed else f"{APP_NAME} {field['version']} Dev"
    assert (field['appname'], field['display_name']) == (APP_NAME, expected_title)
    assert package.extractfile('cmd/main').read() == (root / 'cmd/main').read_bytes()
    assert field['disable_authorization_path'] == 'true' and 'service_port' not in field
    source_fields = dict(line.split('=', 1) for line in (root / 'manifest').read_text(encoding='utf-8').splitlines() if '=' in line)
    assert all(field.get(key) == value for key, value in source_fields.items())
    # Windows fnpack does not store execute bits; verify them after fnOS installation.
    for name in ('ICON.PNG', 'ICON_256.PNG', 'config/privilege', 'config/resource'):
        assert package.extractfile(name).read() == (root / name).read_bytes(), name
    with tarfile.open(fileobj=io.BytesIO(package.extractfile('app.tgz').read())) as payload:
        entries = json.load(payload.extractfile('ui/config'))['.url']
        assert list(entries) == [field['desktop_applaunchname']] == [APP_NAME + '.Panel']
        entry = entries[field['desktop_applaunchname']]
        assert entry['gatewayPrefix'] == entry['url'] == '/app/' + APP_NAME
        assert entry['gatewaySocket'] == 'app.sock' and entry['allUsers'] is True
        for name in ('server.py', 'index.html', 'ui/config', 'ui/images/main_64.png', 'ui/images/main_256.png'):
            assert payload.extractfile(name).read() == (root / 'app' / name).read_bytes(), name
print('LinkQuay FPK identity, entry and brand assets match the source')
