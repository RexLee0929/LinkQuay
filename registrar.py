import base64
import hashlib
import json
import os
from datetime import datetime, timezone
import re
import tempfile
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

APP_NAME = 'LinkQuay'
PACKAGE_USER = 'linkquay'
STATE = Path('/run/linkquay-desktop')
CLI = '/usr/local/bin/appcenter-cli'
ID = re.compile(r'[a-f0-9]{32}')
SOCKET_NAME = 'app.sock'
PYTHON = '/usr/bin/python3'
LOG_LIMIT = 2_000_000


def log_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def bounded_status(states, events, limit=LOG_LIMIT):
    head = b'{"states":' + log_bytes(states) + b',"events":['
    tail = b']}'
    size = len(head) + len(tail)
    retained = []
    for event in reversed(events):
        record = log_bytes(event)
        size += len(record) + bool(retained)
        if size > limit:
            break
        retained.append(record)
    count = len(retained)
    return head + b','.join(reversed(retained)) + tail, (events[-count:] if count else [])


class LifecycleError(RuntimeError):
    pass


def report(message):
    text = 'LinkQuay: ' + message
    print(text, file=sys.stderr)
    logfile = os.environ.get('TRIM_TEMP_LOGFILE')
    if logfile:
        try:
            with open(logfile, 'a', encoding='utf-8') as stream:
                stream.write(text + '\n')
        except OSError:
            pass


def installed_directory(name):
    value = os.environ.get(name)
    if not value or not Path(value).is_absolute() or not Path(value).is_dir():
        raise LifecycleError(f'{name} 未就绪，请检查应用安装卷是否可用。')
    return Path(value).resolve(strict=True)


class Runtime:
    def __init__(self):
        if os.geteuid() == 0 or os.environ.get('TRIM_APPNAME') != APP_NAME:
            raise LifecycleError('运行身份或包标识不正确，请检查应用安装及权限配置。')
        self.target = installed_directory('TRIM_APPDEST')
        self.data = installed_directory('TRIM_PKGVAR')
        if self.data.stat().st_uid != os.geteuid():
            raise LifecycleError('应用数据目录不属于专用应用账号，请先备份配置并检查目录权限。')
        self.sock = self.target / SOCKET_NAME
        self.pidfile = self.data / '.panel.pid'
        self.command = [PYTHON, '-I', '-B', str(self.target / 'server.py')]

    def process(self):
        try:
            pid = int(self.pidfile.read_text(encoding='ascii').strip())
            if pid <= 1:
                return None
            proc = Path('/proc') / str(pid)
            if proc.stat().st_uid != os.geteuid():
                return None
            args = (proc / 'cmdline').read_bytes().rstrip(b'\0').split(b'\0')
            return pid if args == [os.fsencode(part) for part in self.command] else None
        except (OSError, ValueError):
            return None

    def ready(self):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(0.2)
                client.connect(str(self.sock))
            return True
        except OSError:
            return False

    def check_data(self):
        try:
            info = (self.data / 'links.json').lstat()
        except FileNotFoundError:
            return
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or info.st_mode & 0o077
                or not info.st_mode & stat.S_IRUSR):
            raise LifecycleError('现有快捷方式配置权限不正确。请先备份，再检查 links.json 的属主和读写权限；原文件未修改。')

    def start(self):
        if self.process():
            if self.ready():
                return
            raise LifecycleError('服务进程存在但网关套接字不可用，请先停止应用再启动。')
        if self.ready():
            raise LifecycleError('网关套接字已被其他进程使用，请先检查现有应用进程。')
        self.check_data()
        env = dict(os.environ, TRIM_APPDEST=str(self.target), TRIM_PKGVAR=str(self.data))
        with (self.data / '.panel.log').open('wb') as log:
            child = subprocess.Popen(self.command, env=env, stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=log, start_new_session=True)
        try:
            self.pidfile.write_text(str(child.pid), encoding='ascii')
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and child.poll() is None:
                if self.ready():
                    return
                time.sleep(0.1)
            raise LifecycleError('服务未能启动并监听网关套接字。请检查应用目录权限和应用运行日志。')
        except BaseException:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            self.pidfile.unlink(missing_ok=True)
            raise

    def stop(self):
        pid = self.process()
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            deadline = time.monotonic() + 8
            while self.process() == pid:
                if time.monotonic() >= deadline:
                    raise LifecycleError('服务未在预期时间内停止，请查看应用运行日志。')
                time.sleep(0.1)
        if self.ready():
            raise LifecycleError('网关套接字仍被占用，未清理运行文件。')
        self.pidfile.unlink(missing_ok=True)
        try:
            info = self.sock.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid():
            self.sock.unlink()


def identity():
    import pwd
    user = pwd.getpwnam(PACKAGE_USER)
    if user.pw_uid == 0 or user.pw_gid == 0:
        raise LifecycleError('专用账号不能是 root。')
    return dict(user=user.pw_uid, group=user.pw_gid, extra_groups=[])


def secure_state():
    STATE.mkdir(mode=0o755, exist_ok=True)
    info = STATE.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise LifecycleError('桌面注册运行目录权限不正确。')
    STATE.chmod(0o755)


def cli(*args, timeout=40):
    try:
        p = subprocess.run([CLI, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           stdin=subprocess.DEVNULL, timeout=timeout, cwd=STATE,
                           env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin','LANG':'C.UTF-8'})
    except (OSError, subprocess.TimeoutExpired) as e:
        raise LifecycleError(f'应用中心 {args[0]} 不可用或超时') from e
    out = ' '.join(p.stdout.decode('utf-8','replace').split())[-420:]
    return p.returncode, out


def installed(name):
    code, output = cli('check', name)
    if output == 'Not Installed': return False
    if code == 0 and output == 'Installed': return True
    raise LifecycleError('无法确认应用是否存在：' + output)


def require_cli(*args):
    code, output = cli(*args)
    if code:
        raise LifecycleError(f'应用中心 {args[0]} 失败（{code}）：{output}')
    return output


def desired(row):
    key = row['id']; title = row['title']; icon = row['icon']; public = row['public']; mode = row['mode']
    if not ID.fullmatch(key) or not re.fullmatch(r'[^<>\x00-\x1f]{1,48}', title) or type(public) is not bool or mode not in ('url','iframe') or len(icon)>400000:
        raise ValueError('无效桌面配置')
    if icon:
        raw = base64.b64decode(icon, validate=True)
        if raw[:24] != bytes.fromhex('89504e470d0a1a0a0000000d49484452000000c0000000c0'):
            raise ValueError('无效桌面图标')
    return {k:row[k] for k in ('id','title','icon','public','mode')}


def package_name(key):
    return 'lq-' + hashlib.sha256(bytes.fromhex(key)).hexdigest()[:23]


def signature(item):
    return hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()


def write_package(root, item, version, name):
    for directory in ('app/ui/images','cmd','config','wizard'):
        (root/directory).mkdir(parents=True, exist_ok=True)
    entry = name + '.main'
    route = '/app/LinkQuay/link/' + item['id']
    manifest = dict(appname=name, version=version, display_name=item['title'],
                    desc='LinkQuay-desktop-' + item['id'] + '-' + signature(item), platform='all',
                    source='thirdparty', maintainer='LinkQuay', desktop_uidir='ui',
                    desktop_applaunchname=entry, ctl_stop='true', disable_authorization_path='true')
    (root/'manifest').write_text(''.join(f'{k}={v}\n' for k,v in manifest.items()),encoding='utf-8')
    (root/'app/ui/config').write_text(json.dumps({'.url':{entry:{'title':item['title'],
        'icon':'images/icon_{0}.png','type':item['mode'], 'protocol':'','url':route,
        'allUsers':item['public'],'control':{'accessPerm':'readonly'}}}},ensure_ascii=False),encoding='utf-8')
    (root/'config/resource').write_text('{}',encoding='ascii')
    # No child service or CGI runs: root is used only for fixed, no-op lifecycle hooks.
    (root/'config/privilege').write_text('{"defaults":{"run-as":"root"}}',encoding='ascii')
    (root/'wizard/config').write_text('[]',encoding='ascii')
    for script in ('main','install_init','install_callback','upgrade_init','upgrade_callback',
                   'uninstall_init','uninstall_callback','config_init','config_callback'):
        path = root/'cmd'/script
        path.write_text('#!/bin/sh\nexit 0\n',encoding='ascii'); path.chmod(0o755)
    for size in (64,256):
        filename = 'ICON.PNG' if size==64 else 'ICON_256.PNG'
        if item['icon']:
            proc = subprocess.run(['/usr/bin/ffmpeg','-hide_banner','-loglevel','error','-nostdin','-threads','1',
                '-f','png_pipe','-i','pipe:0','-vf',f'scale={size}:{size}','-frames:v','1','-threads','1',
                '-c:v','png','-f','image2pipe','pipe:1'], **identity(), input=base64.b64decode(item['icon']),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, cwd='/',
                env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent'})
            if proc.returncode or not proc.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
                raise LifecycleError('自定义图标转换失败，未变更现有图标')
            icon = proc.stdout
        else:
            icon = (Path('/var/apps/LinkQuay')/filename).read_bytes()
        (root/filename).write_bytes(icon)
        (root/f'app/ui/images/icon_{size}.png').write_bytes(icon)
    # Lifecycle hooks run as the child package user after extraction.
    root.chmod(0o755)
    for path in root.rglob('*'):
        path.chmod(0o755 if path.is_dir() or path.parent.name == 'cmd' else 0o644)


class Desktop:
    def __init__(self, data):
        self.data = data
        self.states = {}; self.events = []; self.seen = {}; self.retry_marker = None
        try:
            with (STATE/'status.json').open('rb') as saved:
                previous = json.loads(saved.read(LOG_LIMIT + 1))
            latest = {e['id']:e for e in previous['events']}
            latest.update(previous.get('states', {}))
            removed = {key for key, entry in latest.items() if entry.get('phase') == 'removed'}
            self.events = [e for e in previous['events'] if e['id'] not in removed]
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass

    def publish(self):
        fd, name = tempfile.mkstemp(dir=STATE)
        try:
            with os.fdopen(fd,'wb') as f:
                payload, self.events = bounded_status(self.states, self.events)
                f.write(payload)
                os.fchmod(f.fileno(),0o644)
            os.replace(name, STATE/'status.json')
        finally:
            Path(name).unlink(missing_ok=True)

    def step(self, key, title, revision, phase, message):
        event = dict(id=key,title=title,revision=revision,phase=phase,message=message,
                     time=datetime.now(timezone.utc).isoformat())
        self.states[key] = event
        self.events.append(event)
        self.publish()

    def program_event(self, message):
        self.events.append(dict(id='service', title='程序运行', revision='', phase='info',
                                message=message, time=datetime.now(timezone.utc).isoformat()))
        self.publish()

    def prune(self, keys):
        if not keys:
            return
        for key in keys:
            self.states.pop(key, None)
            self.seen.pop(key, None)
        self.events = [event for event in self.events if event['id'] not in keys]
        self.publish()

    def read_rows(self):
        try:
            fd = os.open(self.data/'links.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(fd,'rb') as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != identity()['user'] or info.st_nlink!=1 or info.st_mode&0o077 or info.st_size>16000000:
                raise LifecycleError('拒绝读取权限异常的快捷方式配置')
            rows = json.loads(f.read(16000001))
        if not isinstance(rows,list) or len(rows)>100:
            raise ValueError('无效快捷方式配置')
        return {r['id']:desired(r) for r in rows if r.get('desktop') is True}

    def actual(self):
        out = {}
        for folder in Path('/var/apps').glob('lq-*'):
            if not re.fullmatch(r'lq-[a-f0-9]{23}',folder.name): continue
            try:
                manifest = folder/'manifest'
                if manifest.is_symlink() or manifest.stat().st_uid != 0 or manifest.stat().st_mode & 0o022: continue
                fields = dict(tuple(part.strip() for part in x.split('=',1)) for x in manifest.read_text(encoding='utf-8').splitlines() if '=' in x)
                match = re.fullmatch(r'LinkQuay-desktop-([a-f0-9]{32})-([a-f0-9]{64})', fields.get('desc',''))
                if match and folder.name == package_name(match[1]) == fields.get('appname'):
                    out[match[1]] = (match[2],fields.get('version',''),fields.get('display_name',folder.name))
            except (OSError,ValueError):
                continue
        return out

    def reconcile(self):
        rows = self.read_rows()
        if rows is None: return
        old = self.actual()
        try:
            fd = os.open(self.data/'desktop-retry',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,'rb') as retry:
                info = os.fstat(retry.fileno())
                marker = (info.st_ino,info.st_mtime_ns)
                if marker != self.retry_marker and stat.S_ISREG(info.st_mode) and info.st_uid == identity()['user'] and info.st_size == 32:
                    key = retry.read(32).decode('ascii','replace')
                    if ID.fullmatch(key): self.seen.pop(key,None)
                    self.retry_marker = marker
        except FileNotFoundError:
            pass
        jobs = []
        for key in sorted(set(rows)|set(old)):
            item = rows.get(key); current = old.get(key); revision = signature(item) if item else ''
            title = item['title'] if item else current[2]
            if current and current[0] == revision:
                if self.states.get(key,{}).get('revision') != revision or self.states[key]['phase'] != 'ready':
                    self.step(key,title,revision,'ready','应用中心已登记')
                continue
            ticket = (revision,current is not None)
            if self.seen.get(key) == ticket: continue
            self.seen[key] = ticket
            self.step(key,title,revision,'queued','等待桌面注册服务处理')
            jobs.append((key,item,current,title,revision))
        for key,item,current,title,revision in jobs:
            name = package_name(key)
            try:
                if not item:
                    self.step(key,title,revision,'removing','正在移除此条桌面入口')
                    if installed(name): require_cli('uninstall',name)
                    if installed(name): raise LifecycleError('应用中心仍显示已安装')
                    self.prune({key})
                    continue
                if installed(name) and not current:
                    raise LifecycleError('包名已被占用，未改动现有应用')
                self.step(key,title,revision,'building','正在生成此条应用及图标')
                with tempfile.TemporaryDirectory(dir=STATE,prefix='stage-') as folder:
                    stage = Path(folder)
                    ver = current[1] if current else '1.0.0'
                    patch = int(ver.split('.')[2])+1 if re.fullmatch(r'1\.0\.\d{1,8}',ver) else 1
                    write_package(stage,item,f'1.0.{patch}',name)
                    self.step(key,title,revision,'registering','正在向飞牛应用中心登记此条入口')
                    volume = require_cli('default-volume')
                    volume = volume if re.fullmatch(r'[1-9][0-9]*',volume) else '1'
                    if current and installed(name):
                        # appcenter-cli local installs can decline an existing identifier without upgrading it.
                        # Save a restorable copy before replacing only this known LinkQuay child.
                        old_target = Path('/var/apps')/name/'target/ui'
                        old_entry = json.loads((old_target/'config').read_bytes())['.url'][name+'.main']
                        old_item = dict(item,title=current[2],public=old_entry['allUsers'],mode=old_entry['type'],icon='')
                        with tempfile.TemporaryDirectory(dir=STATE,prefix='rollback-') as backup:
                            back=Path(backup)
                            write_package(back,old_item,ver,name)
                            manifest=back/'manifest'
                            manifest.write_text(manifest.read_text(encoding='utf-8').replace(signature(old_item),current[0]),encoding='utf-8')
                            for size,filename in ((64,'ICON.PNG'),(256,'ICON_256.PNG')):
                                icon=(old_target/f'images/icon_{size}.png').read_bytes()
                                (back/filename).write_bytes(icon); (back/f'app/ui/images/icon_{size}.png').write_bytes(icon)
                            require_cli('uninstall',name)
                            if installed(name): raise LifecycleError('旧图标未移除，已停止更新')
                            try:
                                output = require_cli('install-local','--dir',folder,'--volume',volume)
                                if not installed(name) or self.actual().get(key,('',))[0]!=revision:
                                    raise LifecycleError('应用中心未应用最新配置：'+output)
                            except (OSError,LifecycleError) as error:
                                if not installed(name): require_cli('install-local','--dir',backup,'--volume',volume)
                                if self.actual().get(key,('',))[0] == current[0]:
                                    raise LifecycleError('更新失败，已恢复原图标：'+str(error)) from error
                                raise LifecycleError('更新失败，且未能确认恢复原图标：'+str(error)) from error
                    else:
                        output = require_cli('install-local','--dir',folder,'--volume',volume)
                    self.step(key,title,revision,'verifying','正在核对已安装标识及版本')
                    actual = self.actual().get(key)
                    if not installed(name) or not actual or actual[0] != revision:
                        raise LifecycleError('应用中心未应用最新配置：'+output)
                self.step(key,title,revision,'ready','应用中心已登记；桌面若尚未刷新，可刷新飞牛桌面')
            except (OSError,ValueError,LifecycleError,subprocess.TimeoutExpired) as e:
                self.step(key,title,revision,'failed',str(e)[:500])
        stale = (set(self.states) | set(self.seen) | {event['id'] for event in self.events}) - set(rows) - set(old) - {'service'}
        self.prune(stale)


def run_desktop(data):
    worker = Desktop(data)
    worker.program_event('LinkQuay 与桌面注册服务已启动')
    while True:
        os.utime(STATE/'status.json', None)
        try: worker.reconcile()
        except (OSError,ValueError,TypeError,AttributeError,KeyError,LifecycleError) as e:
            message = str(e)[:500]
            if worker.states.get('service',{}).get('message') != message:
                worker.step('service','桌面注册服务','','failed',message)
        else:
            if worker.states.pop('service',None): worker.publish()
        time.sleep(1)


def root_panel(action):
    import fcntl
    secure_state()
    owner = identity()
    target = installed_directory('TRIM_APPDEST'); data = installed_directory('TRIM_PKGVAR')
    if target != Path('/var/apps/LinkQuay/target').resolve(strict=True) or data != Path('/var/apps/LinkQuay/var').resolve(strict=True):
        raise LifecycleError('应用安装目录不匹配。')
    launcher = '/var/apps/LinkQuay/cmd/main'
    env = dict(os.environ, TRIM_APPDEST=str(target), TRIM_PKGVAR=str(data))
    def panel(cmd):
        return subprocess.run([PYTHON,'-I',launcher,cmd],env=env,**owner).returncode
    pidfile = STATE/'worker.pid'
    args = [PYTHON,'-I',launcher,'desktop-worker']
    def worker_pid():
        try:
            pid=int(pidfile.read_text()); proc=Path('/proc')/str(pid)
            if pid>1 and proc.stat().st_uid==0 and (proc/'cmdline').read_bytes().rstrip(b'\0').split(b'\0')==list(map(os.fsencode,args)): return pid
        except (OSError,ValueError): pass
    if action=='desktop-worker':
        with (STATE/'worker.lock').open('a') as guard:
            fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
            run_desktop(data)
        return 0
    with (STATE/'lifecycle.lock').open('a') as guard:
        fcntl.flock(guard,fcntl.LOCK_EX)
        if action=='start':
            for directory in (target,data):
                if directory.stat().st_uid != owner['user']:
                    os.chown(directory,owner['user'],owner['group'])
            # fnOS can restore retained files as root when the Dev package is reinstalled.
            for filename in ('links.json','.panel.lock','.panel.log'):
                try: fd = os.open(data/filename, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                except FileNotFoundError: continue
                try:
                    info = os.fstat(fd)
                    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0 and not info.st_mode & 0o077:
                        os.fchown(fd,owner['user'],owner['group']); os.fchmod(fd,0o600)
                finally: os.close(fd)
            result = panel(action)
            if result==0 and not worker_pid():
                with (STATE/'worker.log').open('ab') as log:
                    child=subprocess.Popen(args,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True,cwd=STATE)
                pidfile.write_text(str(child.pid))
            return result
        if action=='stop':
            pid=worker_pid()
            if pid:
                try: os.kill(pid,signal.SIGTERM)
                except ProcessLookupError: pass
                deadline=time.monotonic()+4
                while worker_pid() and time.monotonic()<deadline: time.sleep(.05)
                if worker_pid(): raise LifecycleError('注册服务未停止')
            pidfile.unlink(missing_ok=True)
        return panel(action)


def main():
    import fcntl

    os.umask(0o077)
    action = sys.argv[1] if len(sys.argv) == 2 else ''
    if action not in ('start', 'stop', 'status', 'desktop-worker'):
        return 1
    try:
        if os.geteuid() == 0 and os.environ.get('TRIM_APPNAME') == APP_NAME:
            return root_panel(action)
        if action == 'desktop-worker':
            return 1
        runtime = Runtime()
        if action == 'status':
            return 0 if runtime.process() and runtime.ready() else 3
        with (runtime.data / '.panel.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            getattr(runtime, action)()
        return 0
    except LifecycleError as error:
        if action != 'status':
            report(str(error))
    except OSError:
        if action != 'status':
            report('无法访问运行目录或启动 Python 服务，请检查存储空间、目录权限和应用运行日志。')
    return 3 if action == 'status' else 1
