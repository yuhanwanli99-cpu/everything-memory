'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { createRunner } = require('./history_runner.cjs');

function fixture(change = {}) {
  const frames = [], read = [];
  let current = 'u_FakeAccount';
  const groups = ['123456', '654321'];
  const reader = {
    reset() {},
    async groups() { return groups; },
    async page(group, before) {
      read.push([group, before]);
      if (before !== '0') return {items:[],done:true,scanned:0,cursor:null};
      return {items:[{group, text:'模拟来源'}],done:false,scanned:1,cursor:'8211111111111111111'};
    },
    ...change.reader,
  };
  const exchange = (frame, cb) => {
    frames.push(frame);
    const normal = {ok:true, status:'history', enabled:true, run_id:2, jobs:[[0,'0'],[1,'0']]};
    const response = { ...normal, ...change.reply?.(frame) };
    queueMicrotask(() => cb(response.ok, response));
    return () => cb(false,null);
  };
  const runner = createRunner({ exchange, reader, current:()=>current, pause: async () => {} });
  return {frames,read,runner,logout:()=>{current=null;runner.reset();}};
}

test('round robin pages across current membership; no reply or real time envelope',async () => {
  const f=fixture();
  await f.runner.pulse();
  assert.deepEqual(f.read.map(r=>r[0]),['123456','654321','123456','654321']);
  assert.ok(f.frames.every(r=>r.kind==='history' && !r.reply && !r.message));
  assert.equal(f.frames.filter(r=>r.action==='page' && r.done).length,2);
  assert.equal(f.frames[4].before,f.frames[2].cursor);
});

test('persistent cursor, stale run and disabled flag',async () => {
  const f=fixture({reply:frame=>frame.action==='begin'?{jobs:[[1,'777']]}:{stop:true}});
  await f.runner.pulse();
  assert.deepEqual(f.read,[['654321','777']]);
  const off=fixture({reply:()=>({enabled:false})});
  await off.runner.pulse();
  assert.deepEqual(off.read,[]);
});

test('one denial never stops other groups or acknowledges an unread cursor',async () => {
  const f=fixture({reader:{async page(group) {
    if (group==='123456') throw Error('test');
    return {items:[],cursor:null,done:true,scanned:0};
  }}});
  await f.runner.pulse();
  assert.deepEqual(f.frames.map(d=>d.action),['poll','begin','error','page']);
  assert.equal(f.frames.at(-1).group,'654321');
});

test('logout during a read discards the historical page',async () => {
  const f=fixture({reader:{async page(){f.logout();return {items:[],cursor:null,done:true,scanned:0};}}});
  await f.runner.pulse();
  assert.deepEqual(f.frames.map(d=>d.action),['poll','begin']);
});

test('a repeated cursor is bounded and recorded as a failure, not a complete group',async () => {
  const f=fixture({reader:{async page(group,before){return {items:[],cursor:before,done:false,scanned:1};}}});
  await f.runner.pulse();
  assert.deepEqual(f.frames.map(d=>d.action),['poll','begin','error','error']);
});
