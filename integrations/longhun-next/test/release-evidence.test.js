import assert from 'node:assert/strict';
import test from 'node:test';
import { evaluateRun } from '../scripts/verify-auto-run.mjs';
import { declarationMatrix, registrations } from '../scripts/compare-qqbridge.mjs';
import { releaseFiles, releaseVersion } from '../scripts/release-files.mjs';
import { RUNTIME_VERSION } from '../src/auto-runtime.js';

const entry=(operation,code,status='observed')=>({at:'2026-12-13T09:00:00.000+08:00',operation,code,status});
const trace=[entry('autoRun','v0_3_15_qmt_111'),entry('startAutoReception',null,'ok'),entry('autoCalibration','callback_and_echo','ok'),
  entry('autoModel','first_request'),entry('autoDecision','reply','ok'),entry('autoDispatch','claimed'),entry('autoDeliveryCheck','wire_matched'),
  entry('autoEcho','same_message'),entry('autoCallback','result_zero'),entry('autoReply','callback_and_echo','ok'),
  entry('autoMemory','archived','ok'),entry('autoStopped','stopped','ok')];
test('offline receipt checker never counts a prior build, missing proof, duplicate claim, stale login or unconfirmed write as a complete run',()=>{
  assert.equal(evaluateRun(trace).localChainVerified,true);
  assert.equal(evaluateRun(trace).recipientVerified,false);
  for(let i=0;i<trace.length;i++) if(i!==10) assert.equal(evaluateRun(trace.filter((_,idx)=>idx!==i)).localChainVerified,false,trace[i].operation);
  for(const item of [trace[5],trace[10],entry('login',null,'ok'),entry('autoModel','cancelled','failed')])
    assert.equal(evaluateRun([...trace.slice(0,6),item,...trace.slice(6)]).localChainVerified,false);
  assert.equal(evaluateRun([...trace,...trace.slice(1)]).localChainVerified,false);
});
test('release tool surfaces come from executable declarations and never assume unconfigured opt-ins',()=>{
  assert.equal(releaseVersion,RUNTIME_VERSION); assert.equal(new Set(releaseFiles).size,releaseFiles.length);
  const m=declarationMatrix(); assert.equal(m.freshAuto.length,0); assert.equal(m.savedAllBaseAuto.length,3);
  assert.equal(m.optInAuto.length,17); assert.equal(m.manual.length,25);
  assert.ok(m.optInAuto.every(t=>m.manual.some(row=>row.name===t.name)));
  assert.ok(m.optInAuto.every(t=>!['qq_get_unread_messages','qq_mark_read','qq_send_message','qq_get_message_images'].includes(t.name)));
  assert.deepEqual(registrations("// server.tool('fake')\n server.tool(\n'qq_status', {})\nserver.registerTool(\"web_fetch\", {})",'ref.js'),
    [{id:'qq_status',file:'ref.js',line:2},{id:'web_fetch',file:'ref.js',line:4}]);
});

test('an opted-in ignored ordinary turn needs no dispatch and cannot be counted as a send or memory write',()=>{
  const plainTag=entry('autoRun','v0_3_15_qmt_111_plain');
  const quiet=[trace[3],entry('autoDecision','ignore','ok')];
  const values=[plainTag,trace[1],trace[2],...quiet,...trace.slice(3)];
  const run=evaluateRun(values);
  assert.equal(run.ordinary,true); assert.equal(run.ignored,1); assert.equal(run.confirmed,1);
  assert.equal(run.localChainVerified,true);
  assert.equal(evaluateRun([trace[0],...values.slice(1)]).localChainVerified,false);
  assert.equal(evaluateRun([...values.slice(0,5),trace[10],...values.slice(5)]).localChainVerified,false);
});
