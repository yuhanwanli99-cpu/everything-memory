"""Make a reproducible, data-free local candidate (not a production sign-off)."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent
node = sys.argv[1] if len(sys.argv) == 2 else 'node'
if len(sys.argv) > 2:
    raise SystemExit('python scripts/package-release.py [node.exe]')

def check():
    result = subprocess.run([node,'scripts/release-check.mjs','--json'],check=True,cwd=root,stdout=subprocess.PIPE)
    return json.loads(result.stdout)

before = check()
subprocess.run([node,'--test','--test-reporter=dot'],cwd=root,check=True)
verified = check()
if verified != before:
    raise SystemExit('source changed during tests')
folder = root / 'dist'
if folder.is_symlink() or folder.resolve() != folder:
    raise SystemExit('unsafe output directory')
folder.mkdir(exist_ok=True)
name = 'longhun-next-' + verified['version'] + '-local-rc'
output = folder / (name + '.zip')
with tempfile.TemporaryDirectory(dir=folder) as tmp:
    zfile = Path(tmp)/output.name
    with zipfile.ZipFile(zfile,'x') as z:
        for rel,expected in sorted(verified['hashes'].items()):
            body = (root / rel).read_bytes()
            if hashlib.sha256(body).hexdigest() != expected:
                raise SystemExit('release source changed: ' + rel)
            item = zipfile.ZipInfo('longhun-next/' + rel,(2026,12,13,0,0,0))
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            z.writestr(item,body,compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
    with zipfile.ZipFile(zfile) as z:
        if z.testzip() or {s.removeprefix('longhun-next/'):hashlib.sha256(z.read(s)).hexdigest() for s in z.namelist()} != verified['hashes']:
            raise SystemExit('archive integrity check failed')
    digest = hashlib.sha256(zfile.read_bytes()).hexdigest()
    metadata = Path(tmp)/(name+'.json'); metadata.write_text(json.dumps({**verified,'zipSHA256':digest},ensure_ascii=False,indent=2)+'\n', encoding='utf-8')
    checksum = Path(tmp)/(output.name+'.sha256'); checksum.write_text(digest+'  '+output.name+'\n',encoding='ascii')
    for artifact in [metadata,checksum,zfile]:
        os.replace(artifact,folder/artifact.name)
print(output, digest)
