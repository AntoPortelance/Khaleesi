import { api } from './api.js';
import { openTestDialog } from './dialogs.js';
import { formatValue } from './format.js';
import { outline } from './graphs.js';

const byId = (id) => document.getElementById(id);
const SVG_NS = 'http://www.w3.org/2000/svg';
const WIDTH = 300;
const HEIGHT = 100;
// More points than this are not visible on a graph; the CSV keeps every one.
const MAX_DRAWN_POINTS = 1500;

function svg(tag, attributes) {
  const element = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  return element;
}

function text(tag, className, content) {
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = content;
  return element;
}

const pad = (number) => String(number).padStart(2, '0');

/** "45 s", "3 min 05 s", "1 h 02 min". */
export function formatDuration(ms) {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ${pad(seconds % 60)} s`;
  return `${Math.floor(minutes / 60)} h ${pad(minutes % 60)} min`;
}

function durationOf(test, now = Date.now()) {
  const end = test.ended_at ? Date.parse(test.ended_at) : now;
  return end - Date.parse(test.started_at);
}

function defaultName() {
  const now = new Date();
  const date = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  return `Test ${date} ${pad(now.getHours())}:${pad(now.getMinutes())}`;
}

/** Keeps one point in every few, so that a long test still draws quickly. */
function thin(points) {
  if (points.length <= MAX_DRAWN_POINTS) return points;
  const step = points.length / MAX_DRAWN_POINTS;
  const kept = [];
  for (let index = 0; index < points.length; index += step) kept.push(points[Math.floor(index)]);
  kept.push(points.at(-1));
  return kept;
}

/** The "Start test" / "Stop test" button of the top bar, with the time since the start. */
export class RecordingControl {
  constructor(state, { attempt, onChange }) {
    this.state = state;
    this.attempt = attempt;
    this.onChange = onChange;
    this.button = byId('test-toggle');
    this.badge = byId('recording');
    this.button.addEventListener('click', () => this.toggle());
    window.setInterval(() => this.renderClock(), 1000);
  }

  async toggle() {
    const open = this.state.openTest();
    let test;
    if (open) {
      this.button.disabled = true;
      test = await this.attempt(() => api.stopTest(open.id));
    } else {
      test = await openTestDialog({ name: defaultName(), save: (name) => api.startTest(name) });
    }
    // The server's event may come later: show the change right away.
    if (test?.id) this.onChange({ type: open ? 'test_stopped' : 'test_started', test });
    this.render();
  }

  render() {
    const open = this.state.openTest();
    this.button.disabled = !this.state.online;
    this.button.textContent = open ? 'Stop test' : 'Start test';
    this.button.classList.toggle('button-danger', Boolean(open));
    this.badge.hidden = !open;
    this.renderClock();
  }

  renderClock() {
    const open = this.state.openTest();
    if (!open) return;
    // The name is in the tooltip: the top bar has little room left for the tabs.
    this.badge.textContent = `Recording · ${formatDuration(durationOf(open))}`;
    this.badge.title = `${open.name}, started by ${open.operator} at ${new Date(open.started_at).toLocaleString()}`;
  }
}

/** The "Recorded tests" part of data tabs: the list of tests and the graphs of one of them. */
export class RecordedTestsView {
  constructor(state, { attempt }) {
    this.state = state;
    this.attempt = attempt;
    this.rows = byId('tests-rows');
    this.detail = byId('test-detail');
    this.shownId = null;
    this.rows.addEventListener('click', (event) => {
      const view = event.target.closest('[data-view]');
      if (view) this.open(Number(view.dataset.view));
    });
    byId('test-detail-close').addEventListener('click', () => this.close());
    window.setInterval(() => this.renderOpenDuration(), 1000);
  }

  render() {
    const tests = this.state.tests;
    byId('tests-empty').hidden = tests.length > 0;
    byId('tests-table').hidden = tests.length === 0;
    this.rows.replaceChildren(...tests.map((test) => this.createRow(test)));
  }

  createRow(test) {
    const row = document.createElement('tr');
    row.dataset.id = test.id;
    row.classList.toggle('row-selected', test.id === this.shownId);
    const name = text('td', 'cell-name', test.name);
    if (!test.ended_at) name.append(text('span', 'tag tag-recording', 'Recording'));
    const duration = text('td', 'numeric cell-duration', formatDuration(durationOf(test)));
    const actions = document.createElement('td');
    actions.className = 'cell-actions';
    const view = text('button', 'button', 'View');
    view.type = 'button';
    view.dataset.view = test.id;
    const csv = text('a', 'button button-ghost', 'CSV');
    csv.href = api.testExportUrl(test.id);
    csv.download = '';
    actions.append(view, csv);
    row.append(
      name,
      text('td', '', test.operator),
      text('td', '', new Date(test.started_at).toLocaleString()),
      duration,
      actions,
    );
    return row;
  }

  renderOpenDuration() {
    const open = this.state.openTest();
    const cell = open && this.rows.querySelector(`tr[data-id="${open.id}"] .cell-duration`);
    if (cell) cell.textContent = formatDuration(durationOf(open));
  }

  /** A test that stops while its graphs are shown is reloaded, to show its last values. */
  testChanged(test) {
    this.render();
    if (test.id === this.shownId && test.ended_at) this.open(test.id);
  }

  async open(testId) {
    this.shownId = testId;
    this.render();
    const body = await this.attempt(() => api.testReadings(testId));
    if (!body || this.shownId !== testId) return;
    const { test, series, truncated } = body;
    byId('test-detail-title').textContent = test.name;
    const status = test.ended_at
      ? formatDuration(durationOf(test))
      : 'still recording, values up to now';
    byId('test-detail-meta').textContent =
      `${test.operator}, ${new Date(test.started_at).toLocaleString()}, ${status}` +
      (truncated ? '. Only the start is shown: download the CSV for the rest.' : '.');
    byId('test-export').href = api.testExportUrl(test.id);
    const empty = byId('test-detail-empty');
    empty.hidden = series.length > 0;
    empty.textContent = 'No value was stored during this test. Is the acquisition running?';
    const start = Date.parse(test.started_at) / 1000;
    const lastPoint = Math.max(start, ...series.map((item) => item.points.at(-1)?.[0] ?? start));
    const end = test.ended_at ? Date.parse(test.ended_at) / 1000 : lastPoint;
    byId('test-graphs').replaceChildren(
      ...series.map((item) => this.createGraph(item, start, Math.max(end, start + 1))),
    );
    this.detail.hidden = false;
    this.detail.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  close() {
    this.shownId = null;
    this.detail.hidden = true;
    this.render();
  }

  /** One graph per sensor, from the start to the end of the test. Times are epoch seconds. */
  createGraph(series, start, end) {
    const digital = series.kind === 'digital';
    const sensor = this.state.sensors.get(series.sensor_id);
    const format = {
      kind: series.kind ?? 'analog',
      unit: series.unit,
      decimals: series.decimals,
    };
    const values = series.points.map(([, value]) => value);
    let low = digital ? 0 : Math.min(...values);
    let high = digital ? 1 : Math.max(...values);
    if (high - low < 1e-9) {
      low -= 1;
      high += 1;
    }
    const margin = (high - low) * 0.08;
    const x = (time) => ((time - start) / (end - start)) * WIDTH;
    const y = (value) => HEIGHT - ((value - (low - margin)) / (high - low + 2 * margin)) * HEIGHT;

    const plot = svg('svg', {
      class: 'graph-plot',
      viewBox: `0 0 ${WIDTH} ${HEIGHT}`,
      preserveAspectRatio: 'none',
      'aria-hidden': 'true',
    });
    for (const level of [25, 50, 75]) {
      plot.append(svg('line', { class: 'graph-grid', x1: 0, y1: level, x2: WIDTH, y2: level }));
    }
    plot.append(
      svg('path', {
        class: 'graph-line',
        fill: 'none',
        d: outline(thin(series.points), x, y, digital),
      }),
    );

    const head = document.createElement('header');
    head.className = 'graph-head';
    const name = text('h3', 'graph-name', series.name);
    if (!sensor) name.title = 'This sensor has since been removed or renamed';
    const extent = digital
      ? 'ON / OFF'
      : `${formatValue(format, Math.min(...values))} – ${formatValue(format, Math.max(...values))}`;
    head.append(name, text('span', 'muted', `${series.points.length} values`));

    const axis = document.createElement('div');
    axis.className = 'graph-axis';
    axis.append(
      text('span', '', '0 s'),
      text('span', '', extent),
      text('span', '', formatDuration((end - start) * 1000)),
    );

    const card = document.createElement('article');
    card.className = 'graph-card';
    card.append(head, plot, axis);
    return card;
  }
}
