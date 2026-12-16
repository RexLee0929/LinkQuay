import base64, hashlib, html, json, os, re, stat, tempfile, threading, time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlsplit

ROOT=Path(__file__).resolve().parent
PREFIX='/app/LinkQuay'
DESKTOP_STATUS=Path('/run/linkquay-desktop/status.json')
lock=threading.Lock()

def read_data():
 try:return db.read_bytes()
 except FileNotFoundError:return b'[]'

def save_data(data):
 fd,tmp=tempfile.mkstemp(prefix='.links-',dir=db.parent)
 try:
  with os.fdopen(fd,'wb') as f:
   f.write(data);f.flush();os.fsync(f.fileno())
  os.replace(tmp,db)
 finally:
  if os.path.exists(tmp):os.unlink(tmp)

LOG_LIMIT=2_000_000

def read_status():
 with DESKTOP_STATUS.open('rb') as f:
  payload=f.read(LOG_LIMIT+1)
 if len(payload)>LOG_LIMIT:raise ValueError('desktop snapshot exceeds limit')
 return payload

def desktop_status(include_logs=True):
 try:
  status=json.loads(read_status())
  if not include_logs:status.pop('events',None)
  revisions={r['id']:hashlib.sha256(json.dumps({k:r[k] for k in ('id','title','icon','public','mode')},sort_keys=True).encode()).hexdigest() for r in json.loads(read_data()) if r.get('desktop')}
  return dict(status,revisions=revisions,available=(time.time()-DESKTOP_STATUS.stat().st_mtime<65))
 except (OSError,ValueError,TypeError):return dict(available=False,states={},events=[])

def validate(rows):
 if type(rows)!=list or len(rows)>100:raise ValueError
 result=[];keys=set()
 for r in rows:
  k,a,title,mode,public,icon=(r[f] for f in ('id','address','title','mode','public','icon'))
  if not re.fullmatch('[a-f0-9]{32}',k) or k in keys or mode not in ('url','iframe') or type(public)!=bool or not 1<=len(title.strip())<=48 or re.search(r'[<>\x00-\x1f]',title):raise ValueError
  keys.add(k)
  if not (re.fullmatch('[0-9]{1,5}',a) and 0<int(a)<65536):
   u=urlsplit(a)
   if len(a)>2048 or not a.startswith(('http://','https://')) or not u.hostname or u.username is not None or u.port==0 or re.search(r'[\s<>\\\x00-\x1f]',a):raise ValueError
  if type(icon)!=str or len(icon)>400000:raise ValueError
  if icon:
   b=base64.b64decode(icon,validate=True)
   if not b.startswith(b'\x89PNG\r\n\x1a\n') or b[12:24]!=b'IHDR'+(192).to_bytes(4,'big')*2:raise ValueError
  desktop=r.get('desktop',False)
  if type(desktop)!=bool:raise ValueError
  item=dict(id=k,address=a,title=title,mode=mode,public=public,icon=icon)
  if desktop:item['desktop']=True
  result.append(item)
 return result

class API(BaseHTTPRequestHandler):
 def send(self,b,m='application/json',attachment=None):
  self.send_response(200);self.send_header('Content-Type',m);self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(b)))
  if attachment:self.send_header('Content-Disposition','attachment; filename="'+attachment+'"')
  self.end_headers();self.wfile.write(b)
 def log_message(self,*args):pass
 def logged_in(self):
  ids=self.headers.get_all('X-Trim-Userid',[])
  return len(ids)==1 and re.fullmatch(r'[0-9]{1,20}',ids[0]) is not None
 def admin(self):return self.logged_in() and self.headers.get_all('X-Trim-Isadmin',[])==['true']
 def open_link(self,item):
  target=item['address']
  if re.fullmatch('[0-9]{1,5}',target) and 0<int(target)<65536:
   try:host=urlsplit('//'+self.headers.get('Host','')).hostname
   except ValueError:return self.send_error(400)
   if not host or not re.fullmatch(r'[A-Za-z0-9.:-]+',host):return self.send_error(400)
   target='//'+('['+host+']' if ':' in host else host)+':'+str(int(target))+'/'
  elif not target.startswith(('http://','https://')):return self.send_error(400)
  if item['mode']=='url':
   self.send_response(302);self.send_header('Cache-Control','no-store');self.send_header('Referrer-Policy','no-referrer');self.send_header('Location',quote(target,safe=':/?&=%#@!$()*+,;[]'));self.end_headers();return
  link=html.escape(target,quote=True)
  body=('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>LinkQuay</title>'
        '<style>body{margin:0;font:14px system-ui}header{padding:12px}iframe{display:block;border:0;width:100%;height:calc(100vh - 46px)}</style>'
        f'<header><a href="{PREFIX}">返回快捷方式</a> · 网站不允许内嵌？ <a href="{link}" target="_blank" rel="noopener noreferrer">在新标签页打开</a></header>'
        f'<iframe title="快捷方式目标" src="{link}" sandbox="allow-scripts allow-forms allow-popups" referrerpolicy="no-referrer"></iframe>').encode()
  self.send_response(200);self.send_header('Cache-Control','no-store');self.send_header('Referrer-Policy','no-referrer')
  self.send_header('Content-Security-Policy',"default-src 'none'; frame-src http: https:; style-src 'unsafe-inline'; base-uri 'none'")
  self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
 def do_GET(self):
  if not self.logged_in():return self.send_error(403)
  path=urlsplit(self.path).path.rstrip('/')
  try:
   if path==PREFIX:return self.send((ROOT/'index.html').read_bytes(),'text/html; charset=utf-8')
   if path==PREFIX+'/brand-icon.png':return self.send((ROOT/'ui/images/main_64.png').read_bytes(),'image/png')
   if path in (PREFIX+'/desktop',PREFIX+'/desktop/status',PREFIX+'/desktop/export'):
    if not self.admin():return self.send_error(403)
    if path.endswith('/export'):
     try:payload=read_status()
     except FileNotFoundError:return self.send_error(404)
     return self.send(payload,'application/json; charset=utf-8','LinkQuay-logs.json')
    return self.send(json.dumps(desktop_status(not path.endswith('/status')),ensure_ascii=False).encode())
   if path==PREFIX+'/items':
    old=read_data();rows=json.loads(old);admin=self.admin()
    if admin:result=dict(admin=True,rows=rows,rev=hashlib.sha256(old).hexdigest())
    else:result=dict(admin=False,rows=[{k:r[k] for k in ('id','title','icon','mode')} for r in rows if r['public'] is True])
    return self.send(json.dumps(result).encode())
   if re.fullmatch(re.escape(PREFIX)+'/link/[a-f0-9]{32}',path):
    for item in json.loads(read_data()):
     if item['id']==path[-32:] and (item['public'] is True or self.admin()):return self.open_link(item)
  except (OSError,TypeError,ValueError,KeyError):return self.send_error(500)
  self.send_error(403)
 def do_POST(self):
  if not self.admin():return self.send_error(403)
  path=self.path.rstrip('/')
  if path not in (PREFIX,PREFIX+'/desktop/retry'):return self.send_error(403)
  try:
   if path.endswith('/desktop/retry'):
    if self.headers.get('Content-Type')!='application/json' or not 1<=int(self.headers.get('Content-Length',0))<=100:return self.send_error(400)
    key=json.loads(self.rfile.read(int(self.headers['Content-Length'])))['id']
    if not re.fullmatch('[a-f0-9]{32}',key):return self.send_error(400)
    with lock:
     fd,tmp=tempfile.mkstemp(prefix='.retry-',dir=db.parent)
     try:
      with os.fdopen(fd,'w',encoding='ascii') as f:f.write(key)
      os.replace(tmp,db.parent/'desktop-retry')
     finally:
      Path(tmp).unlink(missing_ok=True)
    return self.send(b'{}')
   n=int(self.headers.get('Content-Length',0))
   if not 0<n<=16000000 or self.headers.get('Content-Type')!='application/json':raise ValueError
   body=json.loads(self.rfile.read(n))
   with lock:
    old=read_data()
    if body['rev']!=hashlib.sha256(old).hexdigest():return self.send_error(409)
    rows=validate(body['rows']);new=json.dumps(rows,ensure_ascii=False).encode()
    if len(new)>15999000:raise ValueError
    if old!=new:save_data(new)
   self.send(json.dumps(dict(admin=True,rows=rows,rev=hashlib.sha256(new).hexdigest())).encode())
  except OSError:self.send_error(500)
  except (KeyError,TypeError,ValueError):self.send_error(400)

if __name__=='__main__':
 import socketserver
 db=Path(os.environ['TRIM_PKGVAR'])/'links.json'
 class Gateway(socketserver.ThreadingMixIn,socketserver.UnixStreamServer):daemon_threads=True
 sock=Path(os.environ['TRIM_APPDEST'])/'app.sock'
 if sock.parent.resolve(strict=True)!=ROOT:
  raise RuntimeError('TRIM_APPDEST does not match the installed application directory')
 try:info=sock.lstat()
 except FileNotFoundError:pass
 else:
  if not stat.S_ISSOCK(info.st_mode) or info.st_uid!=os.geteuid():
   raise RuntimeError('Existing gateway path is not an application-owned socket')
  sock.unlink()
 with Gateway(str(sock),API) as server:
  sock.chmod(0o660);server.serve_forever()
