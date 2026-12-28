import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createAuditTrail, auditDay } from '../src/audit-trail.js';

test('audit partitions accounts, archives at Beijing date change and only retains three calendar days', t => {
  const temp = fs.realpathSync(os.tmpdir()), root = fs.mkdtempSync(path.join(temp, 'next-audit-'));
  const a = path.join(root, 'first'), b = path.join(root, 'second');
  let current = Date.parse('2026-12-10T15:59:59Z');
  const trail = createAuditTrail({ location: uid => uid === 'A' ? a : b, locations: () => [a, b],
    operations: ['testConnection', 'web_search', 'saveSearch'], now: () => current, schedule: false });
  t.after(() => {
    trail.close();
    if (path.dirname(root) !== temp || !path.basename(root).startsWith('next-audit-') || fs.realpathSync(root) !== root) throw Error('unsafe test cleanup');
    fs.rmSync(root, { recursive: true, force: true });
  });
  assert.equal(auditDay(current), '2026-12-10');
  trail.record('A', 'testConnection', 'ok', 'NOT_A_SECRET');
  trail.record('B', 'saveSearch', 'ok');
  trail.record('A', 'chat-body>ignored', 'ok', 'sample-key');
  assert.equal(trail.read('A', 0).rows.length, 1);
  assert.equal(trail.read('B', 0).rows[0].operation, 'saveSearch');
  current += 2000; trail.maintain();
  assert.equal(auditDay(current), '2026-12-11');
  assert.equal(fs.readdirSync(path.join(a, 'archive')).length, 1);
  assert.equal(trail.read('A', 1).rows[0].operation, 'testConnection');
  assert.equal(trail.read('A', 3), null);
  trail.record('A', 'web_search', 'failed', 'search_key_rejected');
  current += 2 * 86400000; trail.maintain();
  assert.equal(trail.read('A', 2).rows[0].code, 'search_key_rejected');
  assert.equal(fs.readdirSync(path.join(a, 'archive')).length, 1);
  assert.deepEqual(fs.readdirSync(path.join(b, 'archive')), []);
});

test('full audit segments roll over by account and day, with compatibility for legacy names and retention',t=>{
  const tmp=fs.realpathSync(os.tmpdir()), root=fs.mkdtempSync(path.join(tmp,'next-audit-'));
  let clock=Date.parse('2026-12-11T15:59:40Z'); const a=path.join(root,'a'), b=path.join(root,'b');
  const trail=createAuditTrail({location:uid=>uid==='a'?a:b, locations:()=>[a,b], operations:['testConnection'], now:()=>clock, schedule:false});
  t.after(()=>{trail.close(); if(path.dirname(root)===tmp && path.basename(root).startsWith('next-audit-') && fs.realpathSync(root)===root) fs.rmSync(root,{recursive:true,force:true});});
  trail.record('a','testConnection','ok'); const prior=fs.readdirSync(a)[0];
  fs.truncateSync(path.join(a,prior),256*1024); clock++;
  trail.record('a','testConnection','ok','next'); trail.record('b','testConnection','ok','first');
  const second=prior.replace('.jsonl','-0001.jsonl'); assert.ok(fs.existsSync(path.join(a,second)));
  for(let i=0;i<10;i++) {
    const name=path.join(a,'2026-12-11-ffffffffffffffffffffff'+String(i).padStart(2,'0')+'.jsonl');
    fs.writeFileSync(name,''); fs.utimesSync(name,new Date(0),new Date(0));
  }
  fs.writeFileSync(path.join(a,'2026-12-11-unrelated.jsonl'),'keep');
  assert.equal(trail.read('a',0).rows[0].code,'next'); assert.equal(trail.read('b',0).rows[0].code,'first');
  clock+=30000; trail.maintain(); assert.equal(trail.read('a',1).rows[0].code,'next');
  trail.record('a','testConnection','ok','today'); assert.ok(fs.existsSync(path.join(a,prior.replace('11-','12-'))));
  clock+=2*86400000; trail.maintain(); assert.equal(fs.existsSync(path.join(a,'archive',second)),false);
  assert.equal(trail.read('a',2).failedWrites,0); assert.ok(fs.existsSync(path.join(a,'2026-12-11-unrelated.jsonl')));
});
