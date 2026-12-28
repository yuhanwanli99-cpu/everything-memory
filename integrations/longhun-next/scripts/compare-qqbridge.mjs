// Only read fixed text files in the reference tree. Never import it or run its build/install hooks.
import fs from 'node:fs';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import { inspectCoverageFromWorkspace } from './verify-coverage.mjs';
import { releaseVersion } from './release-files.mjs';
import { createWorkbenchTools, DEFAULT_V2_TOOLING, v2ToolFlags } from '../src/v2-tooling.js';
import { automaticTools, AUTO_DEFAULTS } from '../src/auto-runtime.js';
import { stickerTurn } from '../src/stickers.js';
import { V2_DEFAULT } from '../src/social-v2.js';

export const upstreamFiles = ['src/mcp-snowluma-safe.js','src/mcp-web-search-safe.js','src/mcp-host-server.js'];
export function registrations(text, file) {
  return [...text.matchAll(/^\s*server\.(?:tool|registerTool)\(\s*['"](\w+)['"]/gm)].map(m=>({
    id:m[1],file,line:text.slice(0,m.index+m[0].indexOf('server.')).split('\n').length
  }));
}
// Union over legal contexts; e.g. image and voice are not inputs to the same turn.
// A declared capability is not proof of invocation, consent or delivery.
export function declarationMatrix() {
  const saved = {...DEFAULT_V2_TOOLING,tools:Object.fromEntries(v2ToolFlags.map(k=>[k,true]))};
  function collect(auto,opts,settings=saved) {
    const config = auto ? automaticTools(settings,opts) : settings;
    const common = {config,automatic:auto,policy:V2_DEFAULT,input:{wakeReason:'mention',directed:true},
      memory:!auto || opts.memory ? {confirmed(){}} : null, web:{linkCount:1,canFetch:()=>true}, wait(){}};
    const scenarios = auto ? [{}] : [{conversation:{}},{image:{}},{transcript:'test'},{voiceCatalog:{},memory:null}];
    const names=new Map();
    for(const scenario of scenarios) {
      const tools=createWorkbenchTools({...common,...(!auto?{proposeWake(){},selfImage(){}}:{}),...scenario});
      if(new Set(tools.map(t=>t.name)).size!==tools.length) throw Error('duplicate declaration');
      for(const tool of tools) names.set(tool.name,{name:tool.name,after:tool.after??null,parameters:tool.parameters});
    }
    return [...names.values()].sort((a,b)=>a.name.localeCompare(b.name,'en'));
  }
  const stickerConfig={vision:true,notes:true,send:true,solo:true,remark:true,collect:true};
  const stickerOptIn=[false,true].flatMap(picture=>stickerTurn({config:stickerConfig,input:{picture},items:[],source:{file:true},remarkReady:true}).tools)
    .map(({name,description,parameters,after})=>({name,description,parameters,optionalAfter:after??null}));
  return {stickerOptIn,freshAuto:collect(true,AUTO_DEFAULTS,DEFAULT_V2_TOOLING),savedAllBaseAuto:collect(true,AUTO_DEFAULTS),
    optInAuto:collect(true,{queue:true,memory:true,tools:true}),manual:collect(false,{})};
}
export function compare(reference) {
  const root=fs.realpathSync(reference), digests={};
  function read(file){
    const target=path.join(root,file), stat=fs.lstatSync(target);
    if(!stat.isFile() || stat.size>4000000 || path.relative(root,fs.realpathSync(target))!==path.normalize(file)) throw Error('invalid reference file: '+file);
    const data=fs.readFileSync(target); digests[file]=createHash('sha256').update(data).digest('hex'); return data.toString('utf8');
  }
  const {version,license}=JSON.parse(read('package.json'));
  const upstream=upstreamFiles.flatMap(file=>registrations(read(file),file));
  const refConfig=JSON.parse(read('config.example.json')).socialV2;
  const configKeys=Object.keys(refConfig.tools);
  const definitions=[['src/bridge.js',['evaluateWakeTriggerV2','buildWakeSnapshotV2','buildWakePromptV2','scheduleWakeV2','scheduleProactiveCheckV2',
    'syncStickerLibrary','sendStickerV2','setStickerRemarkV2','collectStickerV2','sendVoiceV2','fetchOneBotImage','rememberForwardMedia','runSlangResearch','sendBurstToQQ']],
    ['public/console.html',['loadV2Config','saveV2Config']]];
  const anchors=definitions.flatMap(([file,methods])=>{const lines=read(file).split('\n');
    return methods.map(name=>({name,file,line:lines.findIndex(s=>s.includes('function '+name+'('))+1}));});
  const ledger=inspectCoverageFromWorkspace(), declarations=declarationMatrix();
  const declared=Object.fromEntries(Object.entries(declarations).map(([k,v])=>[k,v.map(t=>t.name)]));
  const known=new Set(ledger.items.map(t=>t.id)), ids=new Set(upstream.map(t=>t.id));
  const missing=[...known].filter(id=>!ids.has(id)), added=[...ids].filter(id=>!known.has(id));
  const duplicates=upstream.filter((t,i)=>upstream.findIndex(r=>r.id===t.id)!==i).map(t=>t.id);
  const extensions=[...new Set(Object.values(declared).flat().filter(n=>!known.has(n)))];
  const items=ledger.items.map(row=>({...row,registration:upstream.find(t=>t.id===row.id)??null,
    piModes:Object.keys(declared).filter(m=>declared[m].includes(row.id))}));
  const inconsistent=items.filter(t=>t.piModes.length && ['未接','不引入'].includes(t.state)).map(t=>t.id);
  const consistent=ledger.valid && ![...missing,...added,...duplicates,...inconsistent].length && configKeys.length===30 && anchors.every(a=>a.line);
  return {next:releaseVersion,reference:{version,license,digests,registrationCount:upstream.length,unique:ids.size,
      socialV2Sections:Object.keys(refConfig),toolSwitches:configKeys,anchors},
    consistent,missing,added,duplicates,inconsistent,ledgerErrors:ledger.errors,counts:ledger.counts,verified:ledger.verifiedNewRuntime,
    minimumFor90Percent:Math.ceil(ledger.total*.9),items,extensions,declared,
    note:'Only a static reference and local declaration comparison. Context-dependent tools are a union, not all offered at once. Not a QQ acceptance result.'};
}
if(process.argv[1] && pathToFileURL(path.resolve(process.argv[1])).href===import.meta.url){
  if(!process.argv[2]) throw Error('node scripts/compare-qqbridge.mjs <qq-bridge-main> [--json]');
  const data=compare(process.argv[2]);
  console.log(JSON.stringify(process.argv.includes('--json') ? data : {reference:data.reference.version,registrations:data.reference.unique,
    referenceSettings:data.reference.toolSwitches.length,consistent:data.consistent,counts:data.counts,verified:data.verified,
    declarationTotals:Object.fromEntries(Object.entries(data.declared).map(([k,v])=>[k,v.length])),extensions:data.extensions,
    unresolvedAnchors:data.reference.anchors.filter(a=>!a.line),missing:data.missing,added:data.added},null,2));
  if(!data.consistent) process.exitCode=1;
}
