const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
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
  setAttribute() {}
  getBoundingClientRect() { return { width: 0, height: 0 }; }
  getContext() { return null; }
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

function viewer() {
  const nodes = new Map();
  function byId(id) {
    if (!nodes.has(id)) nodes.set(id, new Element());
    return nodes.get(id);
  }
  const context = vm.createContext({
    document: {
      getElementById: byId,
      querySelector: selector => byId(selector.slice(1)),
      createElement: () => new Element(),
    },
    window: { devicePixelRatio: 1, addEventListener() {} },
  });
  const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
  for (const [, script] of html.matchAll(/<script src="([^"]+)"/g))
    vm.runInContext(fs.readFileSync(path.join(__dirname, script), 'utf8'), context, { filename: script });
  return {
    byId,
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
