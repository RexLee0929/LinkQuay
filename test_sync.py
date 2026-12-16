from app import server as s
from registrar import bounded_status, Desktop, LOG_LIMIT
from pathlib import Path
import base64,http.client,json,tempfile,threading
from email.message import Message

root=Path(__file__).parent
prefix=s.PREFIX

def gateway_role(*fields):
 handler=object.__new__(s.API)
 handler.headers=Message()
 for name,value in fields:handler.headers[name]=value
 return handler.logged_in(),handler.admin()

uid='X-Trim-Userid';admin='X-Trim-Isadmin'
assert gateway_role((admin,'true'))==(False,False)
assert gateway_role((uid,'invalid'),(admin,'true'))==(False,False)
assert gateway_role((uid,'1000'),(uid,'1001'),(admin,'true'))==(False,False)
assert gateway_role((uid,'1001'),(admin,'true'),(admin,'false'))==(True,False)
assert gateway_role((uid,'1001'),(admin,'false'))==(True,False)
assert gateway_role((uid,'1000'),(admin,'true'))==(True,True)

with tempfile.TemporaryDirectory(dir=root/'artifacts') as d:
 s.db=Path(d)/'links.json'
 s.DESKTOP_STATUS=Path(d)/'status.json'
 srv=s.ThreadingHTTPServer(('127.0.0.1',0),s.API);threading.Thread(target=srv.serve_forever,daemon=True).start()
 try:
  def req(path=prefix,data=None,role='admin',expected=200):
   headers={'Host':'nas.example.org:5666','X-Trim-Isadmin':str(role!='ordinary').lower(),'Content-Type':'application/json'}
   if role!='guest':headers['X-Trim-Userid']='1001' if role=='ordinary' else '1000'
   c=http.client.HTTPConnection(*srv.server_address,timeout=3)
   try:
    c.request('GET' if data is None else 'POST',path,None if data is None else json.dumps(data),headers)
    r=c.getresponse();body=r.read();assert r.status==expected,(r.status,body);return body,r.getheader('Location')
   finally:c.close()
  def listing(role='admin'):return json.loads(req(prefix+'/items',role=role)[0])
  def save(state,rows,expected=200):return req(data=dict(rev=state['rev'],rows=rows),expected=expected)
  def link(row):return prefix+'/link/'+row['id']
  fresh=listing();assert fresh['rows']==[] and not s.db.exists()
  for role in ('guest','ordinary'):
   req(data=fresh,role=role,expected=403)
  req(role='guest',expected=403);assert b'<title>LinkQuay</title>' in req(role='ordinary')[0]
  logo=prefix+'/brand-icon.png'
  req(logo,role='guest',expected=403)
  for role in ('admin','ordinary'):
   assert req(logo,role=role)[0]==(root/'app/ui/images/main_64.png').read_bytes()
  req('/app/shortcuts',expected=403)
  req('/app/linkquay',expected=403)
  req('/app/com.rexleepro.linkquay',expected=403)
  req(prefix+'/desktop',role='ordinary',expected=403)
  req(prefix+'/desktop/retry',data={'id':'a'*32},role='ordinary',expected=403)
  for route in ('/desktop/status','/desktop/export'):
   req(prefix+route,role='ordinary',expected=403)
   req(prefix+route,role='guest',expected=403)
  req(prefix+'/desktop/export',expected=404)
  assert 'available' in json.loads(req(prefix+'/desktop')[0])
  events=[dict(id='service', message='汉字'*200, index=i) for i in range(2000)]
  snapshot,keep=bounded_status({},events)
  assert len(snapshot)<=LOG_LIMIT and 0<len(keep)<len(events) and keep[-1]==events[-1]
  assert json.loads(snapshot)['events']==keep
  s.DESKTOP_STATUS.write_bytes(snapshot)
  assert 'events' not in json.loads(req(prefix+'/desktop/status')[0])
  assert json.loads(req(prefix+'/desktop')[0])['events']==keep
  assert req(prefix+'/desktop/export')[0]==snapshot
  s.DESKTOP_STATUS.unlink()
  worker=object.__new__(Desktop);worker.states={'a':{},'b':{}};worker.seen=dict(worker.states)
  worker.events=[dict(id=x) for x in ('a','b','a','service')];worker.publish=lambda:None
  worker.prune({'a'});assert set(worker.states)==set(worker.seen)=={'b'} and [e['id'] for e in worker.events]==['b','service']
  for route in (prefix,prefix+'/'):
   page,_=req(route,role='ordinary')
   assert (prefix+'/brand-icon.png').encode() in page
  a=dict(id='a'*32,title='Shared',address='8096',mode='iframe',public=True,icon='')
  b=dict(a,id='b'*32,title='Private',address='https://example.org/private',mode='url',public=False,icon=base64.b64encode((root/'app/ui/images/main_192.png').read_bytes()).decode())
  retained=json.dumps([a,b],indent=2).encode();s.db.write_bytes(retained)
  assert listing()['rows']==[a,b] and s.db.read_bytes()==retained
  assert listing('ordinary')==dict(admin=False,rows=[{k:a[k] for k in ('id','title','icon','mode')}])
  req(link(b),role='ordinary',expected=403);req(link(a),role='guest',expected=403)
  assert req(link(b),expected=302)[1]==b['address']
  assert b'<iframe title=' in req(link(a),role='ordinary')[0] and b'//nas.example.org:8096/' in req(link(a),role='ordinary')[0]
  current=listing();save(current,[a,a],400);save(current,[dict(a,address='javascript:alert(1)')],400);assert s.db.read_bytes()==retained
  save(current,[dict(a,public=False),dict(b,public=True)]);save(current,[],409)
  req(link(a),role='ordinary',expected=403);assert req(link(b),role='ordinary',expected=302)[1]==b['address']
  save(listing(),[a]);req(link(b),expected=403);save(listing(),[]);assert listing()['rows']==[]
  assert {p.name for p in Path(d).iterdir()}=={'links.json'}
 finally:srv.shutdown();srv.server_close()
print('panel: empty start, retained data, admin writes, shared-only listing/open, revoke, import payload, conflict and delete passed')
print('gateway identity: absent, malformed or conflicting headers do not grant access')
