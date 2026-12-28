import test from 'node:test';
import assert from 'node:assert/strict';
import { autoOptions, automaticTools, createAutoInbox, createRunMetrics, AUTO_DEFAULTS, AUTO_WEB, AUTO_LOCAL, AUTO_MEMORY, QUEUE_TTL } from '../src/auto-runtime.js';
import { DEFAULT_V2_TOOLING, v2ToolFlags } from '../src/v2-tooling.js';
import { createV2Budget, V2_DEFAULT } from '../src/social-v2.js';

test('automatic session grants are explicit booleans and never enable a disabled tool', () => {
  const all = {queue:true, memory:true, tools:true};
  assert.deepEqual(autoOptions(all), all);
  assert.ok(Object.isFrozen(autoOptions(all)));
  const accessor = { ...all, get tools() { assert.fail('getter must not run'); } };
  for (const input of [null, [], {}, accessor, {...all, extra:true}, {...all, queue:'true'}, {...all, memory:1}, Object.create(all)])
    assert.throws(() => autoOptions(input), { code:'V2_TOOLING_INVALID' });
  const config = {tools:Object.fromEntries(v2ToolFlags.map(k => [k,true]))};
  const enabled = opts => Object.keys(automaticTools(config, opts).tools).filter(k => automaticTools(config, opts).tools[k]).sort();
  assert.deepEqual(enabled(), [...AUTO_WEB].sort());
  assert.deepEqual(enabled({...all,tools:false}), enabled(AUTO_DEFAULTS));
  assert.deepEqual(enabled({...all,memory:false}), [...AUTO_WEB,...AUTO_LOCAL,'waitMessages'].sort());
  assert.deepEqual(enabled(all), [...AUTO_WEB,...AUTO_LOCAL,...AUTO_MEMORY,'waitMessages'].sort());
  assert.deepEqual(automaticTools(DEFAULT_V2_TOOLING,all).tools, DEFAULT_V2_TOOLING.tools);
});

test('queue is bounded, fair on cooldown, rejects stale time and respects the shared model budget', () => {
  let ms = 10000; const now = () => ms;
  const policy = {...V2_DEFAULT, maxDraftsPerMinute:2}, budget = createV2Budget(now);
  const box = createAutoInbox({now, delayFor:who=>budget.delayMs(who,policy)});
  budget.reserve('a',policy);
  for(const senderUid of 'aabbccdd') assert.equal(box.offer({senderUid}),true);
  assert.equal(box.offer({senderUid:'e'}),false);
  assert.equal(box.take(true).delay,QUEUE_TTL);
  assert.equal(box.take(false).input.senderUid,'b');
  assert.equal(box.offer({senderUid:'a'}),false);
  budget.reserveContinuation(policy); assert.equal(box.take(false).delay,60000);
  ms+=60000; assert.equal(box.take(false).input.senderUid,'a');
  ms+=30000; assert.deepEqual(box.take(false),{});
  assert.deepEqual(box.stats(),{queued:0,expired:6,overflow:2});
  box.offer({senderUid:'c'}); ms--; assert.deepEqual(box.take(false),{});
  box.offer({senderUid:'d'}); assert.equal(box.clear(),1);
});

test('usage totals distinguish unreported, partial, and zero provider counts', () => {
  const meter = createRunMetrics(); meter.begin(); meter.usage({}); meter.finish(false,3.2);
  assert.deepEqual(meter.snapshot(),{requests:1,reported:0,total:null,failed:1,lastMs:3});
  meter.begin(); meter.usage({total_tokens:0}); assert.equal(meter.snapshot().total,0);
  meter.begin(); meter.usage({prompt_tokens:12,completion_tokens:9}); meter.finish(true,20.8);
  meter.begin(); meter.usage({total_tokens:-5});
  assert.deepEqual(meter.snapshot(),{requests:4,reported:2,total:21,failed:1,lastMs:21});
});

test('follow-up consumes only one same-speaker mention, never the rest of the queue; timeout and cancellation are final',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const box=createAutoInbox(), controller=new AbortController(), {signal}=controller;
  const input=senderUid=>({senderUid,text:'fixture-'+senderUid});
  box.offer(input('a')); box.offer(input('b'));
  assert.deepEqual(await box.followup('b',1000,signal),{status:'message_arrived',text:'fixture-b'});
  assert.equal(box.take(false).input.senderUid,'a');
  const wait=box.followup('a',1000,signal); box.offer(input('b')); box.offer(input('a'));
  assert.equal((await wait).text,'fixture-a'); assert.equal(box.take(false).input.senderUid,'b');
  const timeout=box.followup('b',1000,signal); t.mock.timers.tick(1000); assert.equal((await timeout).status,'timeout');
  const stop=box.followup('b',1000,signal); box.clear(); await assert.rejects(stop,{code:'AGENT_CANCELLED'});
  const cancel=box.followup('b',1000,signal); controller.abort(); await assert.rejects(cancel,{code:'AGENT_CANCELLED'});
  assert.equal(box.waiting,false);
});

test('ordinary queue defers to real mentions, expires at 20 seconds and cannot satisfy a follow-up lease',async()=>{
  let ms=1000; const box=createAutoInbox({now:()=>ms});
  const normal={senderUid:'a',directed:false,text:'普通文字'};
  const tag={senderUid:'a',directed:true,text:'明确提及'};
  box.offer(normal); box.offer({...normal}); assert.equal(box.offer(tag),true);
  assert.equal(box.stats().overflow,1); assert.equal(box.take(false).input,tag);
  const follow=box.followup('a',1000,new AbortController().signal);
  assert.equal(box.waiting,true); box.offer(normal); assert.equal(box.waiting,true);
  box.offer(tag); assert.equal((await follow).text,'明确提及');
  ms+=20000; assert.deepEqual(box.take(false),{}); assert.equal(box.stats().expired,2);
});

test('ordinary calls cannot exhaust the last direct reply slot when the per-minute ceiling is at least two',()=>{
  let ms=2000; const budget=createV2Budget(()=>ms), policy={...V2_DEFAULT,maxDraftsPerMinute:2};
  budget.reserve('one',policy,true); assert.equal(budget.delayMs('two',policy,true),60000);
  assert.throws(()=>budget.reserve('two',policy,true),{code:'V2_DRAFT_BUDGET'});
  assert.equal(budget.delayMs('two',policy),0); budget.reserve('two',policy);
  assert.throws(()=>budget.reserveContinuation(policy),{code:'V2_DRAFT_BUDGET'});
  ms+=60000; assert.equal(budget.delayMs('two',policy,true),0);
});
