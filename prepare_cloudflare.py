#!/usr/bin/env python3
"""Build a separate Cloudflare static asset directory from Gwangpi/dev. Python 3 only."""
import argparse, gzip, hashlib, json, os, pathlib, re, shutil, tempfile
LIMIT=25*1024*1024
CHUNK=16*1024*1024
EXPECTED={'assets/routes.js','assets/buildings-local39.js','assets/urban-local90.js','assets/local-roads630.js','assets/buildings114.js','assets/urban-local88.js'}
# Only explicitly opt-in historical experiments or caught fallback scripts.
OPTIONAL={'assets/urban-local89.js','assets/boundary-local82.js','assets/road-repair-local44.js','assets/road-local41.js','assets/road-fill-local05.js','terrain105.js'}
OPTIONAL_BYTES={'assets/hd-surface104.json','assets/station107.json','assets/tunnel108.json','assets/terrain105.json'}
LOADER=r'''    const gpCloudPath = new URL(path, location.href).pathname.replace(/^\//, '');
    if (GP_CLOUD_MISSING.includes(gpCloudPath)) throw Error('Optional legacy asset not installed: '+path);
    const gpCloudEntry = GP_CLOUD_MANIFEST[new URL(path, location.href).pathname.replace(/^\//, '')];
    if (gpCloudEntry) {
        if (typeof DecompressionStream !== 'function') throw Error('Cloud deployment requires a browser supporting gzip DecompressionStream');
        const chunks=[];
        for (const part of gpCloudEntry.parts) {
            const r=await fetch(new URL(part.path,location.href));
            if(!r.ok)throw Error('Cloud asset download failed: '+part.path+' ('+r.status+')');
            const data=await r.arrayBuffer();
            if(data.byteLength!==part.size)throw Error('Cloud asset length mismatch: '+part.path);
            chunks.push(data);
        }
        const compressed=new Blob(chunks);
        const source=await new Response(compressed.stream().pipeThrough(new DecompressionStream('gzip'))).blob();
        chunks.length=0;
        if(source.size!==gpCloudEntry.size)throw Error('Cloud asset decompression length mismatch: '+path);
        const url=URL.createObjectURL(new Blob([source],{type:'text/javascript;charset=utf-8'}));
        try { await gpCloudRunScript(url,path); } finally { URL.revokeObjectURL(url); }
        return;
    }
    return gpCloudRunScript(path,path);
}
function gpCloudRunScript(path,label){
    return new Promise((resolve,reject)=>{
        const el=document.createElement('script');
        el.src=path; el.async=false;
        el.onload=()=>{el.remove();resolve();};
        el.onerror=()=>{el.remove();reject(Error(label+' 실행 실패'));};
        document.head.append(el);
    });
}'''
ORIGINAL=re.compile(r"async function script\(path\)\s*\{\s*return new Promise\(\(resolve,reject\)=>\{.*?document\.head\.append\(el\);\s*\}\);\s*\}",re.S)

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()

def build(project, output, expected_version):
    dev=project/'dev'; index=dev/'index.html'
    if not index.is_file() or not (dev/'game.js').is_file():raise SystemExit('Missing dev/index.html or dev/game.js')
    if output.exists():raise SystemExit(f'Output exists: {output}. Choose a new --output path; nothing overwritten.')
    if output==dev or dev in output.parents:raise SystemExit('Output must be outside dev')
    html=index.read_text(encoding='utf-8'); game=(dev/'game.js').read_text(encoding='utf-8')
    if len(ORIGINAL.findall(html))!=1:raise SystemExit('Unexpected index script loader; no files modified.')
    refs={x.split('?')[0] for x in re.findall(r"\bscript\(['\"]([^'\"]+)['\"]\)",html)}
    if not EXPECTED <= refs:raise SystemExit('Unexpected loader layout: expected six large assets not all referenced.')
    if expected_version not in game:raise SystemExit('Expected release version not found in game.js')
    selected={index,dev/'game.js'}
    missing=[]
    for ref in sorted(refs):
        p=dev/ref
        if not p.is_file():
            if ref in OPTIONAL:
                missing.append(ref)
                print(f'OPTIONAL SKIP: {ref}',flush=True)
                continue
            raise SystemExit(f'Missing required script: {ref}')
        selected.add(p)
    byte_refs=set(re.findall(r"\bbytes\(['\"]([^'\"]+)['\"]\)",html))
    byte_refs.update('assets/buildings/'+k+'.jpg' for k in ('atlas','blank','trim','digits'))
    for ref in sorted(byte_refs):
        if not (dev/ref).is_file():
            if ref in OPTIONAL_BYTES:
                print(f'OPTIONAL DATA ABSENT: {ref}',flush=True)
                continue
            raise SystemExit(f'Missing required data: {ref}')
    for folder in ('assets','lib'):
        if not (dev/folder).is_dir():raise SystemExit(f'Missing {folder}')
        for p in (dev/folder).rglob('*'):
            if p.is_symlink():raise SystemExit(f'Symlink found, review manually: {p}')
            if p.is_file() and not any(part.startswith('.') for part in p.relative_to(dev).parts):selected.add(p)
    for p in selected:
        rel=p.relative_to(dev)
        if p.is_symlink() or not p.resolve().is_relative_to(dev.resolve()):raise SystemExit(f'Unsafe path: {p}')
        if p.suffix.lower() in {'.pem','.key','.p12','.pfx','.env','.sqlite','.db','.zip','.tar','.gz'} or any(s in p.name.lower() for s in ('credential','secret','private-key','authtoken')):raise SystemExit(f'Review unexpected asset: {rel}')
        if p.stat().st_size>LIMIT and (str(rel) not in refs or p.suffix!='.js'):raise SystemExit(f'Unsupported oversized file: {rel}')
    output.parent.mkdir(parents=True,exist_ok=True)
    tmp=pathlib.Path(tempfile.mkdtemp(prefix='.gwangpi-build-',dir=output.parent)); manifest={}
    try:
        for p in sorted(selected):
            rel=p.relative_to(dev).as_posix()
            if p==index:continue
            size=p.stat().st_size
            if size<=LIMIT:
                target=tmp/rel;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,target);continue
            digest=sha(p); parts=[]; folder=tmp/'_gpchunks'/f'{p.stem}-{digest[:20]}';folder.mkdir(parents=True)
            archive=tmp/'_temporary.gz'
            with p.open('rb') as src, archive.open('wb') as raw:
                with gzip.GzipFile(filename='',fileobj=raw,mode='wb',compresslevel=5,mtime=0) as gz:shutil.copyfileobj(src,gz,1024*1024)
            check=hashlib.sha256()
            with gzip.open(archive,'rb') as gz:
                for b in iter(lambda:gz.read(1024*1024),b''):check.update(b)
            if check.hexdigest()!=digest:raise RuntimeError(f'Round-trip mismatch: {rel}')
            with archive.open('rb') as f:
                for i,b in enumerate(iter(lambda:f.read(CHUNK),b'')):
                    target=folder/f'{i:03d}.bin';target.write_bytes(b);parts.append({'path':target.relative_to(tmp).as_posix(),'size':len(b)})
            archive.unlink();manifest[rel]={'size':size,'parts':parts}
            print(f'{rel}: {size/1024**2:.1f} MiB -> {sum(x["size"] for x in parts)/1024**2:.1f} MiB ({len(parts)} parts, SHA256 verified)',flush=True)
        replacement='const GP_CLOUD_MISSING='+json.dumps(missing)+';\nconst GP_CLOUD_MANIFEST='+json.dumps(manifest,separators=(',',':'))+';\nasync function script(path){\n'+LOADER
        cloud_html=ORIGINAL.sub(lambda _:replacement,html,count=1)
        # The cloud build may need substantially longer than the local 90s boot budget.
        cloud_html=cloud_html.replace("fail('초기화 90초 초과: '+stage),90000","fail('초기화 300초 초과: '+stage),300000")
        (tmp/'index.html').write_text(cloud_html,encoding='utf-8')
        files=[p for p in tmp.rglob('*') if p.is_file()]
        if len(files)>20000 or any(p.stat().st_size>LIMIT for p in files):raise RuntimeError('Cloudflare size/count limit failed')
        tmp.rename(output)
        print(f'\nREADY: {output}\nFiles: {len(files)}; total: {sum(p.stat().st_size for p in output.rglob("*") if p.is_file())/1024**2:.1f} MiB')
        print('Review all files before public deployment. Original dev unchanged.')
        for p in sorted(output.rglob('*')):
            if p.is_file():print(p.relative_to(output))
    finally:
        if tmp.exists():shutil.rmtree(tmp)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--project',type=pathlib.Path,default=pathlib.Path.home()/'Documents/Gwangpi');p.add_argument('--output',type=pathlib.Path);p.add_argument('--expected-version',required=True)
    a=p.parse_args();project=a.project.expanduser().resolve();output=(a.output or project/'deploy-cloudflare').expanduser().resolve();build(project,output,a.expected_version)
if __name__=='__main__':main()
