const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { resolve } = require('node:path');
const vm = require('node:vm');

function loadCase() {
  const context = vm.createContext({ App: { state: { mode: 'demo' } } });
  context.window = context;
  const folder = resolve(__dirname, '../../prototypes/web-ui');
  for (const file of ['analysis.js', 'map.js', 'evidence.js']) {
    vm.runInContext(readFileSync(resolve(folder, file), 'utf8'), context, { filename: file });
  }
  return context;
}

test('each question links to records with file provenance', () => {
  const { Analysis, Evidence, CaseFilePreviews } = loadCase();
  const records = new Map(Analysis.events.map(event => [event.id, event]));
  assert.equal(Analysis.questions.length, 8);
  for (const question of Analysis.questions) {
    assert.ok(question.events.length);
    for (const id of question.events) {
      const event = records.get(id);
      assert.ok(event && event.locator && CaseFilePreviews[event.path], id);
    }
  }
  assert.equal(Evidence.getSummary().fileCount, new Set(Analysis.events.map(e => e.path)).size);
});

test('flight segment endpoints match original file rows across the observation gap', () => {
  const { FlightMap, CaseFilePreviews, Analysis } = loadCase();
  const segments = FlightMap.getSegments();
  assert.equal(segments.length, 2);
  assert.equal(segments[1][0].seconds - segments[0].at(-1).seconds, 102);
  const path = 'aircraft/logs/flight_001.csv';
  const lines = CaseFilePreviews[path].split('\n');
  const endpoints = segments.flatMap(s => [s[0], s.at(-1)]);
  for (const { time, east, north } of endpoints) {
    const event = Analysis.events.find(e => e.time === time && e.path === path);
    assert.ok(event, time);
    const line = Number(event.locator.replace('line ', ''));
    const fields = lines[line - 1].split(',');
    assert.equal(fields[0], time);
    assert.equal(Number(fields[5]), east);
    assert.equal(Number(fields[6]), north);
  }
});

test('a new local case starts without demo files or positions', () => {
  const { App, Evidence, FlightMap } = loadCase();
  App.state.mode = 'local';
  assert.equal(Evidence.getSummary().fileCount, 0);
  assert.equal(Evidence.getSummary().sourceCount, 0);
  assert.equal(FlightMap.getSegments().length, 0);
});
