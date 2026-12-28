// Read a single account/process audit stream. This is a local receipt check;
// explicitly not proof of recipient delivery or of the visual content.
import fs from 'node:fs';
import {createHash} from 'node:crypto';
import {pathToFileURL} from 'node:url';
import path from 'node:path';
import {evaluateRun, readRun} from './verify-auto-run.mjs';
import {releaseVersion} from './release-files.mjs';
const seq={sync:['list'],more:['list'],collect:['collect','list'],remark:['remark','list'],learn:['learn','list'],send:['send']};
const finish={sync:'synced',more:'synced',collect:'collected',remark:'remark_confirmed',learn:'remark_calibrated',send:'sent_confirmed',preview:'preview',view:'preview',note:'noted'};
export function evaluateStickerRun(rows){
  let run,tag,op,events=[];
  for(const {operation,status,code,at} of rows){
    if(operation==='autoRun'){tag=code;continue;}
    if(operation==='startAutoReception'&&status==='ok'){
      const ok=tag?.startsWith('v'+releaseVersion.replaceAll('.','_')+'_qmt_') && /_st(?:k)?$/.test(tag);
      run=ok?{mode:tag.endsWith('_st')?'toolbox':'agent',started:at,calibrated:false,confirmed:{},failed:0,ambiguous:0,chatModelRequests:0,recipientVerified:false}:undefined;
      tag=op=null;events=[];continue;
    }
    if(!run||run.closed)continue;
    if(operation==='autoStopped'||operation==='login'){run.closed=true;run.interrupted=operation==='login';continue;}
    if(operation==='autoCalibration'&&status==='ok'&&code==='callback_and_echo')run.calibrated=true;
    if(operation==='autoModel'&&status==='observed'&&['first_request','after_tool','query_planner'].includes(code))run.chatModelRequests++;
    if(operation!=='autoSticker'||!code)continue;
    if(!run.calibrated){run.ambiguous++;continue;}
    if(status==='failed'){run.failed++;run.lastError=/^STICKER_[A-Z_]{1,34}$/.test(code)?code:'STICKER_FAILED';op=null;events=[];continue;}
    if(code.startsWith('working_')){if(op)run.ambiguous++;op=code.slice(8);events=[];continue;}
    if(!op||!Object.hasOwn(finish,op))continue;
    if(/^(?:claimed|ack|wire|echo)_/.test(code)){events.push(code);continue;}
    if(code==='unchanged'||code==='duplicate'){op=null;continue;}
    if(code!==finish[op])continue;
    const required=(seq[op]??[]).flatMap(k=>[...(k==='learn'?[]:['claimed_'+k]),'wire_'+k,'ack_'+k,...(k==='send'?['echo_send']:[])]);
    if(events[0]==='claimed_list'&&['collect','remark','learn','send'].includes(op))required.unshift('claimed_list','wire_list','ack_list');
    if(op==='send'&&events.at(-1)==='ack_send'&&events.at(-2)==='echo_send')events.splice(-2,2,'ack_send','echo_send');
    if(JSON.stringify(events)===JSON.stringify(required))run.confirmed[op]=(run.confirmed[op]??0)+1;
    else run.ambiguous++;
    op=null;events=[];
  }
  if(!run)return {status:'NO_CURRENT_STICKER_RUN'};
  // _st marks a manual toolbox run. _stk is the independent Agent permission.
  const base=evaluateRun(rows);
  const valid=base.versionMatched&&base.stickerTest&&base.manualStop&&!base.interrupted&&!base.anomalies&&!base.errors;
  return {...run,pending:!!op,localToolboxReceipts:!!(valid&&run.mode==='toolbox'&&run.closed&&!run.interrupted&&!op&&run.calibrated&&!run.chatModelRequests&&!run.failed&&!run.ambiguous&&
    ['sync','preview','note','collect','send','learn','remark'].every(k=>run.confirmed[k]))};
}
if(process.argv[1]&&pathToFileURL(path.resolve(process.argv[1])).href===import.meta.url){
  const files=process.argv.slice(2);const base=readRun(files);
  const rows=files.flatMap((f,i)=>{
    const data=fs.readFileSync(f);
    if(createHash('sha256').update(data).digest('hex')!==base.hashes[i])throw Error('核验期间审计文件已发生变化');
    return data.toString('utf8').split('\n').filter(line=>line.trim()).map(line=>JSON.parse(line));
  });
  const result=evaluateStickerRun(rows);
  console.log(JSON.stringify({...result,hashes:base.hashes},null,2));
  if(!result.localToolboxReceipts)process.exitCode=1;
}
