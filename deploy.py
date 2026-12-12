#!/usr/bin/env python3
"""Pull only an approved immutable source inventory from private Drive; no credentials persisted."""
import argparse, datetime, hashlib, json, os, pathlib, re, subprocess, sys
from urllib.request import Request, urlopen
from urllib.error import HTTPError

ROOT=pathlib.Path(__file__).resolve().parent
DEV='1M82ngxu0waBlq5jyr3wjwRpdNOpdPq3c'
TOOLS='1U5UbRl0KK9mFUNHodrLEz-_qj26PsleZ'
SITE='https://gwangpi.lui020913.workers.dev'
RELEASE='release-cloudflare.json'
FOLDER='application/vnd.google-apps.folder'
BASE='https://www.googleapis.com/drive/v3/files'
VERSION=re.compile(r'10\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?\Z')

def canonical_time(t):
    return datetime.datetime.fromisoformat(t.replace('Z','+00:00')).astimezone(datetime.timezone.utc).isoformat()

def entry(path,f):
    return dict(path=path,id=f['id'],size=int(f['size']),modified_time=canonical_time(f['modifiedTime']))

def validate_entries(rows):
    out={}
    if not isinstance(rows,list) or not 1<=len(rows)<=20000:raise ValueError('invalid file inventory')
    for f in rows:
        p=f['path']; parts=p.split('/')
        if (not isinstance(p,str) or any(not x or x.startswith('.') or '\\' in x or ':' in x for x in parts) or (len(parts)>1 and parts[0] not in ('assets','lib')) or (len(parts)==1 and p!='index.html' and not p.endswith('.js')) or p in out):raise ValueError('unsafe or duplicate path')
        if not re.fullmatch(r'[A-Za-z0-9_-]+',f['id']) or not 0<=int(f['size'])<=300*1024*1024:raise ValueError('invalid file metadata')
        out[p]=dict(path=p,id=f['id'],size=int(f['size']),modified_time=canonical_time(f['modified_time']))
    if not {'index.html','game.js'}<=out.keys():raise ValueError('required files absent')
    return out

def inventory_hash(rows):
    return hashlib.sha256(json.dumps(sorted(rows.values(),key=lambda x:x['path']),sort_keys=True,separators=(',',':')).encode()).hexdigest()

class Drive:
    def __init__(self):
        from google.oauth2 import service_account
        from google.auth.transport.requests import AuthorizedSession
        info=json.loads(os.environ['GDRIVE_SERVICE_ACCOUNT_JSON'])
        self.s=AuthorizedSession(service_account.Credentials.from_service_account_info(info,scopes=['https://www.googleapis.com/auth/drive.readonly']))
    def list(self,id):
        page=None; out=[]
        while True:
            params={'q':f"'{id}' in parents and trashed = false",'fields':'nextPageToken,files(id,name,mimeType,size,modifiedTime,md5Checksum)','pageSize':1000,'supportsAllDrives':'true','includeItemsFromAllDrives':'true'}
            if page:params['pageToken']=page
            r=self.s.get(BASE,params=params,timeout=60);r.raise_for_status();d=r.json();out+=d['files'];page=d.get('nextPageToken')
            if not page:return out
    def inventory(self):
        rows={}; md5={}
        def walk(id,prefix=''):
            for f in self.list(id):
                name=f['name']; p=prefix+name
                if name.startswith('.'):continue
                if '/' in name or '\\' in name or ':' in name:raise ValueError('unsafe Drive filename')
                if f['mimeType']==FOLDER:
                    if prefix or name in ('assets','lib'):walk(f['id'],p+'/')
                    continue
                if not prefix and (name!='index.html' and (not name.endswith('.js') or name=='game-before-road-prototype.js')):continue
                if p in rows:raise ValueError('duplicate Drive filename: '+p)
                if not f.get('md5Checksum') or 'size' not in f:raise ValueError('not a downloadable raw file: '+p)
                rows[p]=entry(p,f);md5[p]=f['md5Checksum']
        walk(DEV)
        return validate_entries(list(rows.values())),md5
    def release(self):
        files=[f for f in self.list(TOOLS) if f['name']==RELEASE]
        if not files:return None
        if len(files)!=1 or int(files[0].get('size',9999999))>1024*1024:raise ValueError('ambiguous/oversized release marker')
        r=self.s.get(BASE+'/'+files[0]['id'],params={'alt':'media','supportsAllDrives':'true'},timeout=60);r.raise_for_status();return r.json()
    def download(self,e,md5,target):
        target.parent.mkdir(parents=True,exist_ok=True);h=hashlib.md5(usedforsecurity=False);size=0
        with self.s.get(BASE+'/'+e['id'],params={'alt':'media','supportsAllDrives':'true'},stream=True,timeout=(30,180)) as r:
            r.raise_for_status()
            with target.open('wb') as out:
                for chunk in r.iter_content(1024*1024):
                    if not chunk:continue
                    size+=len(chunk)
                    if size>e['size']:raise ValueError('size exceeded: '+e['path'])
                    h.update(chunk);out.write(chunk)
        if size!=e['size'] or h.hexdigest()!=md5:raise ValueError('download mismatch: '+e['path'])

def live_marker():
    try:
        with urlopen(Request(SITE+'/release-info.json',headers={'Cache-Control':'no-cache'}),timeout=20) as r:
            return json.load(r)
    except (HTTPError,ValueError,TimeoutError,OSError):return None

def output(name,value):
    if os.getenv('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'],'a') as f:f.write(f'{name}={value}\n')

def main():
    p=argparse.ArgumentParser();p.add_argument('--mode',choices=['check','deploy'],required=True);p.add_argument('--version',default='10.0.25-integrated');a=p.parse_args()
    d=Drive();release=d.release();output('ready','false')
    if a.mode=='deploy' and (not release or release.get('approved') is not True):print('No approved release; no deployment.');return
    rows,md5=d.inventory()
    if a.mode=='check':
        version=a.version
        marker={'approved':False,'version':version,'files':list(sorted(rows.values(),key=lambda x:x['path']))}
        (ROOT/'proposed-release.json').write_text(json.dumps(marker,indent=2,ensure_ascii=False)+'\n')
    else:
        version=release['version']; expected=validate_entries(release['files'])
        if rows!=expected:raise ValueError('Source changed since approval; deployment blocked.')
    if not VERSION.fullmatch(version):raise ValueError('invalid version')
    fingerprint=inventory_hash(rows);marker={'version':version,'source_sha256':fingerprint}
    if a.mode=='deploy' and live_marker()==marker:print('Already deployed; skipping.');return
    work=ROOT/'work';dev=work/'dev';dev.mkdir(parents=True,exist_ok=False)
    for path,e in sorted(rows.items()):
        d.download(e,md5[path],dev/path);print('Verified:',path,flush=True)
    if d.inventory()!=(rows,md5):raise ValueError('Drive inventory changed during download; deployment blocked.')
    subprocess.run(['node','--check',str(dev/'game.js')],check=True)
    subprocess.run([sys.executable,str(ROOT/'prepare_cloudflare.py'),'--project',str(work),'--output',str(ROOT/'public'),'--expected-version',version],check=True)
    (ROOT/'public'/'release-info.json').write_text(json.dumps(marker)+'\n')
    if a.mode=='deploy':
        if d.release()!=release:raise ValueError('Approval changed during build; deployment blocked.')
        output('ready','true')
    print('Build verified:',version,fingerprint)

if __name__=='__main__':main()
