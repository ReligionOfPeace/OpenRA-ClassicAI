const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const {createHash, webcrypto} = require('node:crypto');
const vm = require('node:vm');

class Element {
  children = [];
  listeners = new Map();
  style = {};
  dataset = {};
  value = '';
  checked = false;
  hidden = false;
  options = [{}];

  append(...nodes) { this.children.push(...nodes); }
  prepend(...nodes) { this.children.unshift(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  querySelectorAll() { return []; }
  attributes = new Map();
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  getAttribute(name) { return this.attributes.get(name) ?? null; }
  removeAttribute(name) { this.attributes.delete(name); }
  getBoundingClientRect() { return { width: 0, height: 0 }; }
  getContext() { return null; }
  focus() { this.focused = true; }
  scrollIntoView(options) { this.scrollRequested = options; }
  addEventListener(event, listener) { this.listeners.set(event, listener); }
  createTHead() { return this.insertRow(); }
  createTBody() { return this.insertRow(); }
  insertRow() {
    const element = new Element();
    this.append(element);
    return element;
  }
  get contents() {
    return [this.textContent, ...this.children.map(child => child.contents)].filter(Boolean).join('\n');
  }
}

function viewer(crypto = webcrypto) {
  const nodes = new Map();
  const frames = new Map();
  let nextFrame = 0;
  function byId(id) {
    if (!nodes.has(id)) nodes.set(id, new Element());
    return nodes.get(id);
  }
  const context = vm.createContext({
    crypto,
    TextDecoder,
    document: {
      getElementById: byId,
      querySelector: selector => byId(selector.slice(1)),
      createElement: () => new Element(),
    },
    window: {
      devicePixelRatio: 1,
      addEventListener() {},
      requestAnimationFrame(callback) {
        const id = nextFrame++;
        frames.set(id, callback);
        return id;
      },
      cancelAnimationFrame(id) { frames.delete(id); },
    },
  });
  const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
  for (const [, script] of html.matchAll(/<script src="([^"]+)"/g))
    vm.runInContext(fs.readFileSync(path.join(__dirname, script), 'utf8'), context, { filename: script });
  return {
    byId,
    focus(element) { context.document.activeElement = element; },
    flushFrames() {
      const callbacks = [...frames.values()];
      frames.clear();
      callbacks.forEach(callback => callback());
      return callbacks.length;
    },
    sample: () => JSON.parse(vm.runInContext('JSON.stringify(samples[0])', context)),
    async load(run, slot = 'a') {
      const input = byId('run-' + slot);
      input.files = [{ name: 'run.json', text: async () => JSON.stringify(run) }];
      await input.listeners.get('change')();
    },
  };
}

test('viewer loads a historical match through the file input', async () => {
  const ui = viewer();
  const run = JSON.parse(fs.readFileSync(path.join(__dirname, 'runs/seed42-interval2.json'), 'utf8'));
  await ui.load(run);
  assert.equal(ui.byId('error').contents, '');
  assert.match(ui.byId('status').contents, /imported/i);
});

test('viewer displays the recorded difficulty and bot style for an individual log', async () => {
  const ui = viewer();
  const run = ui.sample();
  run.setup.difficulty = 'classic-hard';
  run.setup.botType = 'naval';
  await ui.load(run);
  assert.match(ui.byId('comparison').contents, /Classic Hard · Bot naval/);
  await ui.load(ui.sample(), 'b');
  assert.match(ui.byId('status').contents, /Differences in difficulty/);
});

test('viewer identifies an exact objective endpoint and requires recorded opt-in', async () => {
  const ui = viewer();
  const run = ui.sample();
  run.setup.stopAtObjectives = true;
  run.observation.stopReason = 'objectives_resolved';
  await ui.load(run);
  assert.equal(ui.byId('error').contents, '');
  assert.match(ui.byId('comparison').contents, /Objectives resolved/);

  delete run.setup.stopAtObjectives;
  await ui.load(run);
  assert.match(ui.byId('error').contents, /observation metadata is invalid/);
});

test('import rejects events beyond the observation cutoff and retains the previous run', async () => {
  const ui = viewer();
  const run = ui.sample();
  const lastEvent = run.combatTimeline.events.at(-1);
  lastEvent.tick = run.observation.observedThroughTick;
  await ui.load(run);
  assert.equal(ui.byId('error').contents, '');
  ++lastEvent.tick;
  await ui.load(run);
  assert.match(ui.byId('error').contents, /combat or losses trace is invalid/i);
  assert.match(ui.byId('error').contents, /previous run is still shown/i);
});

test('combat import rejects a second loss for one actor', async () => {
  const ui = viewer();
  const run = ui.sample();
  run.combatTimeline.events.push({ ...run.combatTimeline.events.at(-1) });
  await ui.load(run);
  assert.match(ui.byId('error').contents, /combat or losses trace is invalid/i);
});

test('a retreat decision with no issued orders stays visible at the cutoff', async () => {
  const ui = viewer();
  const run = ui.sample();
  run.combatTimeline.events = run.combatTimeline.events.filter(event => event.kind !== 'retreat_order');
  await ui.load(run);
  assert.equal(ui.byId('error').contents, '');
  const slider = ui.byId('combat-time');
  slider.value = slider.max;
  slider.listeners.get('input')();
  assert.match(ui.byId('combat-summaries').children[0].contents, /1 retreat decision · 0 unit orders issued/);
});

test('every bundled match log imports through the file input', async () => {
  const directories = fs.readdirSync(__dirname).filter(name => name.endsWith('-runs') || name === 'runs');
  let count = 0;
  for (const directory of directories) {
    const folder = path.join(__dirname, directory);
    for (const filename of fs.readdirSync(folder).filter(name => name.endsWith('.json'))) {
      const ui = viewer();
      const run = JSON.parse(fs.readFileSync(path.join(folder, filename), 'utf8'));
      await ui.load(run);
      assert.equal(ui.byId('error').contents, '', path.join(directory, filename));
      ++count;
    }
  }
  assert.ok(count > 0, 'Expected bundled match logs');
});

test('jump to shared cutoff excludes combat after the shorter run ends', async () => {
  const ui = viewer();
  const longer = ui.sample();
  longer.observation.observedThroughTick = 2600;
  longer.combatTimeline.events.at(-1).tick = 2550;
  await ui.load(ui.sample(), 'a');
  await ui.load(longer, 'b');
  assert.equal(ui.byId('error').contents, '');
  const button = ui.byId('combat-shared-window');
  assert.equal(button.disabled, false);
  assert.match(ui.byId('combat-shared-note').contents, /28\.00 s.*set by Run A/);
  button.listeners.get('click')();
  assert.equal(ui.byId('combat-time').value, '28.00');
  const [shortRun, longRun] = ui.byId('combat-summaries').children;
  assert.match(shortRun.contents, /1 tracked loss /);
  assert.match(longRun.contents, /0 tracked losses /);
});

test('jump to shared cutoff is disabled when one run has no opening trace', async () => {
  const ui = viewer();
  const run = ui.sample();
  delete run.combatTimeline;
  await ui.load(run, 'b');
  assert.equal(ui.byId('error').contents, '');
  assert.equal(ui.byId('combat-shared-window').disabled, true);
  assert.match(ui.byId('combat-shared-note').contents, /needs a combat trace and first attack order in both runs/);
});

test('shared cutoff identifies a tie and updates when a run is replaced', async () => {
  const ui = viewer();
  const run = ui.sample();
  await ui.load(run, 'a');
  await ui.load(run, 'b');
  const note = ui.byId('combat-shared-note');
  assert.match(note.contents, /28\.00 s.*set by both runs/);

  delete run.economy;
  run.observation.observedThroughTick -= 100;
  await ui.load(run, 'b');
  assert.equal(ui.byId('error').contents, '');
  assert.match(note.contents, /24\.00 s.*set by Run B/);
  ui.byId('combat-shared-window').listeners.get('click')();
  assert.equal(ui.byId('combat-time').value, '24.00');
});

test('stock Blitz cutoff matches the shorter recorded follow-up', async () => {
  const ui = viewer();
  const runs = [2, 4].map(interval => JSON.parse(fs.readFileSync(
    path.join(__dirname, 'combat-runs', 'blitz-seed42-interval' + interval + '.json'), 'utf8')));
  await ui.load(runs[0], 'a');
  await ui.load(runs[1], 'b');
  assert.equal(ui.byId('error').contents, '');

  const [a, b] = runs.map(run => {
    const opening = run.events.find(event => event.type === 'attack_order');
    return (run.observation.observedThroughTick - opening.tick) * run.setup.timestepMs;
  });
  const shared = (Math.min(a, b) / 1000).toFixed(2);
  assert.ok(ui.byId('combat-shared-note').contents.includes(shared + ' s'));
  ui.byId('combat-shared-window').listeners.get('click')();
  assert.equal(ui.byId('combat-position').value, shared);
});

test('shared cutoff uses the exact observation tick before rounding its display', async () => {
  const ui = viewer();
  const short = ui.sample();
  const long = ui.sample();
  short.setup.timestepMs = long.setup.timestepMs = 3;
  short.observation.observedThroughTick = 2501;
  long.observation.observedThroughTick = 2600;
  short.combatTimeline.events.at(-1).tick = 2501;
  long.combatTimeline.events.at(-1).tick = 2502;
  await ui.load(short, 'a');
  await ui.load(long, 'b');
  assert.equal(ui.byId('error').contents, '');

  ui.byId('combat-shared-window').listeners.get('click')();
  assert.equal(ui.byId('combat-position').value, '2.10');
  assert.match(ui.byId('combat-shared-note').contents, /Shared cutoff: 2\.103 s/);
  assert.equal(ui.byId('combat-time').getAttribute('aria-valuetext'), '2.103 s after first attack order');
  const [shortRun, longRun] = ui.byId('combat-summaries').children;
  assert.match(shortRun.contents, /1 tracked loss /);
  assert.match(longRun.contents, /0 tracked losses /);

  const slider = ui.byId('combat-time');
  slider.value = '2.11';
  slider.listeners.get('input')();
  assert.match(ui.byId('combat-summaries').children[1].contents, /1 tracked loss /);
});

test('production comparison uses the exact shared endpoint and preserves the longer trace', async () => {
  const ui = viewer();
  const short = ui.sample();
  const long = ui.sample();
  short.setup.timestepMs = long.setup.timestepMs = 3;
  short.observation.observedThroughTick = short.observation.tickLimit = 2501;
  short.economy.samples.push({...short.economy.samples.at(-1), tick: 2501});
  long.observation.observedThroughTick = long.observation.tickLimit = 2600;
  long.setup.botTickInterval = 4;
  long.economy.jobs.push({ id: 5, queue: 'Building', item: 'late', name: 'Long-only production',
    isBuilding: true, queuedAt: 2502, cost: 100, cashPaid: 0, orePaid: 0,
    cashRefunded: 0, oreRefunded: 0, payments: [], fundingWaits: [], pauses: [] });

  await ui.load(short, 'a');
  assert.equal(ui.byId('economy-shared').hidden, true);
  await ui.load(long, 'b');
  assert.equal(ui.byId('error').contents, '');
  assert.equal(ui.byId('economy-shared').hidden, false);
  assert.match(ui.byId('economy-shared-note').contents, /7\.503 s match time.*Run A/);
  const difference = ui.byId('economy-difference');
  const filter = ui.byId('different-choices');
  assert.equal(difference.hidden, true);
  assert.equal(filter.disabled, true);
  assert.match(ui.byId('production-comparison').contents, /Long-only production/);
  assert.match(ui.byId('economy-balances').children[0].contents, /Observation ended at 7\.503 s/);

  ui.byId('economy-shared-jump').listeners.get('click')();
  assert.equal(ui.byId('economy-position').value, '7.51');
  assert.equal(difference.hidden, false);
  assert.match(difference.contents, /0 queued.*0 completed/);
  assert.match(ui.byId('economy-balances').children[0].contents, /funds sampled at 7\.503 s/);
  assert.equal(filter.disabled, false);
  assert.doesNotMatch(ui.byId('production-comparison').contents, /Long-only production/);

  const cursor = ui.byId('economy-time');
  for (const time of ['7.70', '7.53', '7.52']) {
    cursor.value = time;
    cursor.listeners.get('input')();
  }
  assert.equal(ui.flushFrames(), 1);
  assert.equal(ui.byId('economy-position').value, '7.52');
  assert.equal(difference.hidden, true);
  assert.equal(filter.disabled, true);
  assert.match(ui.byId('production-comparison').contents, /Long-only production/);

  cursor.value = '7.70';
  cursor.listeners.get('input')();
  ui.byId('economy-shared-jump').listeners.get('click')();
  assert.equal(ui.flushFrames(), 0);
  assert.equal(ui.byId('economy-position').value, '7.51');
  assert.equal(difference.hidden, false);
});

test('production comparison labels historical coverage and hides the cutoff when either trace is absent', async () => {
  const ui = viewer();
  const a = ui.sample();
  const b = ui.sample();
  delete a.observation;
  await ui.load(a, 'a');
  await ui.load(b, 'b');
  assert.match(ui.byId('economy-shared-note').contents, /Provisional shared production cutoff/);
  assert.match(ui.byId('economy-shared-jump').contents, /Jump to provisional production cutoff/);
  delete b.economy;
  await ui.load(b, 'b');
  assert.equal(ui.byId('economy-shared').hidden, true);
  assert.equal(ui.byId('economy-difference').hidden, true);
});

function matrixFile(relativePath, content) {
  return {
    name: relativePath.split('/').at(-1),
    webkitRelativePath: 'matrix-test/' + relativePath,
    text: async () => JSON.stringify(content),
    arrayBuffer: async () => new TextEncoder().encode(JSON.stringify(content)).buffer,
  };
}

test('matrix picker loads completed pairs and excludes unavailable entries', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const selector = ui.byId('matrix-pair');
  const run = ui.sample();
  run.setup.timestepMs = 40;
  const records = ['p/a.json', 'p/b.json'].map((log, index) => ({
    log, interval: index === 0 ? 2 : 4, observation: run.observation,
    firstAttackTick: 1800, firstAttackMs: 72000,
  }));
  const summary = {
    version: 1,
    pairs: [
      {status: 'running', map: 'warwind.oramap', seed: 41},
      {status: 'completed', map: 'warwind.oramap', seed: 42, commonFollowUpMs: 28000, runs: records},
      {status: 'completed', map: 'warwind.oramap', seed: 43, runs: [{log: 'q/a.json'}, {log: 'q/b.json'}]},
    ],
  };
  folder.files = [
    matrixFile('summary.json', summary),
    matrixFile('p/a.json', run),
    matrixFile('p/b.json', {...run, label: 'Matrix Run B', setup: {...run.setup, botTickInterval: 4}}),
    matrixFile('q/a.json', run),
  ];
  await folder.listeners.get('change')();
  assert.equal(ui.byId('matrix-picker').hidden, false);
  assert.equal(selector.children.length, 2);
  assert.match(selector.contents, /warwind · seed 42 · 28\.00 s shared cutoff/);

  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('status').contents, /Two imported runs/);
  assert.match(ui.byId('comparison').contents, /Matrix Run B/);
  assert.equal(ui.byId('matrix-status').contents, 'Loaded a.json and b.json.');
  const currentButton = ui.byId('matrix-rows').children[1].children[2].children.at(-1);
  const back = ui.byId('combat-matrix-return');
  back.listeners.get('click')();
  assert.equal(currentButton.focused, true);
  assert.equal(ui.byId('matrix-overview').open, true);

  summary.pairs[1].commonFollowUpMs += 20;
  await folder.listeners.get('change')();
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /The shared cutoff differs from the matrix summary/);
  assert.match(ui.byId('comparison').contents, /Matrix Run B/);

  summary.pairs[1].commonFollowUpMs -= 20;
  summary.difficulty = 'classic-hard';
  await folder.listeners.get('change')();
  assert.match(ui.byId('matrix-context').contents, /Classic Hard/);
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /Classic difficulty differs from the matrix summary/);
  assert.match(ui.byId('comparison').contents, /Matrix Run B/);

  summary.difficulty = null;
  await folder.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /Invalid Classic difficulty/);

  delete summary.difficulty;
  summary.bot = 'turtle';
  await folder.listeners.get('change')();
  assert.match(ui.byId('matrix-context').contents, /Recorded bot turtle/);
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /recorded bot profile differs from the matrix summary/);
  assert.match(ui.byId('comparison').contents, /Matrix Run B/);

  delete summary.bot;
  summary.stopAtObjectives = true;
  await folder.listeners.get('change')();
  assert.match(ui.byId('matrix-context').contents, /Stop at objectives/);
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /objective-stopping setting differs from the matrix summary/);
  assert.match(ui.byId('comparison').contents, /Matrix Run B/);
});

test('matrix imports verify the opponent, intervals, random stream, and tick limit', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const selector = ui.byId('matrix-pair');
  const a = ui.sample();
  Object.assign(a.setup, {timestepMs: 40, opponent: 'normal/russia/2', botRandomSeed: -43});
  const b = {...a, label: 'Matched controls B', setup: {...a.setup, botTickInterval: 4}};
  const runs = [a, b].map((run, index) => ({
    log: index === 0 ? 'a.json' : 'b.json',
    interval: run.setup.botTickInterval,
    observation: run.observation,
    firstAttackTick: 1800,
    firstAttackMs: 72000,
  }));
  const pair = {status: 'completed', map: 'warwind.oramap', seed: 42, commonFollowUpMs: 28000, runs};
  const summary = {version: 1, pairs: [pair], opponent: 'normal', intervals: [2, 4],
    isolatedBotRandom: true, maxTicks: 2500};

  async function open(overrides = {}) {
    folder.files = [matrixFile('summary.json', {...summary, ...overrides}), matrixFile('a.json', a), matrixFile('b.json', b)];
    await folder.listeners.get('change')();
    selector.value = '0';
    await selector.listeners.get('change')();
    return ui.byId('matrix-status').contents;
  }

  assert.match(await open(), /Loaded a.json and b.json/);
  for (const [overrides, error] of [
    [{opponent: 'turtle'}, /opponent differs/],
    [{intervals: [4, 2]}, /pair intervals differ/],
    [{isolatedBotRandom: false}, /bot random stream differs/],
    [{maxTicks: 2600}, /simulation tick limit differs/],
  ]) {
    assert.match(await open(overrides), error);
    assert.match(ui.byId('comparison').contents, /Matched controls B/);
  }

  b.label = 'Mismatched lobby settings B';
  b.setup.lobbyOptions = {gamespeed: 'normal'};
  assert.match(await open(), /different recorded controls: lobby option gamespeed/);
  assert.match(ui.byId('comparison').contents, /Matched controls B/);
});

test('an incomplete matrix pair opens both logs with a provisional cutoff', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const selector = ui.byId('matrix-pair');
  const a = ui.sample();
  const b = ui.sample();
  a.setup.timestepMs = b.setup.timestepMs = 40;
  b.setup.botTickInterval = 4;
  b.observation.stopReason = 'wall_timeout';
  b.observation.exact = false;
  const runs = [a, b].map((run, index) => ({
    log: index === 0 ? 'a.json' : 'b.json',
    interval: run.setup.botTickInterval,
    observation: run.observation,
    firstAttackTick: 1800,
    firstAttackMs: 72000,
  }));
  const entry = {status: 'incomplete', map: 'warwind.oramap', seed: 42, commonFollowUpMs: 28000, commonProductionMs: 100000, runs};
  folder.files = [
    matrixFile('summary.json', {version: 1, pairs: [entry]}),
    matrixFile('a.json', a),
    matrixFile('b.json', b),
  ];
  await folder.listeners.get('change')();
  assert.match(selector.contents, /Incomplete · 28\.00 s provisional cutoff/);
  assert.match(ui.byId('matrix-rows').contents, /4 ticks · Wall-clock timeout · checkpoint 2,500/);
  assert.equal(ui.byId('matrix-rows').children[0].children.at(-1).contents, '100.00 s (provisional)');
  const cells = ui.byId('matrix-rows').children[0].children;
  await cells.at(-2).children[0].listeners.get('click')();
  assert.match(ui.byId('matrix-status').contents, /Incomplete pair.*Loaded a.json and b.json/);
  const jump = ui.byId('combat-shared-window');
  assert.equal(jump.contents, 'Jump to provisional cutoff');
  assert.match(ui.byId('combat-shared-note').contents, /Provisional shared cutoff: 28\.00 s/);
  assert.equal(ui.byId('combat-time').value, '28.00');
  assert.equal(ui.byId('combat-title').focused, true);

  const clock = ui.byId('combat-clock');
  clock.value = 'match';
  clock.listeners.get('change')();
  assert.equal(jump.disabled, true);
  await cells.at(-2).children[0].listeners.get('click')();
  assert.equal(clock.value, 'elapsed');
  assert.equal(ui.byId('combat-time').value, '28.00');

  await cells.at(-1).children[0].listeners.get('click')();
  assert.equal(ui.byId('economy-position').value, '100.00');
  assert.equal(ui.byId('economy-title').focused, true);
  const back = ui.byId('economy-matrix-return');
  assert.equal(back.hidden, false);
  back.listeners.get('click')();
  assert.equal(cells.at(-1).children[0].focused, true);
  assert.equal(ui.byId('matrix-overview').open, true);

  entry.commonProductionMs = 100020;
  await folder.listeners.get('change')();
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /shared production cutoff differs from the matrix summary/);
  assert.equal(ui.byId('combat-time').value, '28.00');

  entry.commonProductionMs = 100000;
  entry.status = 'completed';
  await folder.listeners.get('change')();
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /completed pair needs exact observation endpoints/);
  assert.equal(jump.contents, 'Jump to provisional cutoff');

  b.observation.exact = true;
  await folder.listeners.get('change')();
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /pair status differs from the recorded stop reasons/);

  entry.status = 'incomplete';
  b.observation.stopReason = 'tick_limit';
  b.observation.exact = false;
  await folder.listeners.get('change')();
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /planned stop needs an exact observation endpoint/);

  b.observation.exact = true;
  b.observation.stopReason = a.observation.stopReason;
  await ui.load(b, 'b');
  assert.equal(jump.contents, 'Jump to shared cutoff');
});

test('the first attempt is selectable during a retry and opens beside the final result', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const selector = ui.byId('matrix-pair');
  const a = ui.sample();
  a.setup.timestepMs = 40;
  const b = {...a, setup: {...a.setup, botTickInterval: 4}};
  const partial = {...b, observation: {...b.observation, stopReason: 'wall_timeout', exact: false}};
  const record = (log, run) => ({
    log, interval: run.setup.botTickInterval, observation: run.observation,
    firstAttackTick: 1800, firstAttackMs: 72000,
  });
  const firstAttempt = {
    status: 'incomplete', commonFollowUpMs: 28000,
    runs: [record('first/a.json', a), record('first/b.json', partial)],
  };
  const entry = {status: 'running', map: 'warwind.oramap', seed: 42, firstAttempt};
  folder.files = [
    matrixFile('summary.json', {version: 1, pairs: [entry]}),
    matrixFile('first/a.json', a),
    matrixFile('first/b.json', partial),
  ];
  await folder.listeners.get('change')();
  assert.equal(selector.children.length, 2);
  assert.match(selector.contents, /First attempt · Incomplete · 28\.00 s provisional cutoff/);
  const firstButton = ui.byId('matrix-rows').children[0].children[2].children.at(-1);
  assert.equal(firstButton.contents, 'Open pair');
  assert.match(firstButton.getAttribute('aria-label'), /First attempt/);
  assert.equal(ui.byId('matrix-rows').children[1].children[2].children.length, 0);
  await firstButton.listeners.get('click')();
  assert.equal(selector.value, '0');
  assert.equal(firstButton.getAttribute('aria-current'), 'true');
  assert.match(ui.byId('matrix-status').contents, /First attempt.*Incomplete pair/);

  entry.status = 'completed';
  entry.commonFollowUpMs = 28000;
  entry.runs = [record('retry/a.json', a), record('retry/b.json', b)];
  folder.files.push(matrixFile('retry/a.json', a), matrixFile('retry/b.json', b));
  await folder.listeners.get('change')();
  assert.equal(selector.children.length, 3);
  const rows = ui.byId('matrix-rows');
  const archived = rows.children[0].children[2].children.at(-1);
  const retry = rows.children[1].children[2].children.at(-1);
  await archived.listeners.get('click')();
  selector.value = '1';
  await selector.listeners.get('change')();
  assert.equal(retry.getAttribute('aria-current'), 'true');
  assert.equal(archived.getAttribute('aria-current'), null);
  assert.match(ui.byId('matrix-status').contents, /Retry.*Loaded/);
  assert.equal(ui.byId('combat-shared-window').contents, 'Jump to shared cutoff');

  entry.sourceAttempt = entry.firstAttempt;
  delete entry.firstAttempt;
  await folder.listeners.get('change')();
  assert.equal(selector.children.length, 3);
  assert.match(selector.contents, /Source attempt · Incomplete · 28\.00 s provisional cutoff/);
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /Source attempt.*Incomplete pair/);
});

test('a timeout before the first checkpoint retains a diagnostic and announces its recovered pair', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const selector = ui.byId('matrix-pair');
  const rows = () => ui.byId('matrix-rows').children;
  const firstAttempt = {status: 'failed', error: 'The 2-tick run timed out before writing a checkpoint.'};
  const pending = {map: 'blitz.oramap', seed: 42, status: 'running', firstAttempt};
  const a = ui.sample();
  a.setup.timestepMs = 40;
  const b = {...a, setup: {...a.setup, botTickInterval: 4}};
  const record = (log, run) => ({
    log, interval: run.setup.botTickInterval, observation: run.observation,
    firstAttackTick: 1800, firstAttackMs: 72000,
    sha256: createHash('sha256').update(JSON.stringify(run)).digest('hex'),
  });
  const recorded = {...pending, status: 'completed', runs: [record('a.json', a), record('b.json', b)],
    commonFollowUpMs: 28000, commonProductionMs: 100000};

  async function refresh(entry, files = [], source = {}) {
    folder.files = [matrixFile('summary.json', {version: 1, pairs: [entry], ...source}), ...files];
    await folder.listeners.get('change')();
  }

  await refresh(pending);
  assert.equal(rows().length, 2);
  assert.match(rows()[0].children[0].contents, /First attempt/);
  assert.match(rows()[0].children[2].contents, /timed out before writing a checkpoint/);
  assert.equal(rows()[0].children.at(-1).children.length, 0);
  assert.match(rows()[1].children[0].contents, /Retry/);
  assert.equal(selector.children.length, 1);

  await refresh({...pending, status: 'failed', error: 'Retry failed. The 4-tick run timed out.'});
  assert.match(rows()[1].children[2].contents, /Retry failed/);
  assert.equal(selector.children.length, 1);

  await refresh(recorded, [matrixFile('a.json', a), matrixFile('b.json', b)]);
  assert.equal(rows().length, 2);
  assert.equal(selector.children.length, 2);
  assert.match(selector.contents, /Retry/);
  assert.equal(ui.byId('matrix-updates').contents, '1 new recorded pair available.');
  const cutoff = rows()[1].children.at(-1).children[0];
  await cutoff.listeners.get('click')();
  assert.match(ui.byId('matrix-status').contents, /Retry.*Log checksums verified/);
  assert.equal(ui.byId('economy-position').value, '100.00');

  const resumed = {...recorded};
  delete resumed.firstAttempt;
  await refresh(resumed, [matrixFile('a.json', a), matrixFile('b.json', b)],
    {retryOfSha256: 'b'.repeat(64)});
  assert.equal(rows().length, 1);
  assert.match(rows()[0].children[0].contents, /Retry/);
  assert.match(ui.byId('matrix-status').contents, /Retry.*Log checksums verified/);

  resumed.priorFailures = [firstAttempt.error, null, 'Retry failed before writing a checkpoint.'];
  await refresh(resumed, [matrixFile('a.json', a), matrixFile('b.json', b)],
    {retryOfSha256: 'c'.repeat(64)});
  assert.equal(rows().length, 3);
  for (const [index, message] of [[0, firstAttempt.error], [1, resumed.priorFailures[2]]]) {
    assert.match(rows()[index].children[0].contents, new RegExp('Prior failure ' + (index + 1)));
    assert.equal(rows()[index].children.at(-1).children.length, 0);
    assert.ok(rows()[index].children[2].contents.includes(message));
  }
  assert.match(rows()[2].children[0].contents, /Retry/);
  assert.equal(selector.children.length, 2);
  assert.match(ui.byId('matrix-status').contents, /Retry.*Log checksums verified/);
});

test('related batches announce newly recorded pairs without a selection', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const updates = ui.byId('matrix-updates');
  const showUpdates = ui.byId('matrix-show-updates');
  const filter = ui.byId('matrix-new-only');
  const filterLabel = ui.byId('matrix-new-filter');
  const a = ui.sample();
  const b = {...a, setup: {...a.setup, botTickInterval: 4}};
  const record = (log, run) => ({
    log, interval: run.setup.botTickInterval, observation: run.observation,
    sha256: createHash('sha256').update(JSON.stringify(run)).digest('hex'),
  });
  const pending = {status: 'running', map: 'blitz.oramap', seed: 42};
  const recorded = {...pending, status: 'completed', runs: [record('a.json', a), record('b.json', b)]};
  const logs = [matrixFile('a.json', a), matrixFile('b.json', b)];
  async function refresh(entry, files = [], controls = {}) {
    folder.files = [matrixFile('summary.json', {version: 1, pairs: [].concat(entry), ...controls}), ...files];
    await folder.listeners.get('change')();
  }

  const newRows = () => ui.byId('matrix-rows').children.filter(row =>
    row.children[0].contents.includes('New recording'));

  await refresh(pending);
  assert.equal(newRows().length, 0);
  assert.equal(updates.contents, '');
  assert.equal(showUpdates.hidden, true);
  assert.equal(filterLabel.hidden, true);
  await refresh(recorded, logs);
  assert.equal(updates.contents, '1 new recorded pair available.');
  assert.equal(showUpdates.hidden, false);
  assert.equal(filterLabel.hidden, true);
  assert.equal(ui.byId('matrix-pair').value, '');
  assert.equal(ui.byId('matrix-status').contents, '1 recorded pair available.');
  await refresh(recorded, logs);
  assert.equal(updates.contents, '1 new recorded pair available.');
  assert.equal(newRows().length, 1);
  const newPairOpen = newRows()[0].children[2].children.at(-1);
  assert.equal(newPairOpen.getAttribute('aria-description'), 'New recording');
  ui.byId('matrix-overview').open = false;
  showUpdates.listeners.get('click')();
  assert.equal(ui.byId('matrix-overview').open, true);
  assert.equal(newPairOpen.focused, true);
  assert.equal(ui.byId('matrix-pair').value, '');

  folder.files = [matrixFile('unrelated.json', {})];
  await folder.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /previous batch is still available/);
  assert.equal(updates.contents, '1 new recorded pair available.');

  assert.equal(newRows().length, 1);
  await refresh({...recorded, map: 'warwind.oramap'}, logs);
  assert.equal(newRows().length, 0);
  assert.equal(updates.contents, '');
  assert.equal(showUpdates.hidden, true);
  await refresh(pending);
  await refresh(recorded, logs, {difficulty: 'classic-hard'});
  assert.equal(updates.contents, '');

  const firstBatch = {batchId: 'a'.repeat(32)};
  const secondBatch = {batchId: 'b'.repeat(32)};
  await refresh(pending, [], firstBatch);
  await refresh(recorded, logs, secondBatch);
  assert.equal(updates.contents, '');
  await refresh(pending, [], firstBatch);
  await refresh(recorded, logs.slice(0, 1), firstBatch);
  assert.equal(updates.contents, '');
  await refresh(recorded, logs, firstBatch);
  assert.equal(updates.contents, '1 new recorded pair available.');
  await refresh(recorded, logs, {batchId: null});
  assert.match(ui.byId('matrix-status').contents, /Invalid batch identifier/);
  assert.equal(updates.contents, '1 new recorded pair available.');

  const sibling = {...pending, seed: 43};
  const siblingRuns = [a, b].map(run => ({...run, setup: {...run.setup, seed: sibling.seed}}));
  const siblingRecords = siblingRuns.map((run, index) => record('sibling-' + index + '.json', run));
  const siblingFiles = siblingRecords.map(({log}, index) => matrixFile(log, siblingRuns[index]));
  const siblingPair = {...sibling, status: 'completed', runs: siblingRecords};
  await refresh([pending, sibling], [], secondBatch);
  await refresh([recorded, siblingPair], [...logs, ...siblingFiles], secondBatch);
  assert.equal(updates.contents, '2 new recorded pairs available.');
  assert.deepEqual(newRows().map(row => row.children[1].textContent), [42, 43]);
  assert.equal(showUpdates.contents, 'Go to first new pair');
  await refresh([pending, siblingPair], siblingFiles, secondBatch);
  assert.equal(updates.contents, '1 new recorded pair available.');
  assert.equal(showUpdates.contents, 'Go to new pair');
  assert.deepEqual(newRows().map(row => row.children[1].textContent), [43]);
  assert.equal(filterLabel.hidden, false);
  filter.checked = true;
  filter.listeners.get('change')();
  assert.deepEqual(ui.byId('matrix-rows').children.map(row => row.hidden), [true, false]);
  const siblingOpen = newRows()[0].children[2].children.at(-1);
  showUpdates.listeners.get('click')();
  assert.equal(siblingOpen.focused, true);
  assert.equal(ui.byId('matrix-pair').value, '');
  await refresh([recorded, siblingPair], [...logs, ...siblingFiles], secondBatch);
  assert.equal(updates.contents, '1 new recorded pair available.');
  assert.deepEqual(newRows().map(row => row.children[1].textContent), [43]);

  assert.deepEqual(ui.byId('matrix-rows').children.map(row => row.hidden), [true, false]);
  await refresh(siblingPair, siblingFiles, secondBatch);
  assert.equal(filterLabel.hidden, true);
  assert.equal(filter.checked, true);
  assert.equal(ui.byId('matrix-rows').children[0].hidden, false);
  await refresh([recorded, siblingPair], [...logs, ...siblingFiles], secondBatch);
  assert.equal(filterLabel.hidden, false);
  assert.deepEqual(ui.byId('matrix-rows').children.map(row => row.hidden), [true, false]);

  // The manifest still declares the new recording when folder sync temporarily omits a log.
  await refresh([recorded, siblingPair], [...logs, siblingFiles[0]], secondBatch);
  assert.equal(updates.contents, '');
  assert.equal(newRows().length, 0);
  assert.equal(filterLabel.hidden, true);
  assert.equal(filter.checked, true);
  assert.deepEqual(ui.byId('matrix-rows').children.map(row => row.hidden), [false, false]);

  await refresh([recorded, siblingPair], [...logs, ...siblingFiles], secondBatch);
  assert.equal(updates.contents, '1 new recorded pair available.');
  assert.deepEqual(newRows().map(row => row.children[1].textContent), [43]);
  assert.equal(filter.checked, true);
  assert.deepEqual(ui.byId('matrix-rows').children.map(row => row.hidden), [true, false]);

  // A legacy folder can have no accessible recording while its only new pair is syncing.
  const otherRequest = {...sibling, map: 'ore-gardens.oramap'};
  await refresh([pending, otherRequest]);
  await refresh([recorded, otherRequest], logs);
  filter.checked = true;
  filter.listeners.get('change')();
  await refresh([recorded, otherRequest], logs.slice(0, 1));
  assert.equal(filter.checked, true);
  assert.equal(filterLabel.hidden, true);
  await refresh([recorded, otherRequest], []);
  assert.equal(filter.checked, true);
  await refresh([recorded, otherRequest], logs);
  assert.deepEqual(newRows().map(row => row.children[1].textContent), [42]);
  assert.equal(filter.checked, true);
  assert.deepEqual(ui.byId('matrix-rows').children.map(row => row.hidden), [false, true]);

  const aliasBatch = {batchId: 'c'.repeat(32)};

  const archive = {status: 'incomplete', runs: recorded.runs};
  await refresh(pending, [], aliasBatch);
  assert.equal(filterLabel.hidden, true);
  assert.equal(filter.checked, false);
  assert.equal(ui.byId('matrix-rows').children[0].hidden, false);
  await refresh({...pending, sourceAttempt: archive, firstAttempt: archive}, logs, aliasBatch);
  assert.equal(updates.contents, '1 new recorded pair available.');
  assert.equal(newRows().length, 1);
  assert.match(newRows()[0].children[0].contents, /Source attempt/);
  showUpdates.listeners.get('click')();
  assert.equal(newRows()[0].children[2].children.at(-1).focused, true);
});

test('refreshing a live retry keeps the verified attempt and its current clock', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const selector = ui.byId('matrix-pair');
  const a = ui.sample();
  a.setup.timestepMs = 40;
  const b = {...a, setup: {...a.setup, botTickInterval: 4}};
  const timeout = {...b, observation: {...b.observation, stopReason: 'wall_timeout', exact: false}};
  const record = (log, run) => ({
    log, interval: run.setup.botTickInterval, observation: run.observation,
    firstAttackTick: 1800, firstAttackMs: 72000,
    sha256: createHash('sha256').update(JSON.stringify(run)).digest('hex'),
  });
  const archived = {status: 'incomplete', commonFollowUpMs: 28000,
    runs: [record('archive/a.json', a), record('archive/b.json', timeout)]};
  const entry = {status: 'running', map: 'blitz.oramap', seed: 42, firstAttempt: archived};
  const summary = {version: 1, pairs: [entry]};
  const archiveFiles = [matrixFile('archive/a.json', a), matrixFile('archive/b.json', timeout)];
  folder.files = [matrixFile('summary.json', summary), ...archiveFiles];
  await folder.listeners.get('change')();
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /First attempt.*Log checksums verified/);
  const rows = ui.byId('matrix-rows');
  const originalCutoff = rows.children[0].children.at(-2).children[0];
  await originalCutoff.listeners.get('click')();
  const combat = ui.byId('combat-time');
  combat.value = '5.00';
  combat.listeners.get('input')();
  const production = ui.byId('economy-time');
  production.value = '42.00';
  production.listeners.get('input')();
  ui.flushFrames();

  delete entry.firstAttempt;
  entry.sourceAttempt = archived;
  Object.assign(entry, {status: 'completed', commonFollowUpMs: 28000, runs: [
    record('final/a.json', a), record('final/b.json', b),
  ]});
  folder.files = [matrixFile('summary.json', summary), ...archiveFiles,
    matrixFile('final/a.json', a), matrixFile('final/b.json', b)];
  await folder.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /Source attempt.*Log checksums verified/);
  assert.equal(ui.byId('matrix-updates').contents, '1 new recorded pair available.');
  assert.equal(selector.value, '0');
  assert.equal(combat.value, '5.00');
  assert.match(selector.contents, /Retry/);
  assert.equal(rows.children[0].children[2].children.at(-1).getAttribute('aria-current'), 'true');
  const restoredCutoff = rows.children[0].children.at(-2).children[0];
  const filter = ui.byId('matrix-new-only');
  filter.checked = true;
  filter.listeners.get('change')();
  assert.equal(rows.children[0].hidden, true);
  assert.equal(selector.value, '0');
  ui.byId('combat-matrix-return').listeners.get('click')();
  assert.equal(filter.checked, false);
  assert.equal(rows.children[0].hidden, false);
  assert.notEqual(restoredCutoff, originalCutoff);
  assert.equal(restoredCutoff.focused, true);

  const currentFiles = folder.files;
  folder.files = currentFiles.filter(file => !file.webkitRelativePath.endsWith('/archive/b.json'));
  await folder.listeners.get('change')();
  assert.equal(selector.value, '');
  assert.match(ui.byId('matrix-status').contents, /previous comparison is still shown/);
  assert.equal(combat.value, '5.00');
  assert.equal(ui.byId('economy-position').value, '42.00');
  folder.files = currentFiles;
  await folder.listeners.get('change')();
  assert.equal(selector.value, '0');
  assert.match(ui.byId('matrix-status').contents, /Source attempt.*Log checksums verified/);
  assert.equal(combat.value, '5.00');
  assert.equal(ui.byId('economy-position').value, '42.00');
  const returnedCutoff = rows.children[0].children.at(-2).children[0];
  ui.byId('combat-matrix-return').listeners.get('click')();
  assert.equal(returnedCutoff.focused, true);

  const currentRow = ui.byId('matrix-rows').children[0];
  folder.files = [];
  await folder.listeners.get('change')();
  assert.equal(ui.byId('matrix-rows').children[0], currentRow);
  assert.equal(selector.value, '0');
  assert.match(ui.byId('matrix-status').contents, /Log checksums verified/);

  let finishManifest;
  folder.files = [{...currentFiles[0], text: () => new Promise(resolve => { finishManifest = resolve; })}];
  const stale = folder.listeners.get('change')();
  folder.files = [matrixFile('unrelated.json', {})];
  await folder.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /contains summary.json.*previous batch/);
  finishManifest(JSON.stringify({version: 1, pairs: []}));
  await stale;
  assert.equal(ui.byId('matrix-rows').children[0], currentRow);
  assert.equal(selector.value, '0');
  assert.equal(combat.value, '5.00');
  assert.equal(ui.byId('combat-matrix-return').hidden, false);

  folder.files = currentFiles;
  const updatedB = {...timeout, label: 'Changed file'};
  folder.files[2] = matrixFile('archive/b.json', updatedB);
  await folder.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /SHA-256 checksum differs/);
  assert.equal(selector.value, '');
  assert.equal(combat.value, '5.00');
  const back = ui.byId('combat-matrix-return');
  assert.equal(back.hidden, false);
  ui.byId('matrix-overview').open = false;
  back.listeners.get('click')();
  assert.equal(ui.byId('matrix-overview').open, true);
  assert.equal(ui.byId('matrix-summary').focused, true);

  const repaired = matrixFile('archive/b.json', timeout);
  const files = [currentFiles[0], currentFiles[1], repaired, ...currentFiles.slice(3)];
  let startRead;
  let finishRead;
  const reading = new Promise(resolve => { startRead = resolve; });
  folder.files = [...files];
  folder.files[2] = {...repaired, arrayBuffer: () => {
    startRead();
    return new Promise(resolve => { finishRead = resolve; });
  }};
  const slow = folder.listeners.get('change')();
  await reading;

  folder.files = files;
  await folder.listeners.get('change')();
  finishRead(await repaired.arrayBuffer());
  await slow;
  assert.match(ui.byId('matrix-status').contents, /Source attempt.*Log checksums verified/);
  assert.equal(ui.byId('matrix-updates').contents, '1 new recorded pair available.');
  assert.equal(selector.value, '0');
  assert.equal(combat.value, '5.00');
  assert.equal(ui.byId('economy-position').value, '42.00');
  const repairedCutoff = rows.children[0].children.at(-2).children[0];
  ui.byId('combat-matrix-return').listeners.get('click')();
  assert.equal(repairedCutoff.focused, true);

  let markReading;
  let resumeRead;
  const rechecking = new Promise(resolve => { markReading = resolve; });
  folder.files = [...files];
  folder.files[2] = {...repaired, arrayBuffer: () => {
    markReading();
    return new Promise(resolve => { resumeRead = resolve; });
  }};
  const recheck = folder.listeners.get('change')();
  await rechecking;
  folder.files = [matrixFile('missing-manifest.json', {})];
  await folder.listeners.get('change')();
  resumeRead(await repaired.arrayBuffer());
  await recheck;
  assert.match(ui.byId('matrix-status').contents, /contains summary.json.*previous batch/);
  assert.equal(selector.value, '0');
  assert.equal(combat.value, '5.00');

  folder.files = [files[0], files[1], matrixFile('archive/b.json', updatedB), ...files.slice(3)];
  await folder.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /SHA-256 checksum differs/);
  await selector.listeners.get('change')();
  folder.files = files;
  await folder.listeners.get('change')();
  assert.equal(selector.value, '');
  assert.match(ui.byId('matrix-status').contents, /recorded pairs available/);
});

test('earlier attempts stay ordered and keep their own cutoff after repeated resumes', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const selector = ui.byId('matrix-pair');
  const a = ui.sample();
  a.setup.timestepMs = 40;
  a.observation = {...a.observation, observedThroughTick: 2800, tickLimit: 2800};
  const attempt = (directory, tick) => {
    const observation = {...a.observation, exact: false, stopReason: 'wall_timeout', observedThroughTick: tick};
    const b = {...a, setup: {...a.setup, botTickInterval: 4}, observation};
    const runs = [a, b].map((run, index) => ({
      log: `${directory}/${index}.json`, interval: run.setup.botTickInterval, observation: run.observation,
      firstAttackTick: 1800, firstAttackMs: 72000,
    }));
    return {
      entry: {status: 'incomplete', commonFollowUpMs: (tick - 1800) * 40, runs},
      files: [matrixFile(runs[0].log, a), matrixFile(runs[1].log, b)],
    };
  };
  const older = attempt('older', 2500);
  const newer = attempt('newer', 2525);
  const source = attempt('source', 2550);
  const entry = {
    status: 'running', map: 'warwind.oramap', seed: 42,
    earlierAttempts: [older.entry, newer.entry], sourceAttempt: source.entry,
  };
  folder.files = [matrixFile('summary.json', {version: 1, pairs: [entry]}),
    ...older.files, ...newer.files, ...source.files];
  await folder.listeners.get('change')();
  assert.equal(selector.children.length, 4);
  const checks = [['Earlier attempt 1', '28.00'], ['Earlier attempt 2', '29.00'], ['Source attempt', '30.00']];
  for (const [index, [label, cutoff]] of checks.entries()) {
    assert.match(selector.children[index + 1].contents, new RegExp(label));
    selector.value = String(index);
    await selector.listeners.get('change')();
    assert.match(ui.byId('matrix-status').contents, new RegExp(label + '.*Loaded'));
    const jump = ui.byId('combat-shared-window');
    assert.equal(jump.contents, 'Jump to provisional cutoff');
    jump.listeners.get('click')();
    assert.equal(ui.byId('combat-time').value, cutoff);
  }

  folder.files = folder.files.filter(file => file.webkitRelativePath !== 'matrix-test/older/1.json');
  await folder.listeners.get('change')();
  assert.equal(selector.children.length, 3);
  assert.match(selector.children[1].contents, /Earlier attempt 2/);
  assert.match(ui.byId('matrix-rows').contents, /Earlier attempt 1/);
});

function copiedArchiveFixture(ui) {
  const attempt = (directory, tick) => {
    const observation = {observedThroughTick: tick, tickLimit: 2800, stopReason: 'wall_timeout', exact: false};
    const matches = [2, 4].map(botTickInterval => {
      const run = ui.sample();
      return {...run, setup: {...run.setup, timestepMs: 40, botTickInterval}, observation};
    });
    const runs = matches.map(run => {
      const {botTickInterval: interval, mapUid} = run.setup;
      return {log: `pair-001/${directory}/interval-${interval}.json`, interval, mapUid, observation,
        firstAttackTick: 1800, firstAttackMs: 72000,
        sha256: createHash('sha256').update(JSON.stringify(run)).digest('hex')};
    });
    return {entry: {status: 'incomplete', commonFollowUpMs: (tick - 1800) * 40, commonProductionMs: tick * 40, runs},
      files: runs.map((record, index) => matrixFile(record.log, matches[index]))};
  };
  const earlier = attempt('earlier-attempt-001', 2500);
  const copied = attempt('source-attempt', 2525);
  const pair = {map: 'warwind.oramap', directory: 'pair-001', seed: 42, status: 'pending',
    sourceAttempt: earlier.entry, pendingArchive: copied.entry};
  const manifest = entry => matrixFile('summary.json', {
    version: 1, batchId: '4'.repeat(32), intervals: [2, 4], pairs: [entry],
  });
  return {earlier, copied, pair, manifest};
}

test('a copied archive gets a cutoff only when both logs verify and keeps focus when published', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const select = ui.byId('matrix-pair');
  const rows = ui.byId('matrix-rows');
  const {earlier, copied, pair, manifest} = copiedArchiveFixture(ui);
  folder.files = [manifest(pair), ...earlier.files, copied.files[0]];
  await folder.listeners.get('change')();
  assert.equal(select.children.length, 2);
  assert.match(rows.contents, /Both copied logs are needed/);
  await rows.children[0].children.at(-1).children[0].listeners.get('click')();
  assert.equal(ui.byId('economy-time').value, '100.00');

  const bad = matrixFile(copied.entry.runs[1].log, {});
  folder.files = [manifest(pair), ...earlier.files, copied.files[0], bad];
  await folder.listeners.get('change')();
  assert.equal(select.children.length, 2);
  assert.match(rows.contents, /SHA-256 checksum differs/);
  assert.equal(ui.byId('economy-time').value, '100.00');
  assert.match(ui.byId('matrix-status').contents, /Source attempt.*Log checksums verified/);

  for (const [pendingArchive, report] of [
    [{...copied.entry, commonProductionMs: 0}, /shared production cutoff differs/],
    [{...copied.entry, runs: copied.entry.runs.map(record => ({
      ...record, log: record.log.replace('pair-001/', 'pair-002/'),
    }))}, /Copied archive paths do not match this pair/],
  ]) {
    folder.files = [manifest({...pair, pendingArchive}), ...earlier.files, ...copied.files];
    await folder.listeners.get('change')();
    assert.equal(select.children.length, 2);
    assert.match(rows.contents, report);
    assert.equal(ui.byId('economy-time').value, '100.00');
  }

  folder.files = [manifest(pair), ...earlier.files, ...copied.files];
  await folder.listeners.get('change')();
  assert.equal(select.children.length, 3);
  assert.match(select.children[2].contents, /Copied archive.*29\.00 s provisional cutoff/);
  assert.equal(ui.byId('matrix-updates').contents, '1 new recorded pair available.');
  const copiedLink = rows.children[1].children.at(-1).children[0];
  await copiedLink.listeners.get('click')();
  assert.equal(ui.byId('economy-time').value, '101.00');
  ui.focus(copiedLink);

  const published = {...pair, earlierAttempts: [earlier.entry], sourceAttempt: copied.entry};
  folder.files = [manifest(published), ...earlier.files, ...copied.files];
  await folder.listeners.get('change')();
  assert.equal(select.children.length, 3);
  assert.doesNotMatch(rows.contents, /Copied archive/);
  assert.match(rows.children[1].contents, /Source attempt/);
  assert.ok(rows.children[1].children.at(-1).children[0].focused);
  assert.equal(ui.byId('economy-time').value, '101.00');
});

function copyArchiveTo(archive, folder) {
  const runs = archive.entry.runs.map(record => ({
    ...record, log: `pair-001/${folder}/interval-${record.interval}.json`,
  }));
  return {entry: {...archive.entry, runs}, files: archive.files.map((file, index) => ({
    ...file, webkitRelativePath: 'matrix-test/' + runs[index].log,
  }))};
}

test('refresh resolves identical archives by their paths and leaves unresolved copies unselected', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const select = ui.byId('matrix-pair');
  const rows = ui.byId('matrix-rows');
  const {earlier, copied, pair, manifest} = copiedArchiveFixture(ui);
  const duplicate = copyArchiveTo(copied, 'earlier-attempt-002');
  const relocated = copyArchiveTo(copied, 'earlier-attempt-003');
  const cutoff = index => rows.children[index].children.at(-1).children[0];
  async function refresh(entry, ...recordings) {
    folder.files = [manifest(entry), ...recordings.flatMap(recording => recording.files)];
    await folder.listeners.get('change')();
  }

  await refresh(pair, earlier, copied);
  await cutoff(1).listeners.get('click')();
  assert.equal(ui.byId('economy-time').value, '101.00');
  ui.focus(cutoff(1));

  const published = {...pair, pendingArchive: undefined, earlierAttempts: [earlier.entry, duplicate.entry],
    sourceAttempt: copied.entry};
  await refresh(published, earlier, duplicate, copied);
  assert.equal(select.value, '2');
  assert.match(ui.byId('matrix-status').contents, /Source attempt.*Log checksums verified/);
  assert.ok(cutoff(2).focused);
  assert.ok(!cutoff(1).focused);
  assert.equal(ui.byId('economy-time').value, '101.00');
  assert.equal(ui.byId('matrix-updates').contents, '');

  ui.focus(cutoff(2));
  const moved = {...published, sourceAttempt: relocated.entry};
  await refresh(moved, earlier, duplicate, relocated);
  assert.equal(select.value, '');
  assert.match(ui.byId('matrix-status').contents, /previous comparison is still shown/);
  assert.equal(ui.byId('economy-time').value, '101.00');
  assert.ok(ui.byId('matrix-summary').focused);

  const single = {...moved, earlierAttempts: [earlier.entry]};
  await refresh(single, earlier, relocated);
  assert.equal(select.value, '1');
  assert.match(ui.byId('matrix-status').contents, /Source attempt.*Log checksums verified/);
  assert.equal(ui.byId('economy-time').value, '101.00');
});

test('an in-flight cutoff follows the same paths when an identical archive appears', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const rows = ui.byId('matrix-rows');
  const {copied, pair, manifest} = copiedArchiveFixture(ui);
  let markStarted;
  let releaseRead;
  const started = new Promise(resolve => { markStarted = resolve; });
  const release = new Promise(resolve => { releaseRead = resolve; });
  const delayed = {...copied.files[0], arrayBuffer: async () => {
    markStarted();
    await release;
    return copied.files[0].arrayBuffer();
  }};
  const original = {...pair, sourceAttempt: copied.entry, pendingArchive: undefined};
  folder.files = [manifest(original), delayed, copied.files[1]];
  await folder.listeners.get('change')();
  const firstRequest = rows.children[0].children.at(-1).children[0].listeners.get('click')();
  await started;

  const duplicate = copyArchiveTo(copied, 'earlier-attempt-002');
  folder.files = [manifest({...original, earlierAttempts: [duplicate.entry]}), ...duplicate.files, ...copied.files];
  await folder.listeners.get('change')();
  releaseRead();
  await firstRequest;

  assert.equal(ui.byId('matrix-pair').value, '1');
  assert.match(ui.byId('matrix-status').contents, /Source attempt.*Log checksums verified/);
  assert.equal(ui.byId('economy-time').value, '101.00');
  assert.ok(ui.byId('economy-title').focused);
});

test('a slow archive check cannot replace a newer folder and disabled crypto offers no copied cutoff', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const {earlier, copied, pair, manifest} = copiedArchiveFixture(ui);
  let release;
  let started;
  const began = new Promise(resolve => { started = resolve; });
  const delayed = {...copied.files[1], arrayBuffer: async () => {
    started();
    await new Promise(resolve => { release = resolve; });
    return copied.files[1].arrayBuffer();
  }};
  folder.files = [manifest(pair), ...earlier.files, copied.files[0], delayed];
  const olderImport = folder.listeners.get('change')();
  await began;
  const latest = {...pair, seed: 43, sourceAttempt: undefined, pendingArchive: undefined};
  folder.files = [manifest(latest)];
  await folder.listeners.get('change')();
  release();
  await olderImport;
  assert.match(ui.byId('matrix-rows').contents, /43/);
  assert.doesNotMatch(ui.byId('matrix-rows').contents, /Copied archive/);

  const unsupported = viewer(null);
  const target = unsupported.byId('matrix-folder');
  target.files = [manifest(pair), ...earlier.files, ...copied.files];
  await target.listeners.get('change')();
  assert.equal(unsupported.byId('matrix-pair').children.length, 2);
  assert.match(unsupported.byId('matrix-rows').contents, /Checksum verification is unavailable/);
});

test('a failed retry keeps the archived comparison when the fallback export is missing', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const selector = ui.byId('matrix-pair');
  const a = ui.sample();
  a.setup.timestepMs = 40;
  const b = {
    ...a, setup: {...a.setup, botTickInterval: 4},
    observation: {...a.observation, stopReason: 'wall_timeout', exact: false},
  };
  const firstAttempt = {
    status: 'incomplete', commonFollowUpMs: 28000,
    runs: [a, b].map((run, index) => ({
      log: `first/${index}.json`, interval: run.setup.botTickInterval, observation: run.observation,
      firstAttackTick: 1800, firstAttackMs: 72000,
    })),
  };
  const entry = {
    ...firstAttempt, map: 'warwind.oramap', seed: 42, firstAttempt, retryError: 'Launch failed. See /private/run/retry/openra.log.',
    runs: firstAttempt.runs.map((run, index) => ({...run, log: `pair/${index}.json`})),
  };
  folder.files = [
    matrixFile('summary.json', {version: 1, pairs: [entry]}),
    matrixFile('first/0.json', a), matrixFile('first/1.json', b),
  ];
  for (const status of ['incomplete', 'failed']) {
    entry.status = status;
    await folder.listeners.get('change')();
    assert.equal(selector.children.length, 2);
    assert.match(selector.contents, /First attempt · Incomplete · 28\.00 s provisional cutoff/);
    const rows = ui.byId('matrix-rows').children;
    assert.match(rows[0].children[2].contents, /Launch failed\./);
    assert.doesNotMatch(rows[0].children[2].contents, /openra\.log/);
    if (status === 'failed') assert.doesNotMatch(rows[1].children[2].contents, /Launch failed/);
    selector.value = '0';
    await selector.listeners.get('change')();
    assert.match(ui.byId('matrix-status').contents, /Retry failed.*Loaded 0.json and 1.json/);
  }

  entry.status = 'incomplete';
  entry.runs = firstAttempt.runs.map((run, index) => ({...run, log: `pair/fallback-${index}.json`}));
  folder.files.push(matrixFile('pair/fallback-0.json', a), matrixFile('pair/fallback-1.json', b));
  await folder.listeners.get('change')();
  assert.equal(selector.children.length, 2);
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /Retry failed.*Loaded fallback-0.json and fallback-1.json/);
});

test('matrix checksums use the original bytes and reject changed logs', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const selector = ui.byId('matrix-pair');
  const a = ui.sample();
  a.setup.timestepMs = 40;
  const b = {...a, label: 'Verified Run B', setup: {...a.setup, botTickInterval: 4}};
  const records = [a, b].map((run, index) => ({
    log: index === 0 ? 'a.json' : 'b.json',
    interval: run.setup.botTickInterval,
    observation: run.observation,
    firstAttackTick: 1800,
    firstAttackMs: 72000,
    sha256: createHash('sha256').update(JSON.stringify(run)).digest('hex'),
  }));
  folder.files = [
    matrixFile('summary.json', {version: 1, pairs: [
      {status: 'completed', map: 'warwind.oramap', seed: 42, commonFollowUpMs: 28000, runs: records},
    ]}),
    matrixFile('a.json', a),
    matrixFile('b.json', b),
  ];
  await folder.listeners.get('change')();
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /Log checksums verified/);

  folder.files[2].arrayBuffer = async () => new TextEncoder().encode(JSON.stringify(b) + ' ').buffer;
  await folder.listeners.get('change')();
  const openPair = ui.byId('matrix-rows').children[0].children[2].children.at(-1);
  await openPair.listeners.get('click')();
  assert.equal(openPair.getAttribute('aria-current'), null);
  assert.match(ui.byId('matrix-status').contents, /SHA-256 checksum differs for b.json/);
  assert.match(ui.byId('comparison').contents, /Verified Run B/);

  const withoutCrypto = viewer(null);
  const fallback = withoutCrypto.byId('matrix-folder');
  fallback.files = folder.files;
  await fallback.listeners.get('change')();
  const fallbackSelector = withoutCrypto.byId('matrix-pair');
  fallbackSelector.value = '0';
  await fallbackSelector.listeners.get('change')();
  assert.match(withoutCrypto.byId('matrix-status').contents, /Checksum verification unavailable in this browser/);
});

test('matrix import leaves the previous comparison intact when one log is invalid', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const selector = ui.byId('matrix-pair');
  folder.files = [
    matrixFile('summary.json', {version: 1, pairs: [
      {status: 'completed', map: 'blitz.oramap', seed: 42, runs: [{log: 'a.json'}, {log: 'b.json'}]},
    ]}),
    matrixFile('a.json', ui.sample()),
    matrixFile('b.json', {version: 99}),
  ];
  await folder.listeners.get('change')();
  selector.value = '0';
  await selector.listeners.get('change')();
  assert.match(ui.byId('status').contents, /Simulated example data/);
  assert.match(ui.byId('matrix-status').contents, /previous comparison is still shown/);
});

test('a later folder warning survives an in-flight cutoff load', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const a = ui.sample();
  a.setup.timestepMs = 40;
  const b = {...a, setup: {...a.setup, botTickInterval: 4}};
  const records = [a, b].map((run, index) => ({
    log: index === 0 ? 'a.json' : 'b.json',
    interval: run.setup.botTickInterval,
    observation: run.observation,
    firstAttackTick: 1800, firstAttackMs: 72000,
  }));
  const pair = {status: 'completed', map: 'blitz.oramap', seed: 42,
    commonFollowUpMs: 28000, runs: records};
  const second = matrixFile('b.json', b);
  let finishRead;
  folder.files = [
    matrixFile('summary.json', {version: 1, pairs: [pair]}),
    matrixFile('a.json', a),
    {...second, text: () => new Promise(resolve => { finishRead = resolve; })},
  ];
  await folder.listeners.get('change')();
  const button = ui.byId('matrix-rows').children[0].children.at(-2).children[0];
  const opening = button.listeners.get('click')();
  assert.equal(ui.byId('matrix-status').contents, 'Loading recorded pair…');
  folder.files = [matrixFile('wrong-folder.json', {})];
  await folder.listeners.get('change')();
  finishRead(await second.text());
  await opening;
  assert.equal(ui.byId('matrix-pair').value, '0');
  assert.equal(ui.byId('combat-position').value, '28.00');
  assert.equal(ui.byId('combat-title').focused, true);
  assert.match(ui.byId('matrix-status').contents, /contains summary.json.*previous batch/);
  await button.listeners.get('click')();
  assert.match(ui.byId('matrix-status').contents, /contains summary.json.*previous batch/);
});

test('a manual import takes precedence over a pending batch cutoff jump', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const sample = ui.sample();
  let finish;
  folder.files = [
    matrixFile('summary.json', {version: 1, pairs: [
      {status: 'completed', map: 'blitz.oramap', seed: 42, commonFollowUpMs: 28000, runs: [
        {log: 'a.json', interval: 2}, {log: 'b.json', interval: 4},
      ]},
    ]}),
    matrixFile('a.json', {...sample, label: 'Pending matrix A'}),
    {
      ...matrixFile('b.json', null),
      text: () => new Promise(resolve => { finish = resolve; }),
    },
  ];
  await folder.listeners.get('change')();
  const action = ui.byId('matrix-rows').children[0].children.at(-2).children[0];
  const pending = action.listeners.get('click')();
  await ui.load({...sample, label: 'Manual Run A'});
  finish(JSON.stringify({...sample, setup: {...sample.setup, botTickInterval: 4}, label: 'Pending matrix B'}));
  await pending;
  assert.match(ui.byId('comparison').contents, /Manual Run A/);
  assert.doesNotMatch(ui.byId('comparison').contents, /Pending matrix/);
  assert.equal(ui.byId('combat-title').focused, undefined);
});


test('refreshing a batch follows a cutoff selected while its logs are loading', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const selector = ui.byId('matrix-pair');
  const rows = ui.byId('matrix-rows');
  const a = ui.sample();
  a.setup.timestepMs = 40;
  const b = {...a, setup: {...a.setup, botTickInterval: 4}};
  const records = [a, b].map((run, index) => ({
    log: index === 0 ? 'a.json' : 'b.json',
    interval: run.setup.botTickInterval,
    observation: run.observation,
    firstAttackTick: 1800, firstAttackMs: 72000,
    sha256: createHash('sha256').update(JSON.stringify(run)).digest('hex'),
  }));
  const pair = {status: 'completed', map: 'blitz.oramap', seed: 42,
    commonFollowUpMs: 28000, runs: records};
  const manifest = matrixFile('summary.json', {version: 1, pairs: [pair]});
  const first = matrixFile('a.json', a);
  const second = matrixFile('b.json', b);
  let completeOldRead;
  folder.files = [manifest, first, {...second, arrayBuffer: () =>
    new Promise(resolve => { completeOldRead = resolve; })}];
  await folder.listeners.get('change')();
  const oldCutoff = rows.children[0].children.at(-2).children[0];
  const opening = oldCutoff.listeners.get('click')();
  assert.equal(selector.value, '0', ui.byId('matrix-status').contents);

  const siblingRuns = [a, b].map(run => ({...run, setup: {...run.setup, seed: 43}}));
  const sibling = {...pair, seed: 43, runs: siblingRuns.map((run, index) => ({
    ...records[index], log: 'sibling-' + records[index].log,
    sha256: createHash('sha256').update(JSON.stringify(run)).digest('hex'),
  }))};
  const refreshed = matrixFile('summary.json', {version: 1, pairs: [pair, sibling]});
  const [siblingFirst, siblingSecond] = sibling.runs.map((record, index) => matrixFile(record.log, siblingRuns[index]));
  let finishRefreshedRead;
  let markRefreshedRead;
  const refreshedRead = new Promise(resolve => { markRefreshedRead = resolve; });
  const heldSecond = {...second, arrayBuffer: () => {
    markRefreshedRead();
    return new Promise(resolve => { finishRefreshedRead = resolve; });
  }};
  let finishSiblingRead;
  folder.files = [refreshed, first, heldSecond, siblingFirst, {...siblingSecond, arrayBuffer: () =>
    new Promise(resolve => { finishSiblingRead = resolve; })}];
  const refreshing = folder.listeners.get('change')();
  await refreshedRead;
  assert.equal(ui.byId('matrix-status').contents, 'Loading recorded pair…');
  assert.equal(ui.byId('matrix-updates').contents, '1 new recorded pair available.');
  finishRefreshedRead(await second.arrayBuffer());
  await refreshing;
  assert.equal(selector.value, '0', ui.byId('matrix-status').contents);
  assert.match(ui.byId('matrix-status').contents, /Log checksums verified/);
  assert.equal(ui.byId('matrix-updates').contents, '1 new recorded pair available.');
  assert.equal(ui.byId('combat-position').value, '28.00');
  assert.equal(ui.byId('combat-title').focused, true);
  ui.byId('combat-matrix-return').listeners.get('click')();
  const newCutoff = rows.children[0].children.at(-2).children[0];
  assert.notEqual(newCutoff, oldCutoff);
  assert.equal(newCutoff.focused, true);

  completeOldRead(await second.arrayBuffer());
  await opening;
  assert.equal(selector.value, '0', ui.byId('matrix-status').contents);
  assert.equal(ui.byId('combat-position').value, '28.00');

  const siblingCutoff = rows.children[1].children.at(-2).children[0];
  const openingSibling = siblingCutoff.listeners.get('click')();
  folder.files = [refreshed, first, second, siblingFirst,
    matrixFile(sibling.runs[1].log, {...siblingRuns[1], label: 'Changed sibling recording'})];
  await folder.listeners.get('change')();
  assert.match(ui.byId('matrix-status').contents, /SHA-256 checksum differs/);
  assert.equal(ui.byId('combat-position').value, '28.00');
  assert.match(ui.byId('comparison').contents, /seed 42/);
  assert.equal(ui.byId('combat-matrix-return').hidden, false);
  ui.byId('combat-matrix-return').listeners.get('click')();
  assert.equal(ui.byId('matrix-summary').focused, true);
  finishSiblingRead(await siblingSecond.arrayBuffer());
  await openingSibling;

  folder.files = [refreshed, first, second, siblingFirst, siblingSecond];
  await folder.listeners.get('change')();
  assert.equal(selector.value, '0', ui.byId('matrix-status').contents);
  const recovered = rows.children[0].children.at(-2).children[0];
  ui.byId('combat-matrix-return').listeners.get('click')();
  assert.equal(recovered.focused, true);
});

test('refresh requires checksum support to follow a pending cutoff', async () => {
  const ui = viewer(null);
  const folder = ui.byId('matrix-folder');
  const a = ui.sample();
  a.setup.timestepMs = 40;
  const b = {...a, setup: {...a.setup, botTickInterval: 4}};
  const records = [a, b].map((run, index) => ({
    log: index === 0 ? 'a.json' : 'b.json',
    interval: run.setup.botTickInterval, observation: run.observation,
    firstAttackTick: 1800, firstAttackMs: 72000,
    sha256: createHash('sha256').update(JSON.stringify(run)).digest('hex'),
  }));
  const pair = {status: 'completed', map: 'blitz.oramap', seed: 42,
    commonFollowUpMs: 28000, runs: records};
  const manifest = matrixFile('summary.json', {version: 1, pairs: [pair]});
  const first = matrixFile('a.json', a);
  const replaced = matrixFile('b.json', {...b, label: 'Replacement Run B'});
  let finishRead;
  const delayed = {...matrixFile('b.json', b), text: () => new Promise(resolve => { finishRead = resolve; })};
  folder.files = [manifest, first, delayed];
  await folder.listeners.get('change')();
  const rows = ui.byId('matrix-rows');
  const opening = rows.children[0].children.at(-2).children[0].listeners.get('click')();

  folder.files = [manifest, first, replaced];
  await folder.listeners.get('change')();
  finishRead(JSON.stringify(b));
  await opening;
  assert.equal(ui.byId('matrix-pair').value, '');
  assert.equal(ui.byId('combat-title').focused, undefined);
  assert.doesNotMatch(ui.byId('comparison').contents, /Replacement Run B/);

  await rows.children[0].children.at(-2).children[0].listeners.get('click')();
  assert.match(ui.byId('matrix-status').contents, /Checksum verification unavailable/);
  assert.match(ui.byId('comparison').contents, /Replacement Run B/);
});

test('clearing the pair selection cancels a pending matrix import', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const selector = ui.byId('matrix-pair');
  const sample = ui.sample();
  let finish;
  folder.files = [
    matrixFile('summary.json', {version: 1, pairs: [
      {status: 'incomplete', map: 'blitz.oramap', seed: 42, runs: [
        {log: 'a.json', interval: 2}, {log: 'b.json', interval: 4},
      ]},
    ]}),
    matrixFile('a.json', sample),
    {...matrixFile('b.json', null), text: () => new Promise(resolve => { finish = resolve; })},
  ];
  await folder.listeners.get('change')();
  selector.value = '0';
  const pending = selector.listeners.get('change')();
  selector.value = '';
  await selector.listeners.get('change')();
  finish(JSON.stringify({version: 99}));
  await pending;
  assert.equal(ui.byId('matrix-status').contents, '');
  assert.match(ui.byId('status').contents, /Simulated example data/);
});

test('batch results expose partial and unavailable pairs without loading their logs', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const rows = ui.byId('matrix-rows');
  folder.files = [matrixFile('summary.json', {
    version: 1,
    opponent: 'normal',
    maxTicks: 300,
    requestedCheckpointTicks: 250,
    pairs: [
      {map: 'warwind.oramap', seed: 42, status: 'incomplete', commonFollowUpMs: 1800,
        runs: [{interval: 2, firstAttackMs: 2000, observation: {stopReason: {toString: null, valueOf: null}}},
          {interval: 4, firstAttackMs: 4000, observation: {
            stopReason: 'wall_timeout', observedThroughTick: 250, exact: false,
          }}]},
      {map: 'blitz.oramap', seed: 42, status: 'failed', error: 'Map unavailable'},
      {map: 'blitz.oramap', seed: 43, status: 'completed', commonFollowUpMs: null},
      {map: 'ore-gardens.oramap', seed: 44, status: 'pending'},
    ],
  })];
  await folder.listeners.get('change')();
  assert.equal(ui.byId('matrix-overview').hidden, false);
  assert.equal(ui.byId('matrix-picker').hidden, true);
  assert.match(ui.byId('matrix-context').contents, /Checkpoint request 250 ticks/);
  assert.match(rows.children[0].contents, /Incomplete[\s\S]*2 ticks · 2\.00 s[\s\S]*1\.80 s \(provisional\)/);
  assert.match(rows.children[0].children[4].contents, /—\n4 ticks.*checkpoint 250/);
  assert.match(rows.children[1].contents, /Failed\nMap unavailable/);
  assert.match(rows.children[2].contents, /Missing logs/);
  assert.match(rows.children[3].contents, /Pending/);
  assert.equal(rows.children[0].children.at(-1).contents, '—');
  assert.match(ui.byId('status').contents, /Simulated example data/);

  const pending = {map: 'blitz.oramap', seed: 42, status: 'pending'};
  for (const [summary, error] of [
    [{version: 2}, /Expected a version 1 matrix summary/],
    [{version: 1, pairs: []}, /no map and seed pairs/],
    [{version: 1, pairs: [pending, pending]}, /repeats map blitz.oramap and seed 42/],
    [{version: 1, pairs: [{...pending, seed: 2 ** 31}]}, /invalid map filename or seed/],
  ]) {
    folder.files = [matrixFile('summary.json', summary)];
    await folder.listeners.get('change')();
    assert.equal(ui.byId('matrix-overview').hidden, false);
    assert.equal(rows.children.length, 4);
    assert.match(ui.byId('matrix-status').contents, error);
    assert.match(ui.byId('matrix-status').contents, /previous batch/);
  }
});

test('folder refresh keeps keyboard focus in the batch table', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const a = ui.sample();
  const b = {...a, setup: {...a.setup, botTickInterval: 4}};
  const records = [a, b].map((run, index) => ({
    log: index === 0 ? 'a.json' : 'b.json',
    interval: run.setup.botTickInterval,
    sha256: createHash('sha256').update(JSON.stringify(run)).digest('hex'),
  }));
  const pair = {status: 'completed', map: 'blitz.oramap', seed: 42,
    commonFollowUpMs: 28000, runs: records};
  const manifest = matrixFile('summary.json', {version: 1, pairs: [pair]});
  const first = matrixFile('a.json', a);
  const second = matrixFile('b.json', b);
  folder.files = [manifest, first, second];
  await folder.listeners.get('change')();
  const rows = ui.byId('matrix-rows');
  const original = rows.children[0].children.at(-2).children[0];
  ui.byId('matrix-overview').open = true;
  ui.focus(original);

  await folder.listeners.get('change')();
  const refreshed = rows.children[0].children.at(-2).children[0];
  assert.notEqual(refreshed, original);
  assert.equal(refreshed.focused, true);

  ui.focus(refreshed);
  folder.files = [manifest, first];
  await folder.listeners.get('change')();
  assert.equal(ui.byId('matrix-summary').focused, true);
  assert.equal(ui.byId('matrix-pair').value, '');
});

test('an unreadable older manifest leaves a newer batch in place', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const manifest = matrixFile('summary.json', {
    version: 1,
    pairs: [{map: 'warwind.oramap', seed: 42, status: 'running'}],
  });
  let fail;
  folder.files = [{...manifest, text: () => new Promise((_, reject) => { fail = reject; })}];
  const older = folder.listeners.get('change')();

  folder.files = [manifest];
  await folder.listeners.get('change')();
  fail(new Error('The old file handle disappeared.'));
  await older;

  assert.equal(ui.byId('matrix-overview').hidden, false);
  assert.match(ui.byId('matrix-rows').contents, /warwind/);
  assert.match(ui.byId('matrix-status').contents, /no recorded pairs with both logs/);
});

test('the batch picker labels a production cutoff when neither first attack was observed', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const a = ui.sample();
  a.setup.timestepMs = 40;
  a.events = a.events.filter(event => event.type !== 'attack_order' && event.type !== 'enemy_contact');
  delete a.combatTimeline;
  delete a.squadTimeline;
  const b = {...a, setup: {...a.setup, botTickInterval: 4}};
  const files = [a, b].map((run, index) => {
    const log = index === 0 ? 'a.json' : 'b.json';
    return {log, interval: run.setup.botTickInterval, observation: run.observation,
      firstAttackTick: null, firstAttackMs: null};
  });
  folder.files = [
    matrixFile('summary.json', {version: 1, pairs: [{map: 'blitz.oramap', seed: 42, status: 'completed',
      commonFollowUpMs: null, commonProductionMs: 100000, runs: files}]}),
    matrixFile('a.json', a),
    matrixFile('b.json', b),
  ];
  await folder.listeners.get('change')();

  assert.match(ui.byId('matrix-pair').contents, /100\.00 s shared production cutoff/);
  const row = ui.byId('matrix-rows').children[0];
  assert.equal(row.children.at(-2).contents, 'Unavailable');
  await row.children.at(-1).children[0].listeners.get('click')();
  assert.match(ui.byId('matrix-status').contents, /Loaded a.json and b.json/);
  assert.equal(ui.byId('combat-content').hidden, true);
  assert.equal(ui.byId('economy-position').value, '100.00');
});

test('batch map filters combine with new recordings and preserve cutoff navigation', async () => {
  const ui = viewer();
  const folder = ui.byId('matrix-folder');
  const maps = ui.byId('matrix-map');
  const newOnly = ui.byId('matrix-new-only');
  const filterStatus = ui.byId('matrix-filter-status');
  const clearFilters = ui.byId('matrix-clear-filters');
  const rows = ui.byId('matrix-rows');
  const batch = 'a'.repeat(32);

  function recording(map, seed) {
    const logs = [2, 4].map(interval => {
      const log = ui.sample();
      Object.assign(log.setup, {seed, timestepMs: 40, botTickInterval: interval});
      return log;
    });
    const entries = logs.map((log, index) => ({
      log: map + '/' + index + '.json',
      interval: log.setup.botTickInterval,
      mapUid: log.setup.mapUid,
      observation: log.observation,
      firstAttackTick: 1800,
      firstAttackMs: 72000,
      sha256: createHash('sha256').update(JSON.stringify(log)).digest('hex'),
    }));
    const pending = {status: 'pending', map: map + '.oramap', seed};
    const entry = {...pending, status: 'completed', commonFollowUpMs: 28000, commonProductionMs: 100000, runs: entries};
    return {entry, pending, files: entries.map((record, index) => matrixFile(record.log, logs[index]))};
  }

  const older = recording('blitz', 42);
  const arrival = recording('ore-gardens', 43);
  async function refresh(entries, files, batchId = batch) {
    folder.files = [matrixFile('summary.json', {version: 1, batchId, pairs: entries}), ...files];
    await folder.listeners.get('change')();
  }

  const complete = [older.entry, arrival.entry];
  const fullLogs = [...older.files, ...arrival.files];
  await refresh([older.entry, arrival.pending], older.files);
  assert.deepEqual(maps.children.map(option => option.value), ['', 'blitz', 'ore-gardens']);
  assert.equal(ui.byId('matrix-map-filter').hidden, false);
  const oldCutoff = rows.children[0].children.at(-1).children[0];
  await oldCutoff.listeners.get('click')();
  assert.match(ui.byId('matrix-status').contents, /Log checksums verified/);
  maps.value = 'blitz';
  maps.listeners.get('change')();
  assert.deepEqual(rows.children.map(row => row.hidden), [false, true]);

  const previousOptions = [...maps.children];
  await refresh(complete, fullLogs);
  maps.children.forEach((option, index) => assert.equal(option, previousOptions[index]));
  assert.equal(maps.value, 'blitz');
  assert.equal(ui.byId('economy-time').value, '100.00');
  newOnly.checked = true;
  newOnly.listeners.get('change')();
  assert.deepEqual(rows.children.map(row => row.hidden), [true, true]);
  assert.equal(filterStatus.contents, 'No rows match the selected filters.');
  assert.equal(clearFilters.hidden, false);
  clearFilters.listeners.get('click')();
  assert.equal(maps.value, '');
  assert.equal(newOnly.checked, false);
  assert.equal(clearFilters.hidden, true);
  assert.equal(maps.focused, true);
  assert.equal(ui.byId('matrix-pair').value, '0');
  maps.value = 'blitz';
  maps.listeners.get('change')();
  newOnly.checked = true;
  newOnly.listeners.get('change')();

  ui.byId('matrix-show-updates').listeners.get('click')();
  assert.equal(maps.value, '');
  assert.equal(newOnly.checked, true);
  assert.equal(filterStatus.contents, 'Showing 1 of 2 rows.');
  assert.equal(clearFilters.hidden, true);
  assert.deepEqual(rows.children.map(row => row.hidden), [true, false]);
  assert.equal(rows.children[1].children[2].children.at(-1).focused, true);
  assert.equal(ui.byId('matrix-pair').value, '0');

  maps.value = 'blitz';
  maps.listeners.get('change')();
  ui.byId('economy-matrix-return').listeners.get('click')();
  assert.equal(maps.value, 'blitz');
  assert.equal(newOnly.checked, false);
  assert.equal(rows.children[0].children.at(-1).children[0].focused, true);
  assert.equal(rows.children[0].children.at(-1).children[0].scrollRequested.inline, 'nearest');
  assert.equal(filterStatus.contents, 'Showing 1 of 2 rows.');
  assert.equal(clearFilters.hidden, true);

  maps.value = 'ore-gardens';
  maps.listeners.get('change')();
  ui.byId('economy-matrix-return').listeners.get('click')();
  assert.equal(maps.value, '');
  assert.equal(rows.children[0].hidden, false);
  assert.equal(rows.children[0].children.at(-1).children[0].focused, true);

  maps.value = 'ore-gardens';
  maps.listeners.get('change')();
  await refresh([arrival.entry], arrival.files);
  assert.equal(maps.value, 'ore-gardens');
  assert.equal(ui.byId('matrix-map-filter').hidden, true);
  await refresh(complete, fullLogs);
  assert.equal(maps.value, 'ore-gardens');
  await refresh([older.entry], older.files);
  assert.equal(maps.value, '');
  assert.equal(rows.children[0].hidden, false);
  await refresh(complete, fullLogs);
  maps.value = 'blitz';
  maps.listeners.get('change')();
  await refresh(complete, fullLogs, 'b'.repeat(32));
  assert.equal(maps.value, '');
  assert.deepEqual(rows.children.map(row => row.hidden), [false, false]);
});
