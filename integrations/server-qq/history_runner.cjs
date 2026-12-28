'use strict';

// A low-priority reader. Its only output is a history frame. No call into the
// live receive or reply pipeline is possible, including for recent pages.
const delay = ms => new Promise(resolve => {
  const timer = setTimeout(resolve, ms);
  timer.unref?.();
});

function createRunner({ current, reader, exchange, count = () => {}, busy = () => false, pause = delay }) {
  let epoch = 0, running = false, request = null, next = 0, loaded = 0, revisit = 0;
  function reset() {
    epoch++;
    loaded = next = revisit = 0;
    request?.();
    reader.reset();
  }
  async function pulse() {
    if (running || !current() || Date.now() < next || busy()) return;
    const uid = current(), generation = epoch;
    running = true;
    next = Date.now() + 30000;
    const active = () => generation === epoch && current() === uid;
    const call = async (action, fields = {}) => {
      if (!active()) throw Error('offline');
      const data = await new Promise(resolve => {
        request = exchange({kind:'history', action, account:uid, ...fields},
          (ok,result) => resolve(ok && result?.status === 'history' ? result : null));
      });
      request = null;
      if (!data || !active()) throw Error('handoff');
      return data;
    };
    try {
      const control = await call('poll');
      if (!control.enabled) { loaded = 0; return; }
      if (loaded === control.run_id && Date.now() < revisit) return;
      let groups;
      try { groups = await reader.groups(); }
      catch {
        if (active()) await call('unavailable');
        next = Date.now() + 120000;
        return;
      }
      const plan = await call('begin',{groups});
      if (!plan.enabled) return;
      if (!Array.isArray(plan.jobs) || plan.jobs.length > groups.length) throw Error('plan');
      const queue = plan.jobs.map(([i,cursor]) => {
        if (!Number.isSafeInteger(i) || !groups[i] || typeof cursor !== 'string') throw Error('plan');
        return { group:groups[i], before:cursor, recent:[] };
      });
      let failed = false;
      while (active() && queue.length) {
        while (active() && busy()) await pause(2000);
        if (!active()) return;
        const job = queue.shift();
        const head = { group:job.group, before:job.before, run_id:plan.run_id };
        let page;
        try {
          page = await reader.page(job.group, job.before, 50);
          if (!page.done && (job.recent.includes(page.cursor) || page.cursor === job.before))
            throw Error('stalled');
        } catch {
          if (!active()) return;
          await call('error',head);
          failed = true;
          await pause(2500);
          continue;
        }
        const result = await call('page',{...head,...page});
        if (result.stop) { loaded = 0; next = Date.now()+30000; return; }
        count('history_saved');
        if (!page.done && !result.paused) {
          job.recent.push(job.before);
          if (job.recent.length > 8) job.recent.shift();
          job.before = page.cursor;
          queue.push(job);
        }
        if (queue.length) await pause(1400);
      }
      if (active()) {
        loaded = plan.run_id;
        // Recheck membership periodically and retry only failed scopes on error.
        revisit = Date.now() + (failed ? 600000 : 21600000);
      }
    } catch {
      count('history_handoff');
      next = Date.now() + 60000;
    } finally { running = false; }
  }
  return Object.freeze({ pulse, reset });
}

module.exports = { createRunner };
