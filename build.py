import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

parser=argparse.ArgumentParser()
parser.add_argument('--release',action='store_true',help='Require a signed release FPK')
parser.add_argument('--local-only',action='store_true')
parser.add_argument('--candidate', action='store_true', help='Keep a signed VM candidate in artifacts without publishing or overwriting it')
parser.add_argument('--key',type=Path,help='Developer private key file for release signing')
parser.add_argument('--cert',type=Path,help='Developer certificate file for release signing')
args=parser.parse_args()
if bool(args.key)!=bool(args.cert) or (args.key and not args.release):
 parser.error('--key and --cert must be provided together with --release')
if args.candidate and not (args.release and args.local_only):
 parser.error('--candidate requires --release --local-only')

import assemble
from prepare import root, app_name, manifest
subprocess.run([sys.executable,'-B',root/'test_sync.py'],check=True)
root=root.resolve()
out=root/'artifacts'
flags=[] if args.release else ['--nosign']
if args.key:
 flags.extend(['--key',str(args.key.resolve(strict=True)),'--cert',str(args.cert.resolve(strict=True))])
expected_title = app_name if args.release else f"{app_name} {manifest['version']} Dev"
if manifest['display_name'] != expected_title:
 raise SystemExit(f"Build mode requires display_name={expected_title} in the manifest and launcher.")
suffix=f'-{app_name}-vm-candidate' if args.candidate else ('-Release' if args.release else '-Dev')
p=out/f"LinkQuay-{manifest['version']}-x86_64{suffix}.fpk"
if args.candidate and p.exists():
 raise SystemExit(f'Candidate already exists: {p}. Preserve it before rebuilding.')
with tempfile.TemporaryDirectory(prefix='fpk-build-',dir=out) as work:
 staging=Path(work)
 source=staging/'source'
 scratch=staging/'scratch'
 source.mkdir()
 scratch.mkdir()
 for name in ('app','cmd','config','wizard'):
  if (root/name).is_dir():
   shutil.copytree(root/name,source/name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
 for name in ('manifest','ICON.PNG','ICON_256.PNG'):
  shutil.copy2(root/name,source/name)
 env=dict(os.environ,TEMP=str(scratch),TMP=str(scratch),TMPDIR=str(scratch))
 result=subprocess.run([out/'tools/fnpack.exe','build',*flags,'-d',source],cwd=staging,env=env,check=False)
 f=staging/f'{app_name}.fpk'
 if result.returncode or not f.is_file():
  raise SystemExit('No new FPK generated. For release builds, check the developer certificate and key; unsigned fallback is disabled.')
 with tarfile.open(f) as package:
  for name in ('manifest','app.tgz'):
   if not package.getmember(name).isfile():raise SystemExit(f'Invalid package member: {name}')
  if args.release:
   signatures={'META-INF/signature.json','META-INF/checksums.json','META-INF/developer.crt'}
   if not signatures<={m.name for m in package if m.isfile() and m.size>0}:
    raise SystemExit('Release signature files are missing or empty. No release FPK was written.')
 f.replace(p)
q=root.parents[1]/'安装包'/p.name
if not args.local_only:
 shutil.copy2(p,q)
 if p.read_bytes()!=q.read_bytes():raise SystemExit('FPK copy verification failed')
print(p.stat().st_size,hashlib.sha256(p.read_bytes()).hexdigest())
