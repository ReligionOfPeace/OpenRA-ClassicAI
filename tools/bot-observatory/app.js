'use strict';

const milestones = [
  ['production_building', 'First production building'],
  ['combat_unit', 'First combat unit'],
  ['attack_order', 'First attack order'],
  ['enemy_contact', 'First enemy contact'],
];

const classicDifficultyLabels = new Map([
  ['classic-easy', 'Classic Easy'],
  ['classic-normal', 'Classic Normal'],
  ['classic-hard', 'Classic Hard'],
]);

const botProfiles = ['rush', 'normal', 'turtle', 'naval'];

const setup = {
  map: 'Example map',
  seed: 42,
  faction: 'Allies',
  opponent: 'Scripted example',
  spawn: 'west',
  tickRate: 25,
  botOrderQuotient: 4,
  difficulty: 'classic-normal',
};

function sampleRun(label, botTickInterval, ticks) {
  const squads = squadViewer.example(botTickInterval, ticks[2]);
  return {
    version: 1,
    label,
    setup: { ...setup, botTickInterval },
    events: milestones.map(([type], index) => ({ type, tick: ticks[index] })),
    economy: economyViewer.example(botTickInterval),
    squadTimeline: squads,
    combatTimeline: combatViewer.example(squads, ticks[3]),
    observation: { observedThroughTick: 2500, stopReason: 'tick_limit', exact: true, tickLimit: 2500 },
  };
}

const optionalControls = {
  mapUid: 'map checksum',
  botType: 'bot profile',
  localSeed: 'local random seed',
  botRandomSeed: 'isolated bot seed',
  timestepMs: 'simulation timestep',
};

const stopReasons = {
  in_progress: 'Recording in progress',
  match_ended: 'Match ended',
  objectives_resolved: 'Objectives resolved',
  milestones_complete: 'All milestones recorded',
  tick_limit: 'Simulation tick limit reached',
  wall_timeout: 'Wall-clock timeout',
  interrupted: 'Runner interrupted',
  client_exited: 'OpenRA exited',
  client_closed: 'OpenRA closed',
  world_closed: 'Match closed',
  out_of_sync: 'Simulation went out of sync',
  script_error: 'Map script failed',
};

const plannedStops = new Set(['match_ended', 'milestones_complete', 'tick_limit', 'objectives_resolved']);
const sha256Pattern = /^[a-f0-9]{64}$/;

const samples = [
  sampleRun('Run A', 2, [625, 1100, 1800, 2100]),
  sampleRun('Run B', 4, [625, 1100, 2010, 2360]),
];

function validateRun(run) {
  if (run?.version !== 1 || typeof run.label !== 'string' || !run.label.trim() ||
      !Array.isArray(run.events)) {
    throw new Error('Expected a version 1 log with a label and an events array.');
  }
  for (const [key, example] of Object.entries(samples[0].setup)) {
    const value = run.setup?.[key];
    if (typeof value !== typeof example ||
        (typeof value === 'string' && !value.trim()) ||
        (typeof value === 'number' && !Number.isSafeInteger(value))) {
      throw new Error('The ' + key + ' setup field is invalid.');
    }
  }
  for (const key of ['tickRate', 'botTickInterval', 'botOrderQuotient']) {
    if (run.setup[key] < 1) throw new Error(key + ' must be positive.');
  }
  for (const [key, label] of Object.entries(optionalControls)) {
    const value = run.setup[key];
    if (value === undefined) continue;
    const valid = key === 'timestepMs' || key === 'localSeed' || key === 'botRandomSeed'
      ? Number.isSafeInteger(value) && (key !== 'timestepMs' || value > 0)
      : typeof value === 'string' && value.trim();
    if (!valid) throw new Error('Invalid ' + label + '.');
  }
  if (run.setup.stopAtObjectives !== undefined && typeof run.setup.stopAtObjectives !== 'boolean') {
    throw new Error('Invalid objective-stopping setting.');
  }
  const options = run.setup.lobbyOptions;
  if (options !== undefined && (!options || typeof options !== 'object' || Array.isArray(options) ||
      Object.values(options).some(value => typeof value !== 'string'))) {
    throw new Error('Lobby options must be an object with string values.');
  }
  for (const event of run.events) {
    if (typeof event?.type !== 'string' || !Number.isSafeInteger(event.tick) || event.tick < 0) {
      throw new Error('Each event needs a type and a nonnegative integer tick.');
    }
  }
  const observation = run.observation;
  if (observation !== undefined && (!observation ||
      !Number.isSafeInteger(observation.observedThroughTick) || observation.observedThroughTick < 0 ||
      typeof observation.exact !== 'boolean' || !Object.hasOwn(stopReasons, observation.stopReason) ||
      (observation.stopReason === 'objectives_resolved' &&
        (!observation.exact || run.setup.stopAtObjectives !== true)) ||
      (observation.tickLimit !== undefined && (!Number.isSafeInteger(observation.tickLimit) || observation.tickLimit < 1)) ||
      run.events.some(event => event.tick > observation.observedThroughTick))) {
    throw new Error('The observation metadata is invalid.');
  }
  economyViewer.validate(run.economy, observation?.observedThroughTick);
  squadViewer.validate(run.squadTimeline, observation?.observedThroughTick);
  if (run.squadTimeline) {
    const firstOrder = run.squadTimeline.squads.find(squad => squad.firstAttack?.sequence === 1)?.firstAttack;
    if ((firstOrder?.issuedAt ?? null) !== firstTick(run, 'attack_order'))
      throw new Error('The first squad attack differs from the match milestone.');
  }
  combatViewer.validate(run, firstTick(run, 'attack_order'), firstTick(run, 'enemy_contact'));
  return run;
}

function firstTick(run, type) {
  let first = null;
  for (const event of run.events) {
    if (event.type === type && (first === null || event.tick < first)) first = event.tick;
  }
  return first;
}

function elapsedSeconds(run, type) {
  const tick = firstTick(run, type);
  return tick === null ? null : tickSeconds(run, tick);
}

function tickSeconds(run, tick) {
  return run.setup.timestepMs === undefined
    ? tick / run.setup.tickRate
    : tick * run.setup.timestepMs / 1000;
}

function setupDifferences(a, b) {
  const differences = [];
  function compare(label, left, right) {
    if (left !== right) differences.push(label + ' (' + (left ?? 'missing') + ' → ' + (right ?? 'missing') + ')');
  }
  for (const key of Object.keys(setup)) compare(key, a[key], b[key]);
  for (const [key, label] of Object.entries(optionalControls)) compare(label, a[key], b[key]);
  compare('objective stopping', a.stopAtObjectives ?? false, b.stopAtObjectives ?? false);
  const optionsA = a.lobbyOptions ?? {};
  const optionsB = b.lobbyOptions ?? {};
  const optionIds = new Set([...Object.keys(optionsA), ...Object.keys(optionsB)]);
  for (const id of optionIds) {
    const left = Object.hasOwn(optionsA, id) ? optionsA[id] : undefined;
    const right = Object.hasOwn(optionsB, id) ? optionsB[id] : undefined;
    compare('lobby option ' + id, left, right);
  }
  return differences;
}

function cell(row, tag, value) {
  const element = document.createElement(tag);
  element.textContent = value;
  row.append(element);
  return element;
}

const inputs = [document.querySelector('#run-a'), document.querySelector('#run-b')];
const status = document.querySelector('#status');
const error = document.querySelector('#error');
const tracks = document.querySelector('#tracks');
const comparison = document.querySelector('#comparison');
const matrixFolder = document.querySelector('#matrix-folder');
const matrixPicker = document.querySelector('#matrix-picker');
const matrixPair = document.querySelector('#matrix-pair');
const matrixStatus = document.querySelector('#matrix-status');
const matrixUpdates = document.querySelector('#matrix-updates');
const matrixShowUpdates = document.querySelector('#matrix-show-updates');
const matrixMapFilter = document.querySelector('#matrix-map-filter');
const matrixMap = document.querySelector('#matrix-map');
const matrixFilterStatus = document.querySelector('#matrix-filter-status');
const matrixClearFilters = document.querySelector('#matrix-clear-filters');
const matrixNewFilter = document.querySelector('#matrix-new-filter');
const matrixNewOnly = document.querySelector('#matrix-new-only');
const matrixOverview = document.querySelector('#matrix-overview');
const matrixSummary = document.querySelector('#matrix-summary');
const matrixContext = document.querySelector('#matrix-context');
const matrixRows = document.querySelector('#matrix-rows');
const matrixReturnButtons = ['combat', 'economy'].map(kind => document.querySelector('#' + kind + '-matrix-return'));
const runs = [...samples];
let usingExample = [true, true];
const loadVersions = [0, 0];
const loadErrors = ['', ''];
let matrixImportVersion = 0;
let matrixVersion = 0;
let matrixPairs = [];
let previousMatrixCatalog = null;
let matrixUpdatePair = null;
let activeMatrixPair = null;
let pendingMatrixRestore = null;
let pendingMatrixOpen = null;
let matrixCutoffOrigin = null;
let incompletePair = false;

function renderTracks() {
  const eventTimes = runs.map(run => milestones.map(([type]) => elapsedSeconds(run, type)));
  const endTimes = runs.map(run => run.observation ? tickSeconds(run, run.observation.observedThroughTick) : null);
  const latest = Math.max(0, ...eventTimes.flat(), ...endTimes);
  const scaleStep = latest > 120 ? 60 : latest > 30 ? 15 : 5;
  const end = Math.max(scaleStep * 2, Math.ceil(latest / (scaleStep * 2)) * scaleStep * 2);
  tracks.replaceChildren();

  const scale = document.createElement('div');
  scale.className = 'timeline-scale';
  for (const value of [0, end / 2, end]) cell(scale, 'span', value + ' s');
  tracks.append(scale);

  eventTimes.forEach((times, runIndex) => {
    const lane = document.createElement('div');
    lane.className = 'timeline-lane';
    cell(lane, 'span', runIndex === 0 ? 'A' : 'B').className = 'lane-label';
    const rail = document.createElement('div');
    rail.className = 'timeline-rail';
    times.forEach((time, index) => {
      if (time === null) return;
      const point = cell(rail, 'span', '');
      point.className = 'timeline-point event-color-' + index;
      point.style.left = (time / end * 100) + '%';
      point.title = milestones[index][1] + ' · ' + time.toFixed(2) + ' s';
    });
    const observedEnd = endTimes[runIndex];
    if (observedEnd !== null) {
      const point = cell(rail, 'span', '');
      point.className = 'observation-point';
      point.style.left = (observedEnd / end * 100) + '%';
      point.title = observationSummary(runs[runIndex]);
    }
    lane.append(rail);
    tracks.append(lane);
  });
}

function observationSummary(run) {
  const observation = run.observation;
  if (!observation) return '';
  const time = tickSeconds(run, observation.observedThroughTick).toFixed(2);
  const tick = observation.observedThroughTick;
  const coverage = observation.exact ? 'observed through' : 'last confirmed checkpoint';
  return stopReasons[observation.stopReason] + ' · ' + coverage + ' tick ' + tick + ' (' + time + ' s)';
}

function runControlDifferences(a, b) {
  const differences = setupDifferences(a.setup, b.setup);
  if (a.observation?.tickLimit !== b.observation?.tickLimit)
    differences.push('configured simulation tick limit');
  return differences;
}

function render() {
  const differences = runControlDifferences(...runs);
  const source = usingExample.every(Boolean) ? 'Simulated example data.' :
    usingExample.some(Boolean) ? 'One example run and one imported run.' : 'Two imported runs.';
  let controls = ' Recorded control settings match.';
  if (usingExample[0] !== usingExample[1]) {
    controls = ' Import a second log to compare recorded settings.';
  } else if (differences.length) {
    controls = ' Differences in ' + differences.join(', ') + ' can affect the timing comparison.';
  }
  status.textContent = source + controls;
  error.textContent = loadErrors.filter(Boolean).join(' ');

  renderTracks();

  const table = document.createElement('table');
  const heading = table.createTHead().insertRow();
  cell(heading, 'th', 'Event').scope = 'col';
  for (const [index, run] of runs.entries()) {
    const column = cell(heading, 'th', run.label);
    column.scope = 'col';
    column.append(Object.assign(document.createElement('small'), {
      textContent: run.setup.map + ' · seed ' + run.setup.seed +
        ' · interval ' + run.setup.botTickInterval + ' ticks',
    }));
    const difficulty = classicDifficultyLabels.get(run.setup.difficulty) ?? run.setup.difficulty;
    cell(column, 'small', run.setup.botType ? difficulty + ' · Bot ' + run.setup.botType : difficulty);
    const summary = observationSummary(run);
    if (summary || !usingExample[index]) {
      cell(column, 'small', summary || 'Observation endpoint unavailable');
    }
  }
  cell(heading, 'th', 'B − A').scope = 'col';

  const body = table.createTBody();
  function addComparisonRow(label, times, eventIndex) {
    const row = body.insertRow();
    const heading = cell(row, 'th', label);
    heading.scope = 'row';
    if (eventIndex !== undefined) {
      const swatch = document.createElement('span');
      swatch.className = 'event-swatch event-color-' + eventIndex;
      swatch.setAttribute('aria-hidden', 'true');
      heading.prepend(swatch);
    }
    for (const time of times) cell(row, 'td', time === null ? '—' : time.toFixed(2) + ' s');
    const delta = times[1] === null || times[0] === null ? null : times[1] - times[0];
    cell(row, 'td', delta === null ? '—' : (delta > 0 ? '+' : '') + delta.toFixed(2) + ' s');
  }
  milestones.forEach(([type, label], index) => {
    addComparisonRow(label, runs.map(run => elapsedSeconds(run, type)), index);
  });
  addComparisonRow('Attack order to contact', runs.map(run => {
    const order = elapsedSeconds(run, 'attack_order');
    const contact = elapsedSeconds(run, 'enemy_contact');
    return order === null || contact === null || contact < order ? null : contact - order;
  }));
  comparison.replaceChildren(table);
  economyViewer.show(runs, usingExample[0] !== usingExample[1], incompletePair);
}

inputs.forEach((input, index) => {
  input.addEventListener('change', async () => {
    const file = input.files[0];
    if (!file) return;
    pendingMatrixOpen = null;
    if (matrixPair.value) matrixStatus.textContent = '';
    matrixPair.value = '';
    setActiveMatrixPair(null);
    const version = ++loadVersions[index];
    try {
      const run = validateRun(JSON.parse(await file.text()));
      if (loadVersions[index] !== version) return;
      runs[index] = run;
      incompletePair = false;
      usingExample[index] = false;
      loadErrors[index] = '';
    } catch (failure) {
      if (loadVersions[index] !== version) return;
      loadErrors[index] = 'Could not load ' + file.name + '. ' + failure.message +
        ' The previous run is still shown.';
      input.value = '';
    }
    render();
  });
});

function matrixTime(milliseconds) {
  return Number.isSafeInteger(milliseconds) && milliseconds >= 0
    ? (milliseconds / 1000).toFixed(milliseconds % 10 ? 3 : 2) + ' s' : '';
}

const matrixStates = new Map([
  ['completed', 'Completed'],
  ['incomplete', 'Incomplete'],
  ['failed', 'Failed'],
  ['interrupted', 'Interrupted'],
  ['running', 'Recording'],
  ['pending', 'Pending'],
]);

function setMatrixRestore(restore) {
  pendingMatrixRestore = restore;
  for (const button of matrixReturnButtons) button.hidden = !activeMatrixPair && !restore;
}

function setActiveMatrixPair(pair) {
  activeMatrixPair?.button.removeAttribute('aria-current');
  activeMatrixPair = pair;
  matrixCutoffOrigin = null;
  activeMatrixPair?.button.setAttribute('aria-current', 'true');
  setMatrixRestore(null);
}

function focusMatrixAction(action) {
  action.scrollIntoView({block: 'nearest', inline: 'nearest'});
  action.focus({preventScroll: true});
}

for (const button of matrixReturnButtons) {
  button.addEventListener('click', () => {
    matrixOverview.open = true;
    const pair = activeMatrixPair;
    if (pair) revealMatrixRow(pair.row);
    focusMatrixAction(pair?.cutoffs[matrixCutoffOrigin] ?? pair?.button ?? matrixSummary);
  });
}

function renderBatchRow(entry, map, available, attempt) {
  const row = document.createElement('tr');
  row.dataset.map = map;
  matrixRows.append(row);
  const mapCell = cell(row, 'th', map);
  mapCell.setAttribute('scope', 'row');
  if (attempt) cell(mapCell, 'small', attempt);
  cell(row, 'td', entry.seed);
  const status = entry.status === 'completed' && !available
    ? 'Missing logs' : matrixStates.get(entry.status) ?? 'Unknown status';
  const statusCell = cell(row, 'td', status);
  if (typeof entry.error === 'string') cell(statusCell, 'small', entry.error);
  if (typeof entry.retryError === 'string') {
    const detail = entry.retryError.trim().replace(/ See .+[\\/]openra\.log\.$/, '');
    cell(statusCell, 'small', available ? 'Retry failed. Showing the first attempt.' : 'Retry failed.');
    if (detail) cell(statusCell, 'small', detail);
  }
  const orders = Array.isArray(entry.runs) && entry.runs.length === 2
    ? entry.runs.map(run => Number.isSafeInteger(run?.interval) && run.interval > 0
      ? run.interval + ' ticks · ' + (matrixTime(run.firstAttackMs) || 'unobserved') : '—')
    : [];
  const orderCell = cell(row, 'td', orders[0] ?? '—');
  if (orders[1]) cell(orderCell, 'small', orders[1]);
  const endpoints = Array.isArray(entry.runs) && entry.runs.length === 2 ? entry.runs.map(run => {
    const observation = run?.observation;
    if (typeof observation?.stopReason !== 'string' || !Object.hasOwn(stopReasons, observation.stopReason) ||
        !Number.isSafeInteger(observation.observedThroughTick) || observation.observedThroughTick < 0 ||
        typeof observation.exact !== 'boolean' || !Number.isSafeInteger(run.interval) || run.interval <= 0)
      return '—';
    const coverage = observation.exact ? 'tick ' : 'checkpoint ';
    return run.interval + ' ticks · ' + stopReasons[observation.stopReason] + ' · ' +
      coverage + observation.observedThroughTick.toLocaleString();
  }) : [];
  const endpointCell = cell(row, 'td', endpoints[0] ?? '—');
  if (endpoints[1]) cell(endpointCell, 'small', endpoints[1]);
  const cutoff = matrixTime(entry.commonFollowUpMs);
  const cutoffText = cutoff
    ? cutoff + (entry.status === 'incomplete' ? ' (provisional)' : '')
    : entry.status === 'completed' || entry.status === 'incomplete' ? 'Unavailable' : '—';
  const combatCell = cell(row, 'td', cutoffText);
  const productionMs = entry.commonProductionMs;
  const productionCutoff = matrixTime(productionMs);
  const productionCell = cell(row, 'td', productionCutoff
    ? productionCutoff + (entry.status === 'incomplete' ? ' (provisional)' : '')
    : productionMs === null ? 'Unavailable' : '—');
  return {element: row, mapCell, statusCell, combatCell, productionCell,
    hasCombatCutoff: Boolean(cutoff), hasProductionCutoff: Boolean(productionCutoff)};
}

function addMatrixPair(entry, map, attempt, files, controls) {
  const pairFiles = Array.isArray(entry.runs) ? entry.runs.map(run => files.get(run?.log)) : [];
  const available = pairFiles.length === 2 && pairFiles.every(Boolean);
  const row = renderBatchRow(entry, map, available, attempt);

  const incomplete = entry.status === 'incomplete';
  if ((!incomplete && entry.status !== 'completed') || pairFiles.length !== 2) return null;
  const identity = matrixPairIdentity({entry, map});
  if (!available) return identity;
  const combat = matrixTime(entry.commonFollowUpMs);
  const cutoff = combat || matrixTime(entry.commonProductionMs);
  const scope = incomplete ? 'provisional' : 'shared';
  const kind = combat ? '' : ' production';
  const coverage = cutoff ? cutoff + ' ' + scope + kind + ' cutoff' : 'No shared cutoff';
  const attemptLabel = [map + ' · seed ' + entry.seed, attempt].filter(Boolean).join(' · ');
  const label = [attemptLabel, incomplete ? 'Incomplete' : '', coverage].filter(Boolean).join(' · ');
  const value = String(matrixPairs.length);
  cell(matrixPair, 'option', label).value = value;
  const button = cell(row.statusCell, 'button', 'Open pair');
  button.type = 'button';
  button.className = 'matrix-open-pair';
  button.dataset.matrixPair = value;
  button.setAttribute('aria-label', 'Open pair · ' + label);
  const pair = {entry, files: pairFiles, controls, map, attempt, button, value, row: row.element, mapCell: row.mapCell, cutoffs: {}};
  matrixPairs.push(pair);
  button.addEventListener('click', () => openMatrixPair(pair));

  function addCutoffAction(parent, kind) {
    const caption = parent.textContent;
    parent.textContent = '';
    const cutoffButton = cell(parent, 'button', caption);
    cutoffButton.type = 'button';
    cutoffButton.className = 'matrix-cutoff';
    cutoffButton.dataset.matrixPair = value;
    cutoffButton.dataset.matrixCutoff = kind;
    pair.cutoffs[kind] = cutoffButton;
    cutoffButton.setAttribute('aria-label', 'Open ' + kind + ' cutoff · ' + attemptLabel + ' · ' + caption);
    cutoffButton.addEventListener('click', () => openMatrixPair(pair, kind));
  }
  if (row.hasCombatCutoff)
    addCutoffAction(row.combatCell, 'combat');
  if (row.hasProductionCutoff)
    addCutoffAction(row.productionCell, 'production');
  return identity;
}

const matrixCutoffViews = {
  combat: {jump: combatViewer.jumpToSharedCutoff, heading: '#combat-title'},
  production: {jump: economyViewer.jumpToSharedCutoff, heading: '#economy-title'},
};

async function openMatrixPair(pair, kind, restore = null) {
  if (!pair || matrixPairs[Number(pair.value)] !== pair) return;
  const request = {pair, kind};
  pendingMatrixOpen = request;
  setMatrixRestore(restore);
  try {
    if (activeMatrixPair !== pair || matrixPair.value !== pair.value) {
      matrixPair.value = pair.value;
      if (!await loadMatrixPair()) return;
    }
    if (pendingMatrixOpen !== request || !pair.cutoffs[kind]) return;
    const view = matrixCutoffViews[kind];
    if (!view.jump()) return;
    matrixCutoffOrigin = kind;
    const heading = document.querySelector(view.heading);
    heading.tabIndex = -1;
    heading.focus();
  } finally {
    if (pendingMatrixOpen === request) pendingMatrixOpen = null;
  }
}

function matrixPairIdentity({entry, map}) {
  const hashes = entry.runs.map(run => run?.sha256);
  return hashes.every(hash => typeof hash === 'string' && sha256Pattern.test(hash))
    ? JSON.stringify([map, entry.seed, entry.status, ...hashes]) : null;
}

function matrixPairReference(pair) {
  const identity = pair && matrixPairIdentity(pair);
  return identity ? {identity, paths: pair.entry.runs.map(record => record.log)} : null;
}

function sameMatrixBatch(previous, current) {
  if (previous.controlsKey !== current.controlsKey) return false;
  if (previous.batchId && current.batchId) return previous.batchId === current.batchId;
  // Older exports can share a declared recording while its individual files sync.
  // With no declared recording, require the same complete set of pending map/seed pairs.
  if (previous.declared.size)
    return [...current.declared].some(identity => previous.declared.has(identity));
  return previous.pairKeys.size === current.pairKeys.size &&
    [...current.pairKeys].every(key => previous.pairKeys.has(key));
}

function updateMatrixRowVisibility() {
  let visible = 0;
  const total = matrixRows.children.length;
  const onlyNew = matrixNewOnly.checked && matrixUpdatePair !== null;
  for (const row of matrixRows.children) {
    row.hidden = (matrixMap.value !== '' && row.dataset.map !== matrixMap.value) ||
      (onlyNew && row.dataset.newRecording !== 'true');
    if (!row.hidden) ++visible;
  }
  const empty = !visible && total > 0;
  const message = empty ? 'No rows match the selected filters.'
    : visible === total ? '' : 'Showing ' + visible.toLocaleString() + ' of ' + total.toLocaleString() + ' rows.';
  if (matrixFilterStatus.textContent !== message)
    matrixFilterStatus.textContent = message;
  matrixClearFilters.hidden = !empty;
}

function revealMatrixRow(row) {
  if (!row.hidden) return;
  if (matrixMap.value !== row.dataset.map)
    matrixMap.value = '';
  if (matrixUpdatePair && row.dataset.newRecording !== 'true')
    matrixNewOnly.checked = false;
  updateMatrixRowVisibility();
}

matrixMap.addEventListener('change', updateMatrixRowVisibility);
matrixNewOnly.addEventListener('change', updateMatrixRowVisibility);
matrixClearFilters.addEventListener('click', () => {
  matrixMap.value = '';
  matrixNewOnly.checked = false;
  updateMatrixRowVisibility();
  (matrixMapFilter.hidden ? matrixSummary : matrixMap).focus();
});

function updateMatrixMapOptions(maps, preserveSelection) {
  const selected = preserveSelection && maps.has(matrixMap.value) ? matrixMap.value : '';
  const options = [...matrixMap.children].slice(1);
  if (options.length !== maps.size || options.some(option => !maps.has(option.value))) {
    matrixMap.replaceChildren();
    cell(matrixMap, 'option', 'All maps').value = '';
    for (const map of [...maps].sort())
      cell(matrixMap, 'option', map).value = map;
  }
  if (matrixMap.value !== selected) matrixMap.value = selected;
  matrixMapFilter.hidden = maps.size < 2;
}

function updateMatrixNotice(batchId, controls, pairKeys, maps, declared, identities) {
  const previous = previousMatrixCatalog;
  const recorded = new Set(identities.filter(Boolean));
  const current = {batchId, controlsKey: JSON.stringify(controls), pairKeys, declared};
  const sameBatch = previous && sameMatrixBatch(previous, current);
  const seen = sameBatch ? previous.seen : new Set(recorded);
  const added = [...recorded].filter(identity => !seen.has(identity));
  const priorNotice = sameBatch ? previous.notice : [];
  // A directory sync can omit a log even though its recording is still in the manifest.
  const notice = new Set(added.length ? added : [...priorNotice].filter(identity => declared.has(identity)));
  const unmarked = new Set([...notice].filter(identity => recorded.has(identity)));
  const count = unmarked.size;
  for (const identity of recorded) seen.add(identity);
  previousMatrixCatalog = {...current, seen, notice, noticeCount: count};

  matrixUpdatePair = null;
  for (const [index, pair] of matrixPairs.entries()) {
    // An archived alias can share the same recording. Mark the first row for that identity.
    if (!unmarked.delete(identities[index])) continue;
    pair.row.dataset.newRecording = 'true';
    cell(pair.mapCell, 'small', 'New recording').className = 'matrix-new-recording';
    pair.button.setAttribute('aria-description', 'New recording');
    matrixUpdatePair ??= pair;
  }
  matrixShowUpdates.hidden = !matrixUpdatePair;
  matrixNewFilter.hidden = !matrixUpdatePair || count === matrixRows.children.length;
  if (!sameBatch || !notice.size) matrixNewOnly.checked = false;
  updateMatrixMapOptions(maps, sameBatch);
  updateMatrixRowVisibility();
  if (added.length || count !== previous?.noticeCount) {
    matrixUpdates.textContent = count
      ? count + ' new recorded ' + (count === 1 ? 'pair' : 'pairs') + ' available.' : '';
    matrixShowUpdates.textContent = count === 1 ? 'Go to new pair' : 'Go to first new pair';
  }
}

matrixShowUpdates.addEventListener('click', () => {
  if (!matrixUpdatePair) return;
  pendingMatrixOpen = null;
  matrixOverview.open = true;
  revealMatrixRow(matrixUpdatePair.row);
  focusMatrixAction(matrixUpdatePair.button);
});

matrixFolder.addEventListener('click', () => {
  // Let the same directory be selected again after its manifest updates.
  matrixFolder.value = '';
});

matrixFolder.addEventListener('change', async () => {
  const version = ++matrixImportVersion;
  const files = new Map([...matrixFolder.files].map(file => [
    file.webkitRelativePath.slice(file.webkitRelativePath.indexOf('/') + 1), file,
  ]));
  if (!files.size) return;

  try {
    const manifest = files.get('summary.json');
    if (!manifest) throw new Error('Choose the matrix folder that contains summary.json.');
    const summary = JSON.parse(await manifest.text());
    if (summary?.version !== 1 || !Array.isArray(summary.pairs))
      throw new Error('Expected a version 1 matrix summary.');
    if (!summary.pairs.length)
      throw new Error('The matrix summary has no map and seed pairs.');
    const {batchId, retryOfSha256} = summary;
    const resumedMatrix = typeof retryOfSha256 === 'string' && /^[0-9a-f]{64}$/.test(retryOfSha256);
    if (batchId !== undefined && (typeof batchId !== 'string' || batchId.length !== 32 ||
        !/^[0-9a-f]+$/.test(batchId)))
      throw new Error('Invalid batch identifier in the matrix summary.');
    const pairKeys = new Set();
    const maps = new Set();
    for (const pair of summary.pairs) {
      if (typeof pair?.map !== 'string' || !/^[a-z0-9-]+\.oramap$/.test(pair.map) ||
          !Number.isInteger(pair.seed) || pair.seed < -(2 ** 31) || pair.seed >= 2 ** 31)
        throw new Error('The matrix summary has an invalid map filename or seed.');
      const key = pair.map + '/' + pair.seed;
      if (pairKeys.has(key))
        throw new Error('The matrix summary repeats map ' + pair.map + ' and seed ' + pair.seed + '.');
      pairKeys.add(key);
      maps.add(pair.map.replace(/\.oramap$/, ''));
    }
    if (summary.stopAtObjectives !== undefined && typeof summary.stopAtObjectives !== 'boolean')
      throw new Error('Invalid objective-stopping setting in the matrix summary.');
    const difficulty = summary.difficulty === undefined ? 'classic-normal' : summary.difficulty;
    if (!classicDifficultyLabels.has(difficulty) ||
        (summary.opponent === 'observatory-fixed' && difficulty !== 'classic-normal'))
      throw new Error('Invalid Classic difficulty in the matrix summary.');
    const bot = summary.bot === undefined ? 'rush' : summary.bot;
    if (!botProfiles.includes(bot) || (summary.opponent === 'observatory-fixed' && bot !== 'rush'))
      throw new Error('Invalid recorded bot profile in the matrix summary.');
    const {intervals, opponent, isolatedBotRandom, maxTicks} = summary;
    if (intervals !== undefined && (!Array.isArray(intervals) || intervals.length !== 2 ||
        intervals.some(interval => !Number.isSafeInteger(interval) || interval < 1) || intervals[0] === intervals[1]))
      throw new Error('The matrix summary has invalid bot intervals.');
    if (opponent !== undefined && (typeof opponent !== 'string' || !opponent.trim()))
      throw new Error('The matrix summary has an invalid opponent.');
    if (isolatedBotRandom !== undefined && typeof isolatedBotRandom !== 'boolean')
      throw new Error('The matrix summary has an invalid bot random stream setting.');
    if (maxTicks !== undefined && (!Number.isSafeInteger(maxTicks) || maxTicks < 0))
      throw new Error('The matrix summary has an invalid simulation tick limit.');
    const controls = {bot, difficulty, stopAtObjectives: summary.stopAtObjectives ?? false,
      intervals, opponent, isolatedBotRandom, maxTicks};
    const copiedArchives = new Map();
    for (const entry of summary.pairs) {
      if (entry.pendingArchive === undefined) continue;
      copiedArchives.set(entry, await inspectCopiedArchive(entry, files, controls));
      if (version !== matrixImportVersion) return;
    }
    if (version !== matrixImportVersion) return;

    const focus = document.activeElement?.dataset;
    const focusedPair = matrixPairs[Number(focus?.matrixPair)];
    const focusReference = matrixPairReference(focusedPair);
    const opening = pendingMatrixOpen;
    const openingReference = opening && globalThis.crypto?.subtle ? matrixPairReference(opening.pair) : null;
    const verified = activeMatrixPair?.checksumsVerified;
    const restore = verified && (opening || matrixPair.value === activeMatrixPair.value)
      ? {reference: matrixPairReference(activeMatrixPair), origin: matrixCutoffOrigin} : pendingMatrixRestore;
    ++matrixVersion;
    pendingMatrixOpen = null;
    setActiveMatrixPair(null);
    matrixPairs = [];
    matrixRows.replaceChildren();
    matrixPair.replaceChildren();
    cell(matrixPair, 'option', 'Choose a pair').value = '';
    const declared = new Set();
    for (const entry of summary.pairs) {
      const map = entry.map.replace(/\.oramap$/, '');
      function add(attempt, label) {
        const identity = addMatrixPair(attempt, map, label, files, controls);
        if (identity) declared.add(identity);
      }
      const diagnostics = Array.isArray(entry.priorFailures)
        ? entry.priorFailures.filter(error => typeof error === 'string' && error.trim()) : [];
      for (const [index, error] of diagnostics.entries())
        add({status: 'failed', seed: entry.seed, error}, 'Prior failure ' + (index + 1));
      const hasLogs = attempt => attempt?.status === 'incomplete' && Array.isArray(attempt.runs);
      const source = hasLogs(entry.sourceAttempt);
      const first = hasLogs(entry.firstAttempt);
      const firstFailed = entry.firstAttempt?.status === 'failed' && typeof entry.firstAttempt.error === 'string';
      const retryFailed = typeof entry.retryError === 'string';
      const hasPairFiles = runs => Array.isArray(runs) && runs.length === 2 && runs.every(run => files.has(run?.log));
      const archivedFallback = retryFailed && first && hasPairFiles(entry.firstAttempt.runs) &&
        !(entry.status === 'incomplete' && hasPairFiles(entry.runs));
      const earlier = Array.isArray(entry.earlierAttempts) ? entry.earlierAttempts : [];
      for (const [index, archived] of earlier.entries()) {
        if (hasLogs(archived))
          add({...archived, seed: entry.seed}, 'Earlier attempt ' + (index + 1));
      }
      if (source)
        add({...entry.sourceAttempt, seed: entry.seed}, 'Source attempt');
      const copied = copiedArchives.get(entry);
      if (copied?.archive)
        add(copied.archive, 'Copied archive');
      else if (copied?.error)
        add({seed: entry.seed, status: 'pending', error: copied.error}, 'Copied archive');
      if (first && (!retryFailed || archivedFallback)) {
        add({...entry.firstAttempt, seed: entry.seed, retryError: entry.retryError}, 'First attempt');
      }
      if (firstFailed)
        add({status: 'failed', seed: entry.seed, error: entry.firstAttempt.error}, 'First attempt');
      if (!archivedFallback || entry.status !== 'incomplete') {
        const attempt = retryFailed && entry.status === 'incomplete' ? 'First attempt'
          : source || copied?.archive || first || firstFailed || earlier.length || resumedMatrix ? 'Retry' : '';
        add({...entry, retryError: archivedFallback ? undefined : entry.retryError}, attempt);
      }
    }
    matrixPair.value = '';
    matrixPicker.hidden = !matrixPairs.length;
    matrixOverview.hidden = !matrixRows.children.length;
    matrixContext.textContent = [
      classicDifficultyLabels.get(difficulty),
      'Recorded bot ' + bot,
      summary.stopAtObjectives === true ? 'Stop at objectives' : '',
      typeof summary.opponent === 'string' ? 'Opponent ' + summary.opponent : '',
      Number.isSafeInteger(summary.maxTicks) && summary.maxTicks > 0 ? 'Tick limit ' + summary.maxTicks.toLocaleString() : '',
      Number.isSafeInteger(summary.requestedCheckpointTicks) && summary.requestedCheckpointTicks >= 25
        ? 'Checkpoint request ' + summary.requestedCheckpointTicks.toLocaleString() + ' ticks' : '',
    ].filter(Boolean).join(' · ');
    matrixStatus.textContent = matrixPairs.length
      ? matrixPairs.length + ' recorded ' + (matrixPairs.length === 1 ? 'pair' : 'pairs') + ' available.'
      : 'This folder has no recorded pairs with both logs.';

    const identities = matrixPairs.map(matrixPairIdentity);
    updateMatrixNotice(batchId, controls, pairKeys, maps, declared, identities);
    if (!focusedPair && !openingReference && !restore?.reference) return;
    const matchingPair = reference => {
      if (!reference) return null;
      const matches = matrixPairs.filter((_, index) => identities[index] === reference.identity);
      if (matches.length === 1) return matches[0];

      // Identical recordings can be listed as separate archives. Use their paths
      // to restore the same row when the verified bytes alone cannot identify it.
      const samePaths = matches.filter(pair =>
        pair.entry.runs.every((record, index) => record.log === reference.paths[index]));
      return samePaths.length === 1 ? samePaths[0] : null;
    };
    if (focusedPair) {
      const replacement = matchingPair(focusReference);
      const target = replacement && !replacement.row.hidden
        ? replacement.cutoffs[focus.matrixCutoff] ?? replacement.button : matrixSummary;
      focusMatrixAction(target);
    }
    const openPair = matchingPair(openingReference);
    if (openPair) {
      await openMatrixPair(openPair, opening.kind, restore);
      return;
    }
    if (restore?.reference) {
      setMatrixRestore(restore);
      const pair = matchingPair(restore.reference);
      if (pair) {
        matrixPair.value = pair.value;
        if (await loadMatrixPair(true) && activeMatrixPair === pair)
          matrixCutoffOrigin = restore.origin;
      } else {
        matrixStatus.textContent += ' The previous comparison is still shown.';
      }
    }
  } catch (failure) {
    if (version === matrixImportVersion) {
      matrixStatus.textContent = failure.message +
        (matrixRows.children.length ? ' The previous batch is still available.' : '');
    }
  }
});

function checkMatrixControls(entry, loaded, controls) {
  if (loaded.some((run, index) => run.setup.seed !== entry.seed ||
      run.setup.mapUid !== entry.runs[index].mapUid || run.setup.botTickInterval !== entry.runs[index].interval))
    throw new Error('The logs do not match the matrix seed, map, or bot intervals.');
  if (loaded.some(run => (run.setup.stopAtObjectives ?? false) !== controls.stopAtObjectives))
    throw new Error('The objective-stopping setting differs from the matrix summary.');
  if (loaded.some(run => run.setup.difficulty !== controls.difficulty))
    throw new Error('The Classic difficulty differs from the matrix summary.');
  if (loaded.some(run => (run.setup.botType ?? 'rush') !== controls.bot))
    throw new Error('The recorded bot profile differs from the matrix summary.');
  if (controls.intervals && entry.runs.some((record, index) => record.interval !== controls.intervals[index]))
    throw new Error('The pair intervals differ from the matrix summary.');
  if (controls.opponent !== undefined && loaded.some(run => run.setup.opponent !== controls.opponent + '/russia/2'))
    throw new Error('The opponent differs from the matrix summary.');
  if (controls.isolatedBotRandom !== undefined) {
    const expected = controls.isolatedBotRandom ? -entry.seed - 1 : undefined;
    if (loaded.some(run => run.setup.botRandomSeed !== expected))
      throw new Error('The bot random stream differs from the matrix summary.');
  }
  if (controls.maxTicks !== undefined && loaded.some(({observation}) => !observation ||
      (observation.tickLimit ?? 0) !== controls.maxTicks ||
      (observation.stopReason === 'tick_limit' && observation.observedThroughTick !== controls.maxTicks) ||
      (controls.maxTicks > 0 && observation.observedThroughTick > controls.maxTicks)))
    throw new Error('The simulation tick limit differs from the matrix summary.');
}

function checkMatrixTiming(entry, loaded) {
  const followUps = loaded.map((run, index) => {
    const record = entry.runs[index];
    const attack = firstTick(run, 'attack_order');
    const observation = run.observation;
    const recorded = record.observation;
    if (!observation || !recorded || ['observedThroughTick', 'stopReason', 'exact', 'tickLimit']
      .some(field => observation[field] !== recorded[field]))
      throw new Error('The observation endpoints differ from the matrix summary.');
    const step = run.setup.timestepMs;
    if (!Number.isSafeInteger(step) || step <= 0 || record.firstAttackTick !== attack ||
        record.firstAttackMs !== (attack === null ? null : attack * step))
      throw new Error('The first attack times differ from the matrix summary.');
    return attack === null || !run.combatTimeline ? null : (observation.observedThroughTick - attack) * step;
  });
  const cutoff = followUps.includes(null) ? null : Math.min(...followUps);
  if (cutoff !== entry.commonFollowUpMs)
    throw new Error('The shared cutoff differs from the matrix summary.');
  if (Object.hasOwn(entry, 'commonProductionMs')) {
    const production = loaded.every(run => run.economy)
      ? Math.min(...loaded.map(run => run.observation.observedThroughTick * run.setup.timestepMs))
      : null;
    if (production !== entry.commonProductionMs)
      throw new Error('The shared production cutoff differs from the matrix summary.');
  }
}

function checkMatrixOutcome(entry, loaded, controls) {
  const observations = loaded.map(run => run.observation);
  if (entry.status === 'completed' && observations.some(observation => !observation.exact))
    throw new Error('A completed pair needs exact observation endpoints.');
  if (observations.some(observation => plannedStops.has(observation.stopReason) && !observation.exact))
    throw new Error('A planned stop needs an exact observation endpoint.');

  const completed = observations.every(({stopReason}) => controls.opponent === 'observatory-fixed'
    ? stopReason === 'tick_limit' : plannedStops.has(stopReason));
  if (completed !== (entry.status === 'completed'))
    throw new Error('The pair status differs from the recorded stop reasons.');
}

async function readMatrixRun(file, record) {
  if (record.sha256 === undefined)
    return {run: validateRun(JSON.parse(await file.text())), checksumVerified: false};
  if (typeof record.sha256 !== 'string' || !sha256Pattern.test(record.sha256))
    throw new Error('Invalid SHA-256 checksum for ' + file.name + '.');
  if (!globalThis.crypto?.subtle)
    return {run: validateRun(JSON.parse(await file.text())), checksumVerified: false};

  const bytes = await file.arrayBuffer();
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  const actual = Array.from(hash, byte => byte.toString(16).padStart(2, '0')).join('');
  if (actual !== record.sha256)
    throw new Error('SHA-256 checksum differs for ' + file.name + '.');
  return {run: validateRun(JSON.parse(new TextDecoder().decode(bytes))), checksumVerified: true};
}

function checkMatrixRuns(entry, loaded, controls) {
  checkMatrixControls(entry, loaded, controls);
  const differences = runControlDifferences(...loaded);
  if (differences.length)
    throw new Error('The pair uses different recorded controls: ' + differences.join(', ') + '.');
  checkMatrixTiming(entry, loaded);
  checkMatrixOutcome(entry, loaded, controls);
}

async function inspectCopiedArchive(entry, files, controls) {
  const archive = {...entry.pendingArchive, seed: entry.seed};
  const records = archive.runs;
  if (archive.status !== 'incomplete' || typeof entry.directory !== 'string' ||
      !/^pair-[0-9]{3,}$/.test(entry.directory) || !controls.intervals || !Array.isArray(records) ||
      records.length !== 2 || records.some(record => typeof record?.log !== 'string' ||
        typeof record.sha256 !== 'string' || !sha256Pattern.test(record.sha256)))
    return {error: 'Invalid copied archive metadata.'};

  const paths = records.map(record => record.log);
  const directory = paths[0].split('/')[1];
  if (!/^(?:source-attempt|earlier-attempt-[0-9]{3,})$/.test(directory ?? '') ||
      paths.some((path, index) => path !==
        entry.directory + '/' + directory + '/interval-' + controls.intervals[index] + '.json'))
    return {error: 'Copied archive paths do not match this pair.'};

  const published = [...(Array.isArray(entry.earlierAttempts) ? entry.earlierAttempts : []),
    entry.sourceAttempt, entry.firstAttempt, entry];
  if (published.some(attempt => Array.isArray(attempt?.runs) && attempt.runs.length === paths.length &&
      attempt.runs.every((record, index) => record?.log === paths[index])))
    return null;

  if (!paths.every(path => files.has(path)))
    return {error: 'Both copied logs are needed to verify this archive.'};
  if (!globalThis.crypto?.subtle)
    return {error: 'Checksum verification is unavailable in this browser.'};

  try {
    const results = await Promise.all(records.map(record => readMatrixRun(files.get(record.log), record)));
    if (!results.every(result => result.checksumVerified))
      throw new Error('Both copied logs require verified checksums.');
    checkMatrixRuns(archive, results.map(result => result.run), controls);
    return {archive};
  } catch (failure) {
    return {error: 'Could not verify the copied archive. ' + failure.message};
  }
}

async function loadMatrixPair(preserveView = false) {
  if (!matrixPair.value) {
    setActiveMatrixPair(null);
    for (const index of loadVersions.keys()) ++loadVersions[index];
    matrixStatus.textContent = '';
    return;
  }
  const pair = matrixPairs[Number(matrixPair.value)];
  if (!pair) return;
  const {entry, files, controls, attempt} = pair;
  const versions = loadVersions.map((_, index) => ++loadVersions[index]);
  const version = matrixVersion;
  const loadingMessage = 'Loading recorded pair…';
  matrixStatus.textContent = loadingMessage;
  const isCurrent = () => version === matrixVersion && versions.every((value, index) => value === loadVersions[index]);
  const canReport = () => matrixStatus.textContent === loadingMessage;

  try {
    const results = await Promise.all(files.map((file, index) => readMatrixRun(file, entry.runs[index])));
    const loaded = results.map(result => result.run);
    if (!isCurrent()) return;
    checkMatrixRuns(entry, loaded, controls);
    for (const [index, run] of loaded.entries()) {
      runs[index] = run;
      inputs[index].value = '';
      loadErrors[index] = '';
    }
    usingExample = [false, false];
    setActiveMatrixPair(pair);
    incompletePair = entry.status === 'incomplete';
    pair.checksumsVerified = results.every(result => result.checksumVerified);
    const retryStatus = typeof entry.retryError === 'string' ? 'Retry failed. Showing the first attempt. ' : '';
    pair.statusMessage = (attempt ? attempt + '. ' : '') + (incompletePair ? 'Incomplete pair. ' : '') + retryStatus +
      'Loaded ' + files.map(file => file.name).join(' and ') + '.' +
      (pair.checksumsVerified ? ' Log checksums verified.' :
        entry.runs.some(record => record.sha256) && !globalThis.crypto?.subtle
          ? ' Checksum verification unavailable in this browser.' : '');
    if (canReport()) matrixStatus.textContent = pair.statusMessage;
    if (!preserveView || !pair.checksumsVerified) render();
    return true;
  } catch (failure) {
    if (isCurrent()) {
      matrixPair.value = activeMatrixPair?.value ?? '';
      if (canReport())
        matrixStatus.textContent = 'Could not load the pair. ' + failure.message + ' The previous comparison is still shown.';
    }
  }
}
matrixPair.addEventListener('change', () => {
  if (matrixPair.value) return openMatrixPair(matrixPairs[Number(matrixPair.value)]);
  pendingMatrixOpen = null;
  return loadMatrixPair();
});

document.querySelector('#reset').addEventListener('click', () => {
  pendingMatrixOpen = null;
  if (matrixPair.value) matrixStatus.textContent = '';
  matrixPair.value = '';
  setActiveMatrixPair(null);
  inputs.forEach((input, index) => {
    ++loadVersions[index];
    input.value = '';
    runs[index] = samples[index];
    loadErrors[index] = '';
  });
  usingExample = [true, true];
  incompletePair = false;
  render();
});

render();
