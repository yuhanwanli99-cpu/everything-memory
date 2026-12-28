// Offline release gate. A passing integrity check is deliberately distinct from a production release.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';
import { releaseVersion, releaseFiles } from './release-files.mjs';
import { RUNTIME_VERSION } from '../src/auto-runtime.js';
import { inspectCoverageFromWorkspace } from './verify-coverage.mjs';
import { WHALE_SOURCE_SHA256 } from '../src/builtin-personas.js';
import { BUILTIN_AVATAR_RELATIVE_PATH, BUILTIN_AVATAR_SOURCE } from '../src/builtin-avatar.js';
import { declarationMatrix } from './compare-qqbridge.mjs';
const root=fs.realpathSync(fileURLToPath(new URL('..',import.meta.url)));
const installedArg=process.argv.slice(2).find(a=>a.startsWith('--installed='));
const production=process.argv.includes('--production');
const json=process.argv.includes('--json');
if(process.argv.slice(2).some(s=>s!==installedArg && !['--production','--json'].includes(s))) throw Error('unknown argument');
const installed=installedArg && path.resolve(installedArg.slice('--installed='.length));
const expect=(condition,why)=>{if(!condition) throw Error(why);};
const inventory=base=>Object.fromEntries(releaseFiles.map(rel=>{
  const file=path.join(base,rel), stat=fs.lstatSync(file);
  expect(stat.isFile() && stat.nlink===1 && path.relative(base,fs.realpathSync(file))===path.normalize(rel) && stat.size<2000000,'unsafe release entry: '+rel);
  const digest=createHash('sha256').update(fs.readFileSync(file)).digest('hex');
  return [rel,digest];
}));
const data=rel=>JSON.parse(fs.readFileSync(path.join(root,rel),'utf8'));
const hashes=inventory(root), manifest=data('manifest.json'), pkg=data('package.json'), pi=data('vendor/pi/provenance.json');
expect(!pkg.dependencies && !pkg.devDependencies && !pkg.scripts?.postinstall && manifest.slug==='longhun_next' && manifest.version===releaseVersion && pkg.version===releaseVersion && RUNTIME_VERSION===releaseVersion,'unexpected runtime metadata');
expect(Object.values(manifest.injects).every(s=>hashes[s.replace(/^\.\//,'')]),'missing entrypoint');
expect(hashes['vendor/pi/pi-core.cjs']===pi.sha256 && hashes['vendor/qq-bridge/roles/小鲸鱼.md']===WHALE_SOURCE_SHA256 && hashes[BUILTIN_AVATAR_RELATIVE_PATH]===BUILTIN_AVATAR_SOURCE.sha256,'vendor hashes');
expect(fs.readFileSync(path.join(root,'vendor/qq-bridge/LICENSE'),'utf8').includes('Required Notice: Copyright 2026 Derpyu520'),'missing attribution');
expect(Object.keys(hashes).length===releaseFiles.length && fs.readdirSync(path.join(root,'src')).every(f=>hashes['src/'+f]),'incomplete allowlist');
if(installed) {
  expect(!fs.lstatSync(installed).isSymbolicLink() && path.basename(installed)==='longhun-next','expected installed plugin folder');
  for(const rel of fs.readdirSync(installed,{recursive:true})) {
    const entry=rel.split(path.sep).join('/');
    expect(!fs.lstatSync(path.join(installed,rel)).isSymbolicLink() && (Object.hasOwn(hashes,entry) || releaseFiles.some(f=>f.startsWith(entry+'/'))),'extra installed entry');
  }
  expect(JSON.stringify(inventory(installed))===JSON.stringify(hashes),'deployment hash mismatch');
}
const ledger=inspectCoverageFromWorkspace(); expect(ledger.valid,'coverage ledger mismatch');
const declarations=declarationMatrix();
// A reviewed record must identify this exact runtime, not an older artifact or another release.
// This checks binding and file integrity only. A reviewer must evaluate the actual evidence.
const buildDigest=createHash('sha256').update(JSON.stringify(hashes)).digest('hex');
const directory=path.join(root,'docs','acceptance',releaseVersion);
const gateNames=['operator-and-recipient','continuous-operation','asset-rights'];
const approvals=Object.fromEntries(gateNames.map(name=>{
  const meta=path.join(directory,name+'.json'), report=path.join(directory,name+'.md');
  if(!fs.existsSync(meta) || !fs.existsSync(report)) return [name,false];
  for(const file of [meta,report]) {
    const stat=fs.lstatSync(file);
    if(!stat.isFile() || stat.nlink!==1 || stat.size<1 || stat.size>262144 || path.relative(root,fs.realpathSync(file))!==path.relative(root,file)) return [name,false];
  }
  const approval=JSON.parse(fs.readFileSync(meta,'utf8'));
  const digest=createHash('sha256').update(fs.readFileSync(report)).digest('hex');
  return [name,approval?.gate===name && approval.version===releaseVersion && approval.buildDigest===buildDigest && approval.verdict==='approved' &&
    typeof approval.reviewer==='string' && !!approval.reviewer.trim() && approval.evidenceSha256===digest];
}));
const gates={minimumVerified:Math.ceil(ledger.total*.9),verified:ledger.verifiedNewRuntime,
  blockers:gateNames.filter(name=>!approvals[name])};
if(gates.verified<gates.minimumVerified) gates.blockers.unshift('Insufficient complete QQ evidence for the 90% target');
const productionReady=!gates.blockers.length;
console.log(JSON.stringify({version:releaseVersion,buildDigest,files:releaseFiles.length,integrity:true,installedMatch:installed?true:null,productionReady,gates,
  ...(json?{hashes,declarations}:{})},null,2));
if(production && !productionReady) process.exitCode=1;
