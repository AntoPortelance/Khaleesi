import { describeReading, formatValue } from './format.js';

const byId = (id) => document.getElementById(id);

/** How much time a graph shows. */
export const WINDOW_MS = 5 * 60 * 1000;
// A sensor is read about 10 times per second; five points per second draw the same curve.
const MIN_GAP_MS = 200;
const DRAW_EVERY_MS = 500;
const WIDTH = 300;
const HEIGHT = 100;
const SVG_NS = 'http://www.w3.org/2000/svg';
const STORAGE_PREFIX = 'khaleesi.graphs.';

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

/** The outline of a curve. A missing value (null) breaks the line; digital signals step. */
export function outline(points, x, y, digital) {
  let path = '';
  let drawing = false;
  for (const [time, value] of points) {
    if (value === null) {
      drawing = false;
      continue;
    }
    const px = x(time).toFixed(1);
    const py = y(value).toFixed(1);
    if (!drawing) path += `M${px} ${py}`;
    else path += digital ? `H${px}V${py}` : `L${px} ${py}`;
    drawing = true;
  }
  return path;
}

/**
 * Visualization tabs: graphs of the last 5 minutes of the sensors chosen on the tab.
 *
 * The readings come from the same sensor_readings events as every other view. They are kept
 * here for 5 minutes whatever tab is shown, so a graph is already filled when it is opened.
 */
export class GraphsView {
  constructor(state) {
    this.state = state;
    this.tabId = null;
    this.sensorIds = [];
    this.history = new Map();
    this.cards = new Map();
    this.lastDraw = 0;
    this.container = byId('graph-cards');
    this.form = byId('graph-form');
    this.select = byId('graph-sensor');

    byId('graph-add').addEventListener('click', () => this.openForm());
    byId('graph-cancel').addEventListener('click', () => this.closeForm());
    byId('graph-clear').addEventListener('click', () => this.setSensorIds([]));
    this.form.addEventListener('submit', (event) => {
      event.preventDefault();
      if (this.select.value) this.setSensorIds([...this.sensorIds, this.select.value]);
      this.closeForm();
    });
    this.container.addEventListener('click', (event) => {
      const remove = event.target.closest('.graph-remove');
      if (remove) this.setSensorIds(this.sensorIds.filter((id) => id !== remove.dataset.id));
    });
  }

  /** Keeps the readings of one event. Called for every event, whatever tab is shown. */
  record(event) {
    const now = Date.now();
    for (const reading of event.readings) {
      const valid = typeof reading.value === 'number';
      let points = this.history.get(reading.id);
      if (!points) this.history.set(reading.id, (points = []));
      const last = points.at(-1);
      if (valid && last && last[1] !== null && now - last[0] < MIN_GAP_MS) continue;
      // One empty point is enough to break the line while the sensor gives no value.
      if (!valid && last && last[1] === null) continue;
      points.push([now, valid ? reading.value : null]);
      while (points.length && points[0][0] < now - WINDOW_MS) points.shift();
    }
  }

  /** Shows the graphs chosen for a tab. */
  show(tabId) {
    this.tabId = tabId;
    this.sensorIds = this.loadSaved().filter((id) => this.state.sensors.has(id));
    for (const id of [...this.history.keys()]) {
      if (!this.state.sensors.has(id)) this.history.delete(id);
    }
    this.rebuild();
  }

  loadSaved() {
    try {
      const saved = JSON.parse(window.localStorage.getItem(STORAGE_PREFIX + this.tabId));
      return Array.isArray(saved) ? saved : [];
    } catch {
      return [];
    }
  }

  setSensorIds(ids) {
    this.sensorIds = ids;
    try {
      window.localStorage.setItem(STORAGE_PREFIX + this.tabId, JSON.stringify(ids));
    } catch {
      // The choice is only forgotten on reload.
    }
    this.rebuild();
  }

  rebuild() {
    this.cards.clear();
    this.container.replaceChildren(
      ...this.sensorIds.map((id) => this.createCard(this.state.sensors.get(id))),
    );
    const noSensors = this.state.sensors.size === 0;
    byId('graph-empty').hidden = this.sensorIds.length > 0;
    byId('graph-empty').textContent = noSensors
      ? 'No sensors yet. Add them on a control tab.'
      : 'No graph yet. Choose “Add graph” to follow a sensor.';
    byId('graph-add').disabled = noSensors || this.sensorIds.length === this.state.sensors.size;
    byId('graph-clear').disabled = this.sensorIds.length === 0;
    this.renderLive(true);
  }

  openForm() {
    const free = [...this.state.sensors.values()]
      .filter((sensor) => !this.sensorIds.includes(sensor.id))
      .sort((a, b) => this.tabIndex(a) - this.tabIndex(b) || a.name.localeCompare(b.name));
    this.select.replaceChildren(
      ...free.map((sensor) => {
        const tab = this.state.tab(sensor.tab_id);
        return new Option(tab ? `${sensor.name} · ${tab.name}` : sensor.name, sensor.id);
      }),
    );
    this.form.hidden = false;
    this.select.focus();
  }

  closeForm() {
    this.form.hidden = true;
  }

  tabIndex(sensor) {
    return this.state.tabs.findIndex((tab) => tab.id === sensor.tab_id);
  }

  createCard(sensor) {
    const card = document.createElement('article');
    card.className = 'graph-card';

    const value = text('span', 'graph-value', '');
    const remove = text('button', 'graph-remove', '×');
    remove.type = 'button';
    remove.dataset.id = sensor.id;
    remove.setAttribute('aria-label', `Remove the graph of ${sensor.name}`);
    const side = document.createElement('div');
    side.className = 'graph-side';
    side.append(value, remove);
    const head = document.createElement('header');
    head.className = 'graph-head';
    head.append(text('h3', 'graph-name', sensor.name), side);

    const plot = svg('svg', {
      class: 'graph-plot',
      viewBox: `0 0 ${WIDTH} ${HEIGHT}`,
      preserveAspectRatio: 'none',
      'aria-hidden': 'true',
    });
    const range = svg('rect', { class: 'graph-range', x: 0, y: 0, width: WIDTH, height: 0 });
    plot.append(range);
    for (const y of [25, 50, 75]) {
      plot.append(svg('line', { class: 'graph-grid', x1: 0, y1: y, x2: WIDTH, y2: y }));
    }
    const line = svg('path', { class: 'graph-line', fill: 'none', d: '' });
    plot.append(line);

    const extent = text('span', '', '');
    const axis = document.createElement('div');
    axis.className = 'graph-axis';
    axis.append(text('span', '', '−5 min'), extent, text('span', '', 'now'));

    card.append(head, plot, axis);
    this.cards.set(sensor.id, { sensor, value, range, line, extent });
    return card;
  }

  /** Values follow every reading; the curves are redrawn twice per second. */
  renderLive(force = false) {
    const now = Date.now();
    const drawCurves = force || now - this.lastDraw >= DRAW_EVERY_MS;
    if (drawCurves) this.lastDraw = now;
    for (const [id, card] of this.cards) {
      const sensor = this.state.sensors.get(id);
      if (!sensor) continue;
      const reading = this.state.live.get(id);
      card.value.textContent = formatValue(sensor, reading?.value);
      card.value.dataset.tone = describeReading(reading).tone;
      if (drawCurves) this.drawCurve(card, sensor, now);
    }
  }

  drawCurve(card, sensor, now) {
    const digital = sensor.kind === 'digital';
    const start = now - WINDOW_MS;
    const points = (this.history.get(sensor.id) ?? []).filter(([time]) => time >= start);
    const values = points.map(([, value]) => value).filter((value) => value !== null);

    // The scale always includes the normal range, so that an excursion stands out.
    let low = digital ? 0 : Math.min(...values, sensor.min ?? Infinity);
    let high = digital ? 1 : Math.max(...values, sensor.max ?? -Infinity);
    if (!Number.isFinite(low) || !Number.isFinite(high)) {
      low = 0;
      high = 1;
    }
    if (high - low < 1e-9) {
      low -= 1;
      high += 1;
    }
    const margin = (high - low) * 0.08;
    low -= margin;
    high += margin;

    const x = (time) => ((time - start) / WINDOW_MS) * WIDTH;
    const y = (value) => HEIGHT - ((value - low) / (high - low)) * HEIGHT;
    card.line.setAttribute('d', outline(points, x, y, digital));

    const hasRange = !digital && (sensor.min !== null || sensor.max !== null);
    const top = hasRange && sensor.max !== null ? y(sensor.max) : 0;
    const bottom = hasRange && sensor.min !== null ? y(sensor.min) : HEIGHT;
    card.range.setAttribute('y', top.toFixed(1));
    card.range.setAttribute('height', hasRange ? Math.max(bottom - top, 0).toFixed(1) : 0);

    if (digital || values.length === 0) {
      card.extent.textContent = digital ? 'ON / OFF' : '';
    } else {
      const unit = sensor.unit ? ` ${sensor.unit}` : '';
      const decimals = sensor.decimals ?? 2;
      card.extent.textContent = `${Math.min(...values).toFixed(decimals)} – ${Math.max(...values).toFixed(decimals)}${unit}`;
    }
  }
}
