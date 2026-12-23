import 'core-js/actual/array/at';
import { Crepe } from '@milkdown/crepe';
import { commandsCtx, editorViewCtx } from '@milkdown/kit/core';
import {
  addBlockTypeCommand, clearTextInCurrentBlockCommand, imageSchema,
} from '@milkdown/kit/preset/commonmark';
import { imageBlockSchema, imageBlockView } from '@milkdown/kit/component/image-block';
import { inlineImageView } from '@milkdown/kit/component/image-inline';
import { listenerCtx } from '@milkdown/kit/plugin/listener';
import { $view, getMarkdown, replaceAll } from '@milkdown/kit/utils';
import { NodeSelection, Selection, TextSelection } from '@milkdown/kit/prose/state';
import { closeHistory, redo, undo } from '@milkdown/kit/prose/history';
import { Fragment } from '@milkdown/kit/prose/model';
import '@milkdown/crepe/theme/common/style.css';
import '@milkdown/crepe/theme/classic.css';
import 'katex/dist/katex.min.css';
import './editor.css';

let editor, bridge, strings, colormaps = [], scales = [], suppress = false;
// Every version of every figure the document has had, by id, and the curve arrays they share, by name.
let objects = {};
let samples = {};
// `cards` finds the card of the figure version the text shows. A pasted copy of a figure is a
// second card for the same object, so everything that redraws goes through `liveCards`.
const cards = new Map();
const liveCards = new Set();
// What is kept for a figure whatever version of it is shown, by the figure's id: the size it had before
// it was expanded, the width its legend was dragged to, and the files being added to it.
const expandedFigures = new Map();
const drawerWidths = new Map();
const additions = new Map();
let outlineSignature = null;
// The figure whose settings are open.
let settingsFigureId = null;
let syncTimer = 0;
// How many of the application's own changes to the text this page has applied; sent with each report of
// the text, so one that was on its way while the application made a change is not taken for the text.
let applied = 0;
const settingsPanel = document.getElementById('figure-settings');
const settingsBody = document.getElementById('figure-settings-body');
const emptyState = document.getElementById('empty-state');
const outline = document.getElementById('outline');
const outlineRail = document.getElementById('outline-rail');
const svgNamespace = 'http://www.w3.org/2000/svg';
const plotIcon = '<svg viewBox="0 0 24 24"><path d="M3 3v18h18M5 16l5-8 5 5 5-9" fill="none" stroke="currentColor" stroke-width="2"/></svg>';

const objectId = node => /^sciview:([0-9a-f]{32})$/.exec(
  node.attrs.title || node.attrs.caption || '',
)?.[1];

const familyCard = family => [...liveCards].find(card => card.family === family);

function receive(values) {
  Object.assign(samples, values.samples);
  for (const [id, object] of Object.entries(values.objects || {})) {
    for (const curve of object.curves || []) {
      curve.x = samples[curve.x] || [];
      curve.y = samples[curve.y] || [];
    }
    objects[id] = object;
  }
}

// How a figure is looked at - its range, its size, its legend open or not - is the same for every
// version of it, so Undo of something else leaves the view where it is.
function lookAt(family, view) {
  for (const object of Object.values(objects)) {
    if (object.figure_id !== family) continue;
    if ('view_range' in view) object.state.view_range = view.view_range;
    if ('show_legend' in view) object.figure.show_legend = view.show_legend;
    if ('width' in view) Object.assign(object, { width: view.width, height: view.height });
  }
  for (const card of liveCards) if (card.family === family) card.refresh();
}

// The figure as the card draws it: with the slider or color that is being tried.
function shownObject(card) {
  const object = objects[card.id];
  const preview = card.preview;
  if (!object || !preview) return object;
  return {
    ...object,
    state: { ...object.state, ...preview.state },
    curves: preview.curve
      ? object.curves.map(curve => (curve.index === preview.index ? { ...curve, ...preview.curve } : curve))
      : object.curves,
  };
}

// Tell the application what the text says now, without waiting for typing to pause.
function syncDocument() {
  clearTimeout(syncTimer);
  if (suppress) return;
  bridge.changed(flush(), applied);
  updateOutline();
}

function closeFigureSettings() {
  const previous = familyCard(settingsFigureId);
  settingsFigureId = null;
  settingsPanel.hidden = true;
  settingsBody.replaceChildren();
  settingsPanel.closest('.plot-card')?.classList.remove('settings-open');
  document.querySelector('.notebook-app').append(settingsPanel);
  previous?.syncTools();
}

function svgElement(name, attributes = {}, text = null) {
  const element = document.createElementNS(svgNamespace, name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  if (text !== null) element.textContent = text;
  return element;
}

function htmlElement(tag, className = '', text = null) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== null) element.textContent = text;
  return element;
}

// Stroke icons in the same 24px outline style as SciView's Qt toolbar assets.
const iconPaths = {
  notebook: ['M6 3h12a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z', 'M8 3v18', 'M11 8h5', 'M11 16l2-2.5 1.5 1.5 1.5-3'],
  note: ['M5 3h14v18H5z', 'M8 7h8', 'M8 11h8', 'M8 15h5'],
  plot: ['M3 3v18h18', 'M6 16l4-6 4 3 4-7'],
  image: ['M4 4h16v16H4z', 'M4 16l5-5 4 4 2-2 5 5', 'M15.5 8.5a1.5 1.5 0 1 0 0 .01'],
  new_file: ['M5 3h9l5 5v13H5z', 'M14 3v6h5', 'M9 14h6', 'M12 11v6'],
  open_file: ['M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z'],
  save: ['M3 19V5a2 2 0 0 1 2-2h11.17a2 2 0 0 1 1.42.59l2.83 2.82A2 2 0 0 1 21 7.83V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z', 'M8 3v6h8V3', 'M6 21v-8h12v8'],
  save_as: ['M4 4h11l4 4v7', 'M15 4v5h4', 'M4 4v16h7', 'M14 14h6', 'M17 11v6'],
  expand: ['M9 4H4v5', 'M4 4l6 6', 'M15 20h5v-5', 'M20 20l-6-6'],
  collapse: ['M4 10h6V4', 'M10 10L4 4', 'M20 14h-6v6', 'M14 14l6 6'],
  settings: ['M4 6h9', 'M17 6h3', 'M15 4v4', 'M4 12h3', 'M11 12h9', 'M9 10v4', 'M4 18h11', 'M19 18h1', 'M17 16v4'],
  pan: ['M12 3v18', 'M3 12h18', 'M9 6l3-3 3 3', 'M9 18l3 3 3-3', 'M6 9l-3 3 3 3', 'M18 9l3 3-3 3'],
  zoom: ['M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 1 0 0-13z', 'M15.5 15.5L20 20', 'M10.5 8v5', 'M8 10.5h5'],
  home: ['M4 9V4h5', 'M20 9V4h-5', 'M4 15v5h5', 'M20 15v5h-5', 'M8 15l3-4 2 2 3-4'],
  mark: ['M12 3v4', 'M12 17v4', 'M3 12h4', 'M17 12h4', 'M12 9a3 3 0 1 0 0 6 3 3 0 1 0 0-6z'],
  undo_mark: ['M4.5 8H15s5 0 5 4.7C20 18 15 18 15 18H6.3', 'M7.5 11.5L4 8l3.5-3.5'],
  update: ['M20 12a8 8 0 1 1-2.3-5.6', 'M20 4v4h-4'],
  close: ['M6 6l12 12', 'M18 6L6 18'],
  alert: ['M12 4l9.5 16h-19z', 'M12 10v4.5', 'M12 17.4v.1'],
  legend: ['M4 6h3', 'M10.5 6H20', 'M4 12h3', 'M10.5 12H20', 'M4 18h3', 'M10.5 18H20'],
  eye: ['M2.5 12S6 5.8 12 5.8 21.5 12 21.5 12 18 18.2 12 18.2 2.5 12 2.5 12z', 'M12 9.2a2.8 2.8 0 1 0 0 5.6 2.8 2.8 0 1 0 0-5.6z'],
  eye_off: ['M4 4l16 16', 'M9.9 6.1A9 9 0 0 1 12 5.8c6 0 9.5 6.2 9.5 6.2a16 16 0 0 1-2.9 3.6', 'M6.6 7.7A15.6 15.6 0 0 0 2.5 12S6 18.2 12 18.2a9 9 0 0 0 4.2-1'],
  plus: ['M12 5v14', 'M5 12h14'],
  minus: ['M5 12h14'],
  trash: ['M4 7h16', 'M9 7V4h6v3', 'M6.5 7l1 13h9l1-13', 'M10 11v6', 'M14 11v6'],
  grip: ['M9 6v.01', 'M15 6v.01', 'M9 12v.01', 'M15 12v.01', 'M9 18v.01', 'M15 18v.01'],
};

function iconElement(name) {
  const icon = svgElement('svg', {
    viewBox: '0 0 24 24', class: 'ui-icon', 'aria-hidden': 'true', fill: 'none',
    stroke: 'currentColor', 'stroke-width': '1.6', 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
  });
  for (const d of iconPaths[name]) icon.append(svgElement('path', { d }));
  return icon;
}

function setIcon(control, name, label) {
  control.replaceChildren(iconElement(name));
  control.classList.add('icon-button');
  control.title = label;
  control.setAttribute('aria-label', label);
}

function configureEmptyAction(name, icon, title, detail) {
  const action = emptyState.querySelector(`[data-empty-action="${name}"]`);
  action.querySelector('.empty-action-icon').replaceChildren(iconElement(icon));
  action.querySelector('strong').textContent = title;
  action.querySelector('small').textContent = detail;
  action.setAttribute('aria-label', `${title}. ${detail}`);
}

function niceStep(range, target = 5) {
  const raw = range / target;
  if (!Number.isFinite(raw) || raw <= 0) return 1;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const scaled = raw / magnitude;
  return (scaled <= 1 ? 1 : scaled <= 2 ? 2 : scaled <= 5 ? 5 : 10) * magnitude;
}

function superscript(value) {
  const digits = { '-': '⁻', '+': '⁺', 0: '⁰', 1: '¹', 2: '²', 3: '³', 4: '⁴', 5: '⁵', 6: '⁶', 7: '⁷', 8: '⁸', 9: '⁹' };
  return [...String(value)].map(character => digits[character] || character).join('');
}

function unitText(value) {
  return value.replace(/\^(?:\{([+-]?\d+)\}|([+-]?\d+))/g, (_match, braced, plain) => superscript(braced || plain));
}

function tickValues(range, step) {
  // Multiply from an integer index so ticks land exactly on 0 instead of ±1e-17.
  const ticks = [];
  for (let index = Math.ceil(range[0] / step); index * step <= range[1]; index += 1) {
    ticks.push(Number((index * step).toPrecision(12)));
  }
  return ticks;
}

function tickText(value) {
  if (value === 0) return '0';
  const magnitude = Math.abs(value);
  if (magnitude < 0.001 || magnitude >= 10000) {
    const [coefficient, exponent] = value.toExponential(2).split('e');
    return `${Number(coefficient)}×10${superscript(Number(exponent))}`;
  }
  return Number(value.toPrecision(4)).toString();
}

function extent(values) {
  let low = Infinity;
  let high = -Infinity;
  for (const value of values) {
    if (!Number.isFinite(value)) continue;
    low = Math.min(low, value);
    high = Math.max(high, value);
  }
  if (!Number.isFinite(low) || !Number.isFinite(high)) return null;
  if (low === high) {
    const pad = Math.abs(low) * 0.05 || 1;
    low -= pad;
    high += pad;
  } else {
    const pad = (high - low) * 0.04;
    low -= pad;
    high += pad;
  }
  return [low, high];
}

function curveDisplayY(curve, position, spacing) {
  return curve.y[position] * curve.gain + curve.index * spacing;
}

function plotRanges(object, visibleCurves) {
  let xLow = Infinity;
  let xHigh = -Infinity;
  let yLow = Infinity;
  let yHigh = -Infinity;
  for (const curve of visibleCurves) {
    for (let position = 0; position < Math.min(curve.x.length, curve.y.length); position += 1) {
      const x = curve.x[position];
      const y = curveDisplayY(curve, position, object.state.spacing);
      if (Number.isFinite(x) && Number.isFinite(y)) {
        xLow = Math.min(xLow, x);
        xHigh = Math.max(xHigh, x);
        yLow = Math.min(yLow, y);
        yHigh = Math.max(yHigh, y);
      }
    }
  }
  const dataX = extent([xLow, xHigh]);
  const dataY = extent([yLow, yHigh]);
  if (!dataX || !dataY) return null;
  const requested = object.state.view_range;
  return requested && requested.length === 2 ? requested : [dataX, dataY];
}

function drawAxes(svg, chart, object, ranges) {
  const [xRange, yRange] = ranges;
  const { width, height, left, right, top, bottom } = chart;
  const xAt = value => left + (value - xRange[0]) / (xRange[1] - xRange[0]) * (width - left - right);
  const yAt = value => top + (yRange[1] - value) / (yRange[1] - yRange[0]) * (height - top - bottom);
  const xStep = niceStep(xRange[1] - xRange[0], Math.max(2, Math.floor((width - left - right) / 90)));
  const yStep = niceStep(yRange[1] - yRange[0], Math.max(2, Math.floor((height - top - bottom) / 55)));

  for (const tick of tickValues(xRange, xStep)) {
    const x = xAt(tick);
    svg.append(svgElement('line', {
      x1: x, x2: x, y1: top, y2: height - bottom,
      stroke: 'var(--border)', 'stroke-opacity': '.45',
    }));
    svg.append(svgElement('text', {
      x, y: height - bottom + 16, fill: 'var(--text)', 'font-size': 11,
      'text-anchor': 'middle',
    }, tickText(tick)));
  }
  for (const tick of tickValues(yRange, yStep)) {
    const y = yAt(tick);
    svg.append(svgElement('line', {
      x1: left, x2: width - right, y1: y, y2: y,
      stroke: 'var(--border)', 'stroke-opacity': '.45',
    }));
    svg.append(svgElement('text', {
      x: left - 7, y: y + 4, fill: 'var(--text)', 'font-size': 11,
      'text-anchor': 'end',
    }, tickText(tick)));
  }
  svg.append(svgElement('path', {
    d: `M${left},${top}V${height - bottom}H${width - right}`,
    fill: 'none', stroke: 'var(--text)', 'stroke-width': 1,
  }));
  svg.append(svgElement('text', {
    x: (left + width - right) / 2, y: height - 4,
    fill: 'var(--text)', 'font-size': 12, 'text-anchor': 'middle',
    'data-figure-label': 'x',
    tabindex: 0, role: 'button', 'aria-label': strings.x_label,
  }, `${object.figure.x_label}${object.figure.x_units ? ` (${unitText(object.figure.x_units)})` : ''}`));
  svg.append(svgElement('text', {
    x: 13, y: (top + height - bottom) / 2,
    fill: 'var(--text)', 'font-size': 12, 'text-anchor': 'middle',
    transform: `rotate(-90 13 ${(top + height - bottom) / 2})`,
    'data-figure-label': 'y',
    tabindex: 0, role: 'button', 'aria-label': strings.y_label,
  }, `${object.figure.y_label}${object.figure.y_units ? ` (${unitText(object.figure.y_units)})` : ''}`));
  for (const label of svg.querySelectorAll('[data-figure-label]')) makeEditable(label, strings.edit_axis_hint);
  return { xAt, yAt, xRange, yRange };
}

function curvePath(curve, scales, spacing) {
  let commands = '';
  let penDown = false;
  const count = Math.min(curve.x.length, curve.y.length);
  for (let position = 0; position < count; position += 1) {
    const x = curve.x[position];
    const y = curveDisplayY(curve, position, spacing);
    if (!Number.isFinite(x) || !Number.isFinite(y)) {
      penDown = false;
      continue;
    }
    commands += `${penDown ? 'L' : 'M'}${scales.xAt(x).toFixed(2)},${scales.yAt(y).toFixed(2)}`;
    penDown = true;
  }
  return commands;
}

function nearestSample(curve, clientX, clientY, svg, chart, scales, spacing) {
  const bounds = svg.getBoundingClientRect();
  const xScale = chart.width / bounds.width;
  const yScale = chart.height / bounds.height;
  const pointerX = (clientX - bounds.left) * xScale;
  const pointerY = (clientY - bounds.top) * yScale;
  let nearest = -1;
  let distance = Infinity;
  const count = Math.min(curve.x.length, curve.y.length);
  for (let position = 0; position < count; position += 1) {
    const x = curve.x[position];
    const y = curveDisplayY(curve, position, spacing);
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    const dx = scales.xAt(x) - pointerX;
    const dy = scales.yAt(y) - pointerY;
    const candidate = dx * dx + dy * dy;
    if (candidate < distance) {
      distance = candidate;
      nearest = position;
    }
  }
  return nearest;
}

function nearestCurve(card, event) {
  if (!card.chart) return null;
  const object = objects[card.id];
  const hidden = new Set(object.state.hidden_sources);
  const bounds = card.svg.getBoundingClientRect();
  const { chart, scales } = card.chart;
  const x = (event.clientX - bounds.left) * chart.width / bounds.width;
  const y = (event.clientY - bounds.top) * chart.height / bounds.height;
  let closest = null;
  let distance = 14 ** 2;
  for (const curve of object.curves) {
    if (hidden.has(curve.source)) continue;
    let previous = null;
    for (let point = 0; point < Math.min(curve.x.length, curve.y.length); point += 1) {
      const sampleX = scales.xAt(curve.x[point]);
      const sampleY = scales.yAt(curveDisplayY(curve, point, object.state.spacing));
      if (!Number.isFinite(sampleX) || !Number.isFinite(sampleY)) {
        previous = null;
        continue;
      }
      const startX = previous?.x ?? sampleX;
      const startY = previous?.y ?? sampleY;
      const dx = sampleX - startX;
      const dy = sampleY - startY;
      const length = dx * dx + dy * dy;
      const along = length ? Math.max(0, Math.min(1, ((x - startX) * dx + (y - startY) * dy) / length)) : 0;
      const candidate = (startX + along * dx - x) ** 2 + (startY + along * dy - y) ** 2;
      if (candidate < distance) {
        distance = candidate;
        closest = { index: curve.index, point: previous && along < .5 ? point - 1 : point };
      }
      previous = { x: sampleX, y: sampleY };
    }
  }
  return closest;
}

function chartClip(svg, card, chart) {
  const clipId = `plot-clip-${card.id}`;
  const definitions = svgElement('defs');
  const clip = svgElement('clipPath', { id: clipId });
  clip.append(svgElement('rect', {
    x: chart.left, y: chart.top,
    width: chart.width - chart.left - chart.right,
    height: chart.height - chart.top - chart.bottom,
  }));
  definitions.append(clip);
  svg.prepend(definitions);
  return { clipId, definitions };
}

function imageValues(card, object) {
  if (card.imageValues?.data === object.image.data) return card.imageValues.values;
  const bytes = Uint8Array.from(atob(object.image.data), character => character.charCodeAt(0));
  const values = new Float32Array(bytes.buffer, 0, object.image.width * object.image.height);
  card.imageValues = { data: object.image.data, values };
  return values;
}

function intensityPosition(value, object) {
  const [low, high] = object.limits;
  if (!Number.isFinite(value)) return null;
  if (object.state.scale === 'log') {
    const floor = Math.log10(low);
    return (Math.log10(Math.max(value, low)) - floor) / (Math.log10(high) - floor);
  }
  return (value - low) / (high - low);
}

function imageDataUrl(card, object) {
  const key = `${object.state.colormap}|${object.state.scale}|${object.limits.join(',')}|${object.lut.join('')}`;
  if (card.imageBitmap?.key === key && card.imageBitmap.data === object.image.data) return card.imageBitmap.url;
  const { width, height } = object.image;
  const values = imageValues(card, object);
  const lut = object.lut.map(color => [1, 3, 5].map(offset => parseInt(color.slice(offset, offset + 2), 16)));
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext('2d');
  const pixels = context.createImageData(width, height);
  for (let row = 0; row < height; row += 1) {
    // Row 0 of the scientific map lies at the bottom of the axes.
    const target = (height - 1 - row) * width;
    for (let column = 0; column < width; column += 1) {
      const position = intensityPosition(values[row * width + column], object);
      const offset = (target + column) * 4;
      if (position === null) continue;
      const [red, green, blue] = lut[Math.max(0, Math.min(255, Math.round(position * 255)))];
      pixels.data[offset] = red;
      pixels.data[offset + 1] = green;
      pixels.data[offset + 2] = blue;
      pixels.data[offset + 3] = 255;
    }
  }
  context.putImageData(pixels, 0, 0);
  card.imageBitmap = { key, data: object.image.data, url: canvas.toDataURL('image/png') };
  return card.imageBitmap.url;
}

function drawColorbar(svg, chart, object, cardId) {
  const gradientId = `colorbar-${cardId}`;
  const gradient = svgElement('linearGradient', { id: gradientId, x1: 0, y1: 1, x2: 0, y2: 0 });
  for (let stop = 0; stop <= 16; stop += 1) {
    gradient.append(svgElement('stop', {
      offset: `${(stop / 16) * 100}%`, 'stop-color': object.lut[Math.round((stop / 16) * 255)],
    }));
  }
  svg.querySelector('defs').append(gradient);
  const x = chart.width - chart.right + 14;
  const top = chart.top;
  const bottom = chart.height - chart.bottom;
  svg.append(svgElement('rect', {
    x, y: top, width: 12, height: bottom - top, fill: `url(#${gradientId})`,
    stroke: 'var(--text)', 'stroke-width': .5, class: 'image-colorbar',
  }));
  const [low, high] = object.limits;
  const ticks = 5;
  for (let tick = 0; tick <= ticks; tick += 1) {
    const fraction = tick / ticks;
    const value = object.state.scale === 'log'
      ? 10 ** (Math.log10(low) + fraction * (Math.log10(high) - Math.log10(low)))
      : low + fraction * (high - low);
    const y = bottom - fraction * (bottom - top);
    svg.append(svgElement('line', { x1: x + 12, x2: x + 15, y1: y, y2: y, stroke: 'var(--text)' }));
    svg.append(svgElement('text', {
      x: x + 18, y: y + 4, fill: 'var(--text)', 'font-size': 10,
    }, tickText(Number(value.toPrecision(3)))));
  }
}

function imageSample(card, object, x, y) {
  const [[x0, x1], [y0, y1]] = object.image.extent;
  const column = Math.floor((x - x0) / (x1 - x0) * object.image.width);
  const row = Math.floor((y - y0) / (y1 - y0) * object.image.height);
  if (column < 0 || row < 0 || column >= object.image.width || row >= object.image.height) return null;
  return imageValues(card, object)[row * object.image.width + column];
}

function renderImage(card) {
  const object = objects[card.id];
  const bounds = card.surface.getBoundingClientRect();
  const width = Math.max(1, Math.round(bounds.width || 640));
  const height = Math.max(160, Math.round(bounds.height || object.height));
  const svg = card.svg;
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  svg.replaceChildren();
  card.chart = null;
  const extent = object.image.extent;
  const requested = object.state.view_range;
  const ranges = requested && requested.length === 2 ? requested : extent.map(range => range.slice());
  const chart = { width, height, left: 64, right: 92, top: 16, bottom: 42 };
  const scales = drawAxes(svg, chart, object, ranges);
  card.chart = { chart, scales };
  const { clipId } = chartClip(svg, card, chart);
  const xs = [scales.xAt(extent[0][0]), scales.xAt(extent[0][1])];
  const ys = [scales.yAt(extent[1][0]), scales.yAt(extent[1][1])];
  const group = svgElement('g', { 'clip-path': `url(#${clipId})` });
  const image = svgElement('image', {
    href: imageDataUrl(card, object),
    x: Math.min(...xs), y: Math.min(...ys),
    width: Math.abs(xs[1] - xs[0]), height: Math.abs(ys[1] - ys[0]),
    preserveAspectRatio: 'none', 'data-image-map': '',
  });
  image.style.imageRendering = 'pixelated';
  group.append(image);
  svg.append(group);
  drawColorbar(svg, chart, object, card.id);
  card.readout.textContent = strings.hover_map;
}

function renderPlot(card) {
  const object = shownObject(card);
  if (!object) return;
  if (object.kind === 'image') {
    renderImage(card);
    return;
  }
  const bounds = card.surface.getBoundingClientRect();
  const width = Math.max(1, Math.round(bounds.width || 640));
  const height = Math.max(160, Math.round(bounds.height || object.height));
  const svg = card.svg;
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  svg.replaceChildren();
  card.chart = null;

  const hidden = new Set(object.state.hidden_sources || []);
  const visible = object.curves.filter(curve =>
    curve.x.length && curve.y.length && !hidden.has(curve.source));
  const ranges = plotRanges(object, visible);
  if (!ranges) {
    card.readout.textContent = '';
    // A figure all of whose sources were taken out; its legend adds some.
    if (!object.curves.length) {
      svg.append(svgElement('text', {
        x: width / 2, y: height / 2, fill: 'var(--muted)', 'font-size': 13, 'text-anchor': 'middle',
      }, strings.no_sources));
    }
    return;
  }
  const chart = { width, height, left: 64, right: 18, top: 16, bottom: 42 };
  const scales = drawAxes(svg, chart, object, ranges);
  card.chart = { chart, scales };
  const { clipId } = chartClip(svg, card, chart);

  for (const curve of visible) {
    const d = curvePath(curve, scales, object.state.spacing);
    if (!d) continue;
    const selected = object.state.selected_index === curve.index;
    const hovered = card.hoveredIndex === curve.index;
    const group = svgElement('g', {
      'data-curve-index': curve.index,
      'clip-path': `url(#${clipId})`,
    });
    const dash = {
      solid: '',
      dash: '7 4',
      dot: '2 4',
      dash_dot: '7 3 2 3',
    }[curve.line_style] || '';
    group.append(svgElement('path', {
      d, fill: 'none', stroke: curve.color,
      'stroke-width': Math.max(0.75, curve.line_width * (selected || hovered ? 1.7 : 1)),
      'stroke-dasharray': dash,
      'stroke-opacity': curve.opacity,
      'vector-effect': 'non-scaling-stroke',
      'pointer-events': 'none',
    }));
    const hit = svgElement('path', {
      d, fill: 'none', stroke: 'transparent', 'stroke-width': 14,
      'pointer-events': 'stroke', 'data-curve-index': curve.index,
      tabindex: 0, role: 'button',
      'aria-label': curve.name,
    });
    group.append(hit);
    svg.append(group);
  }

  const curvesByIndex = new Map(object.curves.map(curve => [curve.index, curve]));
  for (const [index, point] of object.state.marks || []) {
    const curve = curvesByIndex.get(index);
    if (!curve || hidden.has(curve.source) || !Number.isInteger(point)) continue;
    if (point < 0 || point >= curve.x.length || !Number.isFinite(curve.x[point])) continue;
    const x = scales.xAt(curve.x[point]);
    const y = scales.yAt(curveDisplayY(curve, point, object.state.spacing));
    if (x < chart.left || x > width - chart.right || y < chart.top || y > height - chart.bottom) continue;
    svg.append(svgElement('circle', {
      cx: x,
      cy: y,
      r: 4, fill: 'var(--accent)', stroke: 'var(--text)', 'stroke-width': 1,
      'pointer-events': 'none',
    }));
    svg.append(svgElement('text', {
      x: Math.min(width - chart.right - 4, Math.max(chart.left + 4, x)),
      y: Math.max(chart.top + 12, y - 10),
      fill: 'var(--text)', 'font-size': 11,
      'text-anchor': x > width / 2 ? 'end' : 'start',
      'pointer-events': 'none',
    }, `${object.figure.x_label}=${tickText(curve.x[point])} ${unitText(object.figure.x_units)}, ${object.figure.y_label}=${tickText(curve.y[point])}`));
  }
  card.readout.textContent = '';
}

function makeEditable(element, hint) {
  element.classList.add('figure-editable');
  if (!(element instanceof SVGElement)) element.title = hint;
}

function addFigureTool(parent, labelText, control, output = null) {
  const row = document.createElement('label');
  row.className = 'figure-tool';
  const label = document.createElement('span');
  label.textContent = labelText;
  row.append(label, control);
  if (output) row.append(output);
  parent.append(row);
  return row;
}

function toolGroup(parent, label) {
  const section = document.createElement('section');
  section.className = 'figure-tool-group';
  section.setAttribute('aria-label', label);
  parent.append(section);
  return section;
}

function spacingText(object, value) {
  const unit = object.figure.y_units;
  return `${tickText(value)}${unit ? ` ${unitText(unit)}` : ''}`;
}

function plotNodeView(node, view, getPos) {
  // A change to a curve figure puts a later version of it in the text, and Undo an earlier one. The card
  // stays through all of them; `id` is the version it shows now.
  let id = objectId(node);
  const kind = objects[id]?.kind || 'curves';
  const dom = document.createElement('div');
  dom.className = 'plot-card';
  dom.classList.toggle('has-legend', kind !== 'image');
  dom.contentEditable = 'false';
  dom.dataset.objectId = id;
  dom.tabIndex = 0;
  dom.setAttribute('role', 'group');
  const editHint = document.createElement('div');
  editHint.className = 'figure-edit-hint';
  editHint.hidden = true;
  editHint.setAttribute('aria-hidden', 'true');
  dom.append(editHint);
  // The dashed outline of text that can be edited. It carries the pencil, unless a pencil of its own
  // stands beside the text (`plain`).
  function showEditHint(element, plain = false) {
    if (!element || element === document.activeElement || element.closest('.axis-label-editor')) {
      editHint.hidden = true;
      return;
    }
    editHint.classList.toggle('plain', plain);
    const bounds = element.getBoundingClientRect();
    const cardBounds = dom.getBoundingClientRect();
    editHint.style.left = `${bounds.left - cardBounds.left - 3}px`;
    editHint.style.top = `${bounds.top - cardBounds.top - 2}px`;
    editHint.style.width = `${bounds.width + 6}px`;
    editHint.style.height = `${bounds.height + 4}px`;
    editHint.hidden = false;
  }
  dom.addEventListener('pointerover', event => showEditHint(event.target.closest?.('.figure-editable')));
  dom.addEventListener('pointerout', event => {
    const editable = event.target.closest?.('.figure-editable');
    if (editable && !editable.contains(event.relatedTarget)) editHint.hidden = true;
  });
  dom.addEventListener('focusin', () => { editHint.hidden = true; });
  dom.addEventListener('mousedown', event => {
    if (event.target.closest(
      'input, select, button, summary, .figure-settings, .figure-editable, .plot-legend, .plot-resize',
    )) return;
    if (event.target.closest('.plot-surface')) return;
    selectFigure();
  });
  dom.addEventListener('keydown', event => {
    const key = event.key.toLowerCase();
    if (event.key === 'Enter' && event.target === dom) {
      event.preventDefault();
      selectFigure();
    } else if (event.key === 'Escape') {
      event.preventDefault();
      setNavigationMode('pan');
      continueWriting();
    } else if ((event.ctrlKey || event.metaKey) && !event.altKey && (key === 'z' || key === 'y')
      && !event.target.closest('input[type="text"], input[type="number"]')) {
      // The card keeps its keys from the editor. What was done to the figure is a step of the document.
      event.preventDefault();
      (key === 'y' || event.shiftKey ? redo : undo)(view.state, view.dispatch);
    }
  });
  function selectFigure(focus = true) {
    const position = getPos();
    if (typeof position === 'number') {
      view.dispatch(view.state.tr.setSelection(NodeSelection.create(view.state.doc, position)));
      if (focus) view.focus();
    }
  }
  function continueWriting() {
    const position = getPos();
    if (typeof position !== 'number') return;
    const after = position + view.state.doc.nodeAt(position).nodeSize;
    let transaction = view.state.tr;
    if (after === transaction.doc.content.size) {
      transaction = transaction.insert(after, view.state.schema.nodes.paragraph.create());
    }
    transaction.setSelection(TextSelection.near(transaction.doc.resolve(after), 1));
    view.dispatch(transaction.scrollIntoView());
    view.focus();
  }
  // The curve the legend's controls are for; null is none. Shown at once, and kept with the version.
  function selectCurve(index) {
    const object = objects[id];
    if (kind === 'image' || (object.state.selected_index ?? null) === index) return;
    object.state.selected_index = index;
    card.refresh();
    bridge.curveSelected(id, index ?? -1);
  }
  // A slider or color being tried: the plot shows it now, and it becomes a version when it is let go.
  function previewCurve(index, look) {
    card.preview = { index, curve: { ...(card.preview?.index === index ? card.preview.curve : {}), ...look } };
    renderPlot(card);
  }

  const header = document.createElement('div');
  header.className = 'plot-header';
  const title = document.createElement('input');
  title.type = 'text';
  title.maxLength = 256;
  title.className = 'plot-title';
  title.dataset.figureField = 'title';
  title.setAttribute('aria-label', strings.figure_title);
  title.setAttribute('role', 'textbox');
  makeEditable(title, strings.edit_title_hint);
  title.addEventListener('mousedown', () => selectFigure(false));
  title.addEventListener('change', () => bridge.setFigureText(id, 'title', title.value));
  title.addEventListener('keydown', event => {
    event.stopPropagation();
    if (event.key === 'Enter' || event.key === 'Escape') {
      event.preventDefault();
      if (event.key === 'Escape') title.value = objects[id].title;
      title.blur();
    }
  });
  const count = document.createElement('span');
  count.className = 'plot-count';
  header.append(title);
  header.append(count);
  const update = document.createElement('button');
  update.type = 'button';
  update.className = 'plot-update';
  update.dataset.plotAction = 'update';
  update.hidden = true;
  update.title = strings.update_stale_hint;
  update.append(iconElement('update'), document.createTextNode(strings.update_stale));
  update.addEventListener('mousedown', event => event.preventDefault());
  update.addEventListener('click', () => bridge.updateFigure(id));
  header.append(update);
  const tools = document.createElement('div');
  tools.className = 'plot-tools';
  function tool(name, label, action) {
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.plotAction = name;
    setIcon(button, name, label);
    button.addEventListener('mousedown', event => event.preventDefault());
    button.addEventListener('click', () => {
      selectFigure();
      action();
    });
    tools.append(button);
    return button;
  }
  const expand = tool('expand', strings.expand, () => {
    const family = card.family;
    if (card.expanded) {
      const previous = expandedFigures.get(family);
      expandedFigures.delete(family);
      bridge.resizePlot(id, previous.width, previous.height);
    } else {
      const object = objects[id];
      expandedFigures.set(family, { width: object.width, height: object.height });
      bridge.resizePlot(id, 100, Math.max(object.height, Math.min(760, Math.round(
        document.getElementById('editor').clientHeight * .65,
      ))));
    }
    document.querySelector('.milkdown').classList.toggle(
      'has-expanded-figure', [...liveCards].some(item => item.expanded),
    );
    card.refresh();
  });
  expand.setAttribute('aria-expanded', 'false');
  const settings = tool('settings', strings.figure_controls, () => {
    if (settingsFigureId === card.family) closeFigureSettings();
    else card.openSettings(true);
  });
  if (kind !== 'image') {
    const analysis = tool('plot', strings.edit_analysis, () => bridge.editAnalysis(id));
    analysis.dataset.plotAction = 'analysis';
    analysis.classList.add('analysis-link');
    analysis.replaceChildren(document.createTextNode(strings.edit_analysis));
  }
  settings.setAttribute('aria-controls', 'figure-settings');
  settings.setAttribute('aria-expanded', 'false');
  header.append(tools);

  const plotBody = document.createElement('div');
  plotBody.className = 'plot-body';
  const idleReadout = kind === 'image' ? strings.hover_map : '';
  const readout = document.createElement('div');
  readout.className = 'plot-readout';
  readout.textContent = idleReadout;
  const surface = document.createElement('div');
  surface.className = 'plot-surface';
  const svg = svgElement('svg', { role: 'img' });
  surface.append(svg);

  const figureSection = document.createElement('div');
  figureSection.className = 'figure-settings-controls';
  function settingsSection(name, label) {
    const section = document.createElement('section');
    section.className = 'figure-settings-section';
    section.dataset.settingsSection = name;
    section.setAttribute('aria-label', label);
    const heading = document.createElement('div');
    heading.className = 'figure-settings-section-heading';
    heading.textContent = label;
    section.append(heading);
    figureSection.append(section);
    return section;
  }
  function selectControl(options, label) {
    const select = document.createElement('select');
    for (const [value, text] of options) {
      const option = document.createElement('option');
      option.value = value;
      option.textContent = text;
      select.append(option);
    }
    select.setAttribute('aria-label', label);
    return select;
  }
  function numberControl(label, limits) {
    const input = document.createElement('input');
    input.type = 'number';
    input.step = 'any';
    Object.assign(input, limits);
    input.setAttribute('aria-label', label);
    return input;
  }
  function rangeControl(label, limits) {
    const input = document.createElement('input');
    input.type = 'range';
    Object.assign(input, limits);
    input.setAttribute('aria-label', label);
    return input;
  }
  const lineStyleOptions = [
    ['solid', strings.solid], ['dash', strings.dash],
    ['dot', strings.dot], ['dash_dot', strings.dash_dot],
  ];
  // The panel beside the plot: what is set for the whole figure, then the selected curve's own appearance.
  // A choice made for all curves is every curve's; one made for the selected curve is that curve's alone.
  function buildCurveSettings() {
    const collectionSection = settingsSection('waterfall', strings.waterfall_section);
    const defaultSection = settingsSection('curves', strings.all_curves);
    // Separation is tuned by eye. A press moves the curves one step, a hold keeps stepping, faster and faster,
    // and the plot follows. Letting go makes the whole press one change, which Undo takes back at once.
    const spacingRow = htmlElement('div', 'figure-tool figure-stepper');
    spacingRow.setAttribute('role', 'group');
    spacingRow.setAttribute('aria-label', strings.separation);
    spacingRow.append(htmlElement('span', '', strings.separation));
    collectionSection.append(spacingRow);
    let stepping = null;
    function step() {
      stepping.steps += 1;
      // The step is the figure's own and the same through one press; separation ends at zero.
      stepping.value = Math.max(0, stepping.start + stepping.direction * stepping.steps * stepping.size);
      card.preview = { state: { spacing: stepping.value } };
      renderPlot(card);
    }
    function repeat() {
      step();
      stepping.interval = Math.max(30, stepping.interval * .85);
      stepping.timer = setTimeout(repeat, stepping.interval);
    }
    function startStepping(direction) {
      // A press right after another starts from what the plot shows, also before that change has come back.
      const start = card.preview?.state?.spacing ?? objects[id].state.spacing;
      stepping = {
        direction, start, value: start, steps: 0, size: objects[id].spacing_step,
        before: card.preview, interval: 140, timer: null,
      };
      step();
    }
    function finishStepping() {
      window.removeEventListener('pointerup', finishStepping);
      window.removeEventListener('pointercancel', finishStepping);
      if (!stepping) return;
      clearTimeout(stepping.timer);
      const { start, value, before } = stepping;
      stepping = null;
      if (value !== start) bridge.setPlotControl(id, 'spacing', String(value));
      else card.preview = before;
    }
    function stepper(direction, icon, label) {
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.spacingStep = direction > 0 ? 'more' : 'less';
      setIcon(button, icon, label);
      button.addEventListener('pointerdown', event => {
        if (event.button !== 0 || stepping) return;
        startStepping(direction);
        stepping.timer = setTimeout(repeat, 400);
        window.addEventListener('pointerup', finishStepping);
        window.addEventListener('pointercancel', finishStepping);
      });
      // A held key repeats by itself.
      button.addEventListener('keydown', event => {
        if (event.key !== 'Enter' && event.key !== ' ') return;
        event.preventDefault();
        if (stepping) step();
        else startStepping(direction);
      });
      button.addEventListener('keyup', event => {
        if (event.key === 'Enter' || event.key === ' ') finishStepping();
      });
      button.addEventListener('blur', finishStepping);
      spacingRow.append(button);
      return button;
    }
    const spacingLess = stepper(-1, 'minus', strings.separation_less);
    stepper(1, 'plus', strings.separation_more);
    const palette = selectControl(['viridis', 'plasma', 'cividis', 'turbo'].map(value => [value, value]), strings.palette);
    addFigureTool(collectionSection, strings.palette, palette);
    palette.addEventListener('change', () => bridge.setPlotControl(id, 'palette', palette.value));
    const defaultLineRow = document.createElement('div');
    defaultLineRow.className = 'default-line-row';
    defaultSection.append(defaultLineRow);
    const defaultLineStyle = selectControl(lineStyleOptions, strings.default_line_style);
    addFigureTool(defaultLineRow, strings.style, defaultLineStyle);
    defaultLineStyle.addEventListener('change', () => bridge.setPlotControl(id, 'default_line_style', defaultLineStyle.value));
    const defaultLineWidth = numberControl(strings.default_line_width, { min: '1', max: '8' });
    addFigureTool(defaultLineRow, strings.width, defaultLineWidth);
    defaultLineWidth.addEventListener('change', () => {
      if (defaultLineWidth.reportValidity() && defaultLineWidth.value !== '') {
        bridge.setPlotControl(id, 'default_line_width', defaultLineWidth.value);
      }
    });

    const selectedSection = settingsSection('selected', strings.selected_curve);
    const selectedName = htmlElement('div', 'selected-curve-name');
    selectedSection.append(selectedName);
    const selected = () => objects[id].state.selected_index;
    const color = document.createElement('input');
    color.type = 'color';
    color.dataset.curveControl = 'color';
    color.setAttribute('aria-label', strings.color);
    color.addEventListener('input', () => previewCurve(selected(), { color: color.value }));
    color.addEventListener('change', () => bridge.setCurveStyle(id, selected(), 'color', color.value));
    const usePalette = document.createElement('button');
    usePalette.type = 'button';
    usePalette.className = 'use-palette';
    usePalette.dataset.curveControl = 'use-palette';
    usePalette.textContent = strings.use_palette;
    usePalette.addEventListener('click', event => {
      event.preventDefault();
      bridge.setCurveStyle(id, selected(), 'color', 'palette');
    });
    addFigureTool(selectedSection, strings.color, color, usePalette);
    const lineRow = document.createElement('div');
    lineRow.className = 'default-line-row';
    selectedSection.append(lineRow);
    const lineStyle = selectControl(lineStyleOptions, strings.line_style);
    lineStyle.dataset.curveControl = 'line_style';
    lineStyle.addEventListener('change', () => bridge.setCurveStyle(id, selected(), 'line_style', lineStyle.value));
    addFigureTool(lineRow, strings.style, lineStyle);
    // A value is shown in the plot while it is typed or dragged, and is one change when it is entered or let go.
    const numbers = {};
    const ranges = {};
    function numberOf(control, hint, limits) {
      const number = numbers[control] = numberControl(hint, limits);
      number.dataset.curveControl = control;
      number.title = hint;
      number.addEventListener('input', () => {
        if (number.validity.valid && number.value !== '') previewCurve(selected(), { [control]: Number(number.value) });
      });
      number.addEventListener('change', () => {
        if (number.reportValidity() && number.value !== '') bridge.setCurveStyle(id, selected(), control, number.value);
      });
      return number;
    }
    addFigureTool(lineRow, strings.width, numberOf('line_width', strings.line_width, { min: '1', max: '8' }));
    for (const [control, label, limits, hint] of [
      ['opacity', strings.opacity, { min: '0', max: '1', step: '0.05' }, strings.opacity],
      ['gain', strings.display_gain, { min: '0', max: '3', step: '0.05' }, strings.scaling_hint],
    ]) {
      const range = ranges[control] = rangeControl(hint, limits);
      const number = numberOf(control, hint, { min: limits.min, ...(control === 'gain' ? {} : { max: limits.max }) });
      range.dataset.curveControl = control;
      range.title = hint;
      range.addEventListener('input', () => {
        number.value = range.value;
        previewCurve(selected(), { [control]: Number(range.value) });
      });
      range.addEventListener('change', () => bridge.setCurveStyle(id, selected(), control, range.value));
      addFigureTool(selectedSection, label, range, number).classList.add('figure-tool-range');
    }
    return {
      focusTarget: spacingLess, spacingRow, steppingValue: () => stepping?.value,
      palette, defaultLineStyle, defaultLineWidth,
      selectedSection, selectedName, color, usePalette, lineStyle, numbers, ranges,
    };
  }
  function buildImageSettings() {
    const imageSection = settingsSection('image', strings.image_section);
    const colormap = selectControl(colormaps.map(value => [value, value]), strings.colormap);
    addFigureTool(imageSection, strings.colormap, colormap);
    colormap.addEventListener('change', () => bridge.setPlotControl(id, 'colormap', colormap.value));
    const scale = selectControl(scales.map(value => [value, strings[value] || value]), strings.intensity_scale);
    addFigureTool(imageSection, strings.intensity_scale, scale);
    scale.addEventListener('change', () => bridge.setPlotControl(id, 'scale', scale.value));
    const autoLimits = document.createElement('input');
    autoLimits.type = 'checkbox';
    autoLimits.setAttribute('aria-label', strings.auto_intensity);
    addFigureTool(imageSection, strings.auto_intensity, autoLimits).classList.add('figure-tool-toggle');
    const limitInputs = ['intensity_min', 'intensity_max'].map(name => {
      const input = numberControl(strings[name], {});
      addFigureTool(imageSection, strings[name], input);
      return input;
    });
    const sendLimits = () => {
      if (!limitInputs.every(input => input.validity.valid && input.value !== '')) return;
      bridge.setPlotControl(id, 'limits', JSON.stringify(limitInputs.map(input => Number(input.value))));
    };
    autoLimits.addEventListener('change', () => {
      if (autoLimits.checked) bridge.setPlotControl(id, 'limits', 'auto');
      else sendLimits();
    });
    for (const input of limitInputs) input.addEventListener('change', sendLimits);
    return { focusTarget: colormap, colormap, scale, autoLimits, limitInputs };
  }

  const curveSettings = kind === 'image' ? null : buildCurveSettings();
  const imageSettings = kind === 'image' ? buildImageSettings() : null;

  // The legend: the figure's sources in their order, beside the plot. A source is shown or hidden, named,
  // moved and taken out here; how its curve looks is set in the panel on the other side of the plot.
  function buildLegend() {
    const drawer = htmlElement('aside', 'plot-legend');
    drawer.setAttribute('aria-label', strings.legend);
    const inner = htmlElement('div', 'legend-inner');
    function button(name, icon, label, action) {
      const control = document.createElement('button');
      control.type = 'button';
      control.dataset.legendAction = name;
      if (icon) setIcon(control, icon, label);
      else control.textContent = label;
      // The press leaves the keyboard where it is, on the row the action is for.
      control.addEventListener('mousedown', event => event.preventDefault());
      control.addEventListener('click', event => {
        event.stopPropagation();
        selectFigure(false);
        action();
      });
      return control;
    }
    const rowIndex = entry => Number(entry.dataset.curveIndex);
    const curveAt = index => objects[id].curves.find(curve => curve.index === index);

    const toggle = button('toggle', 'legend', strings.legend_hide, () => {
      const open = !objects[id].figure.show_legend;
      lookAt(card.family, { show_legend: open });
      bridge.setPlotControl(id, 'show_legend', String(open));
    });
    const bar = htmlElement('div', 'legend-bar');
    bar.append(toggle, htmlElement('span', 'legend-heading', strings.legend));

    const status = htmlElement('div', 'legend-status');
    status.setAttribute('role', 'status');
    const statusText = htmlElement('span');
    const statusAction = button('status', '', '', () => {
      if (additions.get(card.family)?.running) {
        bridge.cancelAdd(id);
      } else {
        additions.delete(card.family);
        card.refresh();
      }
    });
    status.append(statusText, statusAction);

    const list = htmlElement('div', 'legend-list');
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', strings.legend);

    // More sources are selected where the images are: in Image Browser.
    const add = button('add-sources', '', strings.add_sources, () => bridge.addSources(id));
    add.classList.add('legend-add');
    add.prepend(iconElement('plus'));

    function toggleVisible(index) {
      if (curveAt(index).x.length) bridge.setPlotControl(id, 'visibility', String(index));
    }
    function move(index, position) {
      if (position < 0 || position >= objects[id].curves.length || position === index) return;
      // The moved file is the selected one, so the selection and the keyboard go with it.
      selectCurve(index);
      bridge.moveCurve(id, index, position);
    }
    function remove(index) {
      bridge.removeCurve(id, index);
    }
    function rename(entry) {
      const index = rowIndex(entry);
      const curve = curveAt(index);
      const version = id;
      const { name } = entry.parts;
      if (!name.isConnected) return;
      editHint.hidden = true;
      const input = document.createElement('input');
      input.type = 'text';
      input.maxLength = 256;
      input.className = 'legend-rename';
      input.setAttribute('aria-label', strings.legend_name);
      input.dataset.figureField = `legend:${index}`;
      input.value = curve.name;
      let open = true;
      const finish = keep => {
        if (!open) return;
        open = false;
        input.replaceWith(name);
        // A display name only: the file keeps its own. Without one the row goes by the file's name again.
        if (keep && input.value.trim() !== curve.name) bridge.setFigureText(version, `legend:${index}`, input.value);
      };
      input.addEventListener('keydown', event => {
        event.stopPropagation();
        if (event.key !== 'Enter' && event.key !== 'Escape') return;
        event.preventDefault();
        finish(event.key === 'Enter');
        entry.focus();
      });
      input.addEventListener('blur', () => finish(true));
      for (const type of ['click', 'dblclick']) input.addEventListener(type, event => event.stopPropagation());
      name.replaceWith(input);
      input.focus();
      input.select();
    }
    function drag(entry, event) {
      if (event.button !== 0) return;
      event.preventDefault();
      event.stopPropagation();
      const from = rowIndex(entry);
      const version = id;
      let slot = null;
      entry.classList.add('dragging');
      const mark = () => [...list.children].forEach((row, position, rows) => {
        row.classList.toggle('drop-before', position === slot);
        row.classList.toggle('drop-after', slot === rows.length && position === rows.length - 1);
      });
      const follow = next => {
        const bounds = list.getBoundingClientRect();
        if (next.clientY < bounds.top + 18) list.scrollTop -= 14;
        else if (next.clientY > bounds.bottom - 18) list.scrollTop += 14;
        const rows = [...list.children];
        slot = rows.findIndex(row => {
          const place = row.getBoundingClientRect();
          return next.clientY < place.top + place.height / 2;
        });
        if (slot < 0) slot = rows.length;
        mark();
      };
      const finish = next => {
        window.removeEventListener('pointermove', follow);
        window.removeEventListener('pointerup', finish);
        window.removeEventListener('pointercancel', finish);
        entry.classList.remove('dragging');
        // The row is dropped where the pointer is let go.
        if (next.type === 'pointerup') follow(next);
        const target = slot;
        slot = null;
        mark();
        // A figure that changed under the drag has other rows: the drop is of a list that is gone.
        if (next.type === 'pointerup' && target !== null && version === id) {
          move(from, target > from ? target - 1 : target);
        }
      };
      window.addEventListener('pointermove', follow);
      window.addEventListener('pointerup', finish);
      window.addEventListener('pointercancel', finish);
    }
    function makeRow() {
      const entry = htmlElement('div', 'legend-entry');
      entry.setAttribute('role', 'option');
      const grip = htmlElement('span', 'legend-grip');
      grip.title = strings.move;
      grip.append(iconElement('grip'));
      grip.addEventListener('pointerdown', event => drag(entry, event));
      const eye = button('visibility', 'eye', strings.curve_visible, () => toggleVisible(rowIndex(entry)));
      eye.tabIndex = -1;
      // The colored symbol stands for how the curve looks: it opens that curve's controls beside the plot.
      const swatch = button('appearance', '', '', () => {
        selectCurve(rowIndex(entry));
        card.showCurveControls();
      });
      swatch.className = 'curve-swatch';
      swatch.title = strings.curve_appearance;
      swatch.setAttribute('aria-label', strings.curve_appearance);
      swatch.tabIndex = -1;
      const failed = htmlElement('span', 'curve-failed-mark', '!');
      failed.setAttribute('aria-hidden', 'true');
      const name = htmlElement('span', 'legend-name');
      // The pencil beside the name gives the curve a name; the name itself is for selecting the curve.
      const pencil = button('rename', '', '\u270e', () => {
        selectCurve(rowIndex(entry));
        rename(entry);
      });
      pencil.className = 'legend-pencil';
      pencil.title = strings.rename_hint;
      pencil.setAttribute('aria-label', strings.rename_hint);
      pencil.tabIndex = -1;
      pencil.addEventListener('pointerenter', () => showEditHint(name, true));
      pencil.addEventListener('pointerleave', () => { editHint.hidden = true; });
      const removeButton = button('remove', 'trash', strings.remove_file, () => remove(rowIndex(entry)));
      removeButton.tabIndex = -1;
      const reason = htmlElement('span', 'legend-reason');
      entry.parts = { eye, swatch, failed, name, reason, remove: removeButton };
      entry.append(grip, eye, swatch, failed, name, pencil, removeButton, reason);
      entry.addEventListener('click', () => {
        // A click on a row, on its name too, is for looking at its curve.
        selectFigure(false);
        selectCurve(rowIndex(entry));
      });
      entry.addEventListener('dblclick', event => {
        if (!event.target.closest('button, input, .legend-grip') && name.isConnected) rename(entry);
      });
      entry.addEventListener('pointerenter', () => setCurveHighlight(card, rowIndex(entry)));
      entry.addEventListener('pointerleave', () => setCurveHighlight(card, -1));
      return entry;
    }
    list.addEventListener('keydown', event => {
      const entry = event.target;
      if (entry.parentNode !== list) return;
      const index = rowIndex(entry);
      const last = list.children.length - 1;
      const step = { ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: last }[event.key];
      if (step !== undefined) {
        const position = Math.max(0, Math.min(last, step));
        if (event.altKey) {
          move(index, position);
        } else {
          selectCurve(position);
          list.children[position].focus();
        }
      } else if (event.key === ' ') {
        toggleVisible(index);
      } else if (event.key === 'Enter' || event.key === 'F2') {
        selectCurve(index);
        rename(entry);
      } else if (event.key === 'Delete') {
        remove(index);
      } else {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
    });

    const handle = htmlElement('span', 'legend-resize');
    handle.tabIndex = 0;
    handle.setAttribute('role', 'separator');
    handle.setAttribute('aria-orientation', 'vertical');
    handle.setAttribute('aria-label', strings.legend_resize);
    handle.title = strings.legend_resize;
    function setWidth(width) {
      const room = workspace.getBoundingClientRect().width;
      drawerWidths.set(card.family, Math.round(Math.max(136, Math.min(room * .45, width))));
      card.refresh();
    }
    handle.addEventListener('pointerdown', event => {
      event.preventDefault();
      event.stopPropagation();
      const start = drawer.getBoundingClientRect().width;
      const follow = next => setWidth(start + next.clientX - event.clientX);
      const finish = () => {
        window.removeEventListener('pointermove', follow);
        window.removeEventListener('pointerup', finish);
        window.removeEventListener('pointercancel', finish);
      };
      window.addEventListener('pointermove', follow);
      window.addEventListener('pointerup', finish);
      window.addEventListener('pointercancel', finish);
    });
    handle.addEventListener('keydown', event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      event.stopPropagation();
      setWidth(drawer.getBoundingClientRect().width + (event.key === 'ArrowLeft' ? -16 : 16));
    });
    drawer.addEventListener('pointerdown', event => {
      if (!event.target.closest('.legend-resize')) selectFigure(false);
    });

    inner.append(bar, status, list, add);
    drawer.append(inner, handle);
    let shownSelection = null;
    return {
      drawer,
      sync(object) {
        // With no source the legend is what the figure has to show: sources are added from it.
        const open = object.figure.show_legend || !object.curves.length;
        dom.classList.toggle('legend-open', open);
        const width = drawerWidths.get(card.family);
        if (width) dom.style.setProperty('--legend-width', `${width}px`);
        else dom.style.removeProperty('--legend-width');
        setIcon(toggle, 'legend', open ? strings.legend_hide : strings.legend_show);
        toggle.setAttribute('aria-expanded', String(open));
        toggle.disabled = !object.curves.length;
        const addition = additions.get(card.family);
        const running = Boolean(addition?.running);
        // Only a figure that records how it was calculated can take more sources.
        add.hidden = !object.can_add;
        add.disabled = running;
        status.hidden = !running && !addition?.message;
        if (!status.hidden) {
          statusText.textContent = running
            ? strings.adding.replace('{done}', addition.done).replace('{total}', addition.total)
            : addition.message;
          if (running) {
            statusAction.classList.remove('icon-button');
            statusAction.replaceChildren(document.createTextNode(strings.cancel));
            statusAction.removeAttribute('title');
            statusAction.removeAttribute('aria-label');
          } else {
            setIcon(statusAction, 'close', strings.dismiss);
          }
        }

        const focused = [...list.children].indexOf(document.activeElement);
        while (list.children.length > object.curves.length) list.lastChild.remove();
        while (list.children.length < object.curves.length) list.append(makeRow());
        const hidden = new Set(object.state.hidden_sources);
        const chosen = object.state.selected_index ?? null;
        object.curves.forEach((curve, position) => {
          const entry = list.children[position];
          const parts = entry.parts;
          const failed = !curve.x.length;
          const visible = !failed && !hidden.has(curve.source);
          const active = curve.index === chosen;
          entry.dataset.curveIndex = String(curve.index);
          entry.classList.toggle('failed', failed);
          entry.classList.toggle('muted', !failed && !visible);
          entry.classList.toggle('active', active);
          entry.setAttribute('aria-selected', String(active));
          // One row of the list takes the Tab key; the arrow keys go on from it.
          entry.tabIndex = curve.index === (chosen ?? object.curves[0].index) ? 0 : -1;
          // The whole name of a long file, and where the file is, are read by resting on its row.
          entry.title = [curve.source, curve.error].filter(Boolean).join('\n');
          setIcon(parts.eye, visible ? 'eye' : 'eye_off', strings.curve_visible);
          parts.eye.setAttribute('aria-pressed', String(visible));
          parts.eye.disabled = failed;
          parts.swatch.hidden = failed;
          parts.failed.hidden = !failed;
          parts.swatch.style.background = failed ? '' : curve.color;
          parts.name.textContent = curve.name;
          parts.reason.textContent = curve.error;
          parts.reason.hidden = !failed || !curve.error;
        });
        const rows = list.children;
        if (focused >= 0 && rows.length) {
          const target = rows[chosen !== null ? object.curves.findIndex(curve => curve.index === chosen)
            : Math.min(focused, rows.length - 1)];
          if (target && document.activeElement !== target) target.focus({ preventScroll: true });
        }
        if (chosen !== shownSelection) {
          shownSelection = chosen;
          const entry = rows[object.curves.findIndex(curve => curve.index === chosen)];
          if (entry) {
            if (entry.offsetTop < list.scrollTop) list.scrollTop = entry.offsetTop;
            else if (entry.offsetTop + entry.offsetHeight > list.scrollTop + list.clientHeight) {
              list.scrollTop = entry.offsetTop + entry.offsetHeight - list.clientHeight;
            }
          }
        }
      },
    };
  }
  const legend = kind === 'image' ? null : buildLegend();

  const navigation = document.createElement('div');
  navigation.className = 'plot-navigation';
  const modeButtons = [];
  function setNavigationMode(name) {
    card.mode = name;
    for (const button of modeButtons) {
      button.setAttribute('aria-pressed', String(button.dataset.plotAction === name));
    }
    surface.dataset.mode = name;
  }
  const navigationActions = kind === 'image' ? ['pan', 'zoom', 'home'] : ['pan', 'zoom', 'home', 'mark', 'undo_mark'];
  for (const name of navigationActions) {
    const button = document.createElement('button');
    button.type = 'button';
    setIcon(button, name, strings[name]);
    button.dataset.plotAction = name;
    button.addEventListener('mousedown', event => event.preventDefault());
    button.addEventListener('click', () => {
      selectFigure();
      if (name === 'home') {
        lookAt(card.family, { view_range: null });
        bridge.setPlotControl(id, 'view_range', 'auto');
      } else if (name === 'undo_mark') {
        bridge.setPlotControl(id, 'undo_mark', '');
      } else {
        setNavigationMode(name);
      }
    });
    if (['pan', 'zoom', 'mark'].includes(name)) {
      button.setAttribute('aria-pressed', String(name === 'pan'));
      modeButtons.push(button);
    }
    navigation.append(button);
  }

  const resize = document.createElement('span');
  resize.className = 'plot-resize';
  resize.tabIndex = 0;
  resize.setAttribute('role', 'slider');
  resize.setAttribute('aria-label', strings.resize);
  resize.title = strings.resize;
  let sizeFrame = 0;
  const resizeObserver = new ResizeObserver(() => {
    if (sizeFrame) return;
    sizeFrame = requestAnimationFrame(() => {
      sizeFrame = 0;
      dom.classList.toggle('wide', dom.getBoundingClientRect().width >= 720);
      const bounds = surface.getBoundingClientRect();
      if (bounds.width <= 0 || bounds.height <= 0) return;
      renderPlot(card);
      positionAxisEditor();
      const ratio = window.devicePixelRatio || 1;
      bridge.previewSize(id, Math.round(bounds.width * ratio), Math.round(bounds.height * ratio));
    });
  });
  resizeObserver.observe(surface);
  resizeObserver.observe(dom);
  resize.setAttribute('aria-valuemin', '50');
  resize.setAttribute('aria-valuemax', '100');
  resize.addEventListener('pointerdown', event => {
    event.preventDefault();
    event.stopPropagation();
    selectFigure();
    card.resizing = true;
    const start = dom.getBoundingClientRect();
    const startHeight = surface.getBoundingClientRect().height;
    const containerWidth = start.width / (objects[id].width / 100);
    let dimensions = { width: objects[id].width, height: objects[id].height };
    const move = next => {
      const width = start.width + 2 * (next.clientX - event.clientX);
      dimensions = {
        width: Math.max(50, Math.min(100, Math.round(width / containerWidth * 100))),
        height: Math.round(Math.max(160, Math.min(1200, startHeight + next.clientY - event.clientY))),
      };
      dom.style.width = `${dimensions.width}%`;
      surface.style.height = `${dimensions.height}px`;
    };
    const finish = next => {
      move(next);
      resize.removeEventListener('pointermove', move);
      resize.removeEventListener('pointerup', finish);
      resize.removeEventListener('pointercancel', cancel);
      card.resizing = false;
      bridge.resizePlot(id, dimensions.width, dimensions.height);
    };
    const cancel = () => {
      resize.removeEventListener('pointermove', move);
      resize.removeEventListener('pointerup', finish);
      resize.removeEventListener('pointercancel', cancel);
      card.resizing = false;
      card.refresh();
    };
    resize.setPointerCapture(event.pointerId);
    resize.addEventListener('pointermove', move);
    resize.addEventListener('pointerup', finish);
    resize.addEventListener('pointercancel', cancel);
  });
  resize.addEventListener('keydown', event => {
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    selectFigure();
    bridge.resizePlot(
      id,
      event.key === 'ArrowLeft' ? 50 : event.key === 'ArrowRight' ? 100 : objects[id].width,
      Math.max(160, Math.min(1200, objects[id].height + (event.key === 'ArrowDown' ? 20 : event.key === 'ArrowUp' ? -20 : 0))),
    );
  });

  // Where the figure is looked at is the same for every version of it, and no step to undo.
  function showRange(ranges) {
    card.preview = null;
    lookAt(card.family, { view_range: ranges });
    bridge.setPlotControl(id, 'view_range', JSON.stringify(ranges));
  }
  let gesture = null;
  surface.addEventListener('pointerdown', event => {
    if (event.button !== 0 || event.target.closest('.plot-resize, input, .figure-editable') || !card.chart || card.mode === 'mark') return;
    selectFigure();
    const { chart, scales } = card.chart;
    const bounds = svg.getBoundingClientRect();
    const x = (event.clientX - bounds.left) * chart.width / bounds.width;
    const y = (event.clientY - bounds.top) * chart.height / bounds.height;
    if (x < chart.left || x > chart.width - chart.right || y < chart.top || y > chart.height - chart.bottom) return;
    gesture = { x, y, ranges: [scales.xRange.slice(), scales.yRange.slice()], moved: false };
    event.preventDefault();
  });
  surface.addEventListener('pointermove', event => {
    if (!gesture || !card.chart) return;
    const { chart } = card.chart;
    const bounds = svg.getBoundingClientRect();
    const x = Math.max(chart.left, Math.min(chart.width - chart.right,
      (event.clientX - bounds.left) * chart.width / bounds.width));
    const y = Math.max(chart.top, Math.min(chart.height - chart.bottom,
      (event.clientY - bounds.top) * chart.height / bounds.height));
    gesture.end = { x, y };
    if (Math.hypot(x - gesture.x, y - gesture.y) < 4) return;
    if (!gesture.moved) surface.setPointerCapture(event.pointerId);
    gesture.moved = true;
    if (card.mode === 'pan') {
      const dx = (gesture.x - x) / (chart.width - chart.left - chart.right);
      const dy = (y - gesture.y) / (chart.height - chart.top - chart.bottom);
      gesture.shown = gesture.ranges.map((range, index) => {
        const shift = (index === 0 ? dx : dy) * (range[1] - range[0]);
        return range.map(value => value + shift);
      });
      card.preview = { state: { view_range: gesture.shown } };
      renderPlot(card);
    } else {
      let box = svg.querySelector('.zoom-box');
      if (!box) {
        box = svgElement('rect', {
          class: 'zoom-box', fill: 'var(--accent)', 'fill-opacity': '.1',
          stroke: 'var(--accent)', 'pointer-events': 'none',
        });
        svg.append(box);
      }
      for (const [key, value] of Object.entries({
        x: Math.min(x, gesture.x), y: Math.min(y, gesture.y),
        width: Math.abs(x - gesture.x), height: Math.abs(y - gesture.y),
      })) box.setAttribute(key, value);
    }
  });
  function finishGesture(cancelled) {
    if (!gesture) return;
    const current = gesture;
    gesture = null;
    if (cancelled || !current.moved) {
      if (cancelled) {
        card.preview = null;
        renderPlot(card);
      }
      return;
    }
    card.ignoreClick = true;
    setTimeout(() => { card.ignoreClick = false; }, 0);
    if (card.mode === 'pan') {
      showRange(current.shown);
      return;
    }
    if (!card.chart || !current.end
      || Math.abs(current.end.x - current.x) < 4 || Math.abs(current.end.y - current.y) < 4) {
      renderPlot(card);
      return;
    }
    const { chart } = card.chart;
    const xValue = pixel => current.ranges[0][0] + (pixel - chart.left)
      / (chart.width - chart.left - chart.right) * (current.ranges[0][1] - current.ranges[0][0]);
    const yValue = pixel => current.ranges[1][1] - (pixel - chart.top)
      / (chart.height - chart.top - chart.bottom) * (current.ranges[1][1] - current.ranges[1][0]);
    showRange([
      [xValue(current.x), xValue(current.end.x)].sort((a, b) => a - b),
      [yValue(current.y), yValue(current.end.y)].sort((a, b) => a - b),
    ]);
  }
  surface.addEventListener('pointerup', () => finishGesture(false));
  surface.addEventListener('pointercancel', () => finishGesture(true));
  surface.addEventListener('wheel', event => {
    if (!dom.classList.contains('selected') || !(event.ctrlKey || event.metaKey) || !card.chart) return;
    event.preventDefault();
    const factor = Math.exp(Math.max(-1, Math.min(1, event.deltaY * .002)));
    showRange([card.chart.scales.xRange, card.chart.scales.yRange].map(range => {
      const middle = (range[0] + range[1]) / 2;
      return range.map(value => middle + (value - middle) * factor);
    }));
  }, { passive: false });

  let pendingPointer = null;
  let pointerFrame = 0;
  svg.addEventListener('pointermove', event => {
    if (kind !== 'image' || !card.chart || gesture) return;
    const object = objects[id];
    const { chart, scales } = card.chart;
    const bounds = svg.getBoundingClientRect();
    const px = (event.clientX - bounds.left) * chart.width / bounds.width;
    const py = (event.clientY - bounds.top) * chart.height / bounds.height;
    const x = scales.xRange[0] + (px - chart.left) / (chart.width - chart.left - chart.right) * (scales.xRange[1] - scales.xRange[0]);
    const y = scales.yRange[1] - (py - chart.top) / (chart.height - chart.top - chart.bottom) * (scales.yRange[1] - scales.yRange[0]);
    const value = imageSample(card, object, x, y);
    if (value === null || value === undefined) {
      readout.textContent = idleReadout;
      return;
    }
    const figure = object.figure;
    readout.textContent = `${figure.x_label}=${tickText(Number(x.toPrecision(5)))} ${unitText(figure.x_units)} · `
      + `${figure.y_label}=${tickText(Number(y.toPrecision(5)))} ${unitText(figure.y_units)} · `
      + `${strings.intensity} ${Number.isFinite(value) ? tickText(Number(value.toPrecision(5))) : '—'}`;
  });
  svg.addEventListener('pointermove', event => {
    const hit = event.target.closest('[data-curve-index]');
    if (!hit || !card.chart) return;
    pendingPointer = event;
    if (pointerFrame) return;
    pointerFrame = requestAnimationFrame(() => {
      pointerFrame = 0;
      if (!pendingPointer || gesture || !card.chart) return;
      const current = pendingPointer;
      pendingPointer = null;
      const object = objects[id];
      const nearest = nearestCurve(card, current);
      if (!nearest) return;
      const curve = object.curves.find(item => item.index === nearest.index);
      if (!curve) return;
      const point = nearest.point;
      if (point < 0) return;
      setCurveHighlight(card, nearest.index);
      const figure = object.figure;
      readout.textContent = `${curve.name} · ${figure.x_label}=${tickText(curve.x[point])} ${unitText(figure.x_units)} · ${figure.y_label}=${tickText(curve.y[point])} ${unitText(figure.y_units)}`;
      svg.setAttribute('aria-label', readout.textContent);
    });
  });
  svg.addEventListener('pointerleave', () => {
    setCurveHighlight(card, -1);
    readout.textContent = idleReadout;
  });
  svg.addEventListener('click', event => {
    if (card.ignoreClick) {
      card.ignoreClick = false;
      return;
    }
    const axis = event.target.closest('[data-figure-label]');
    if (axis) {
      event.preventDefault();
      event.stopPropagation();
      selectFigure();
      const direction = axis.dataset.figureLabel;
      const editor = document.createElement('div');
      editor.className = 'axis-label-editor';
      editor.dataset.axis = direction;
      for (const part of ['label', 'units']) {
        const field = `${direction}_${part}`;
        const input = document.createElement('input');
        input.type = 'text';
        input.maxLength = 256;
        input.setAttribute('aria-label', strings[field]);
        input.dataset.figureField = field;
        input.value = objects[id].figure[field];
        input.addEventListener('change', () => bridge.setFigureText(id, field, input.value));
        input.addEventListener('keydown', key => {
          key.stopPropagation();
          if (key.key === 'Enter') {
            key.preventDefault();
            input.blur();
            editor.remove();
          } else if (key.key === 'Escape') {
            key.preventDefault();
            input.value = objects[id].figure[field];
            editor.remove();
          }
        });
        editor.append(input);
      }
      surface.querySelector('.axis-label-editor')?.remove();
      surface.append(editor);
      positionAxisEditor();
      editor.addEventListener('focusout', () => {
        requestAnimationFrame(() => {
          if (!editor.contains(document.activeElement)) editor.remove();
        });
      });
      editor.firstChild.focus();
      editor.firstChild.select();
      return;
    }
    const hit = event.target.closest('[data-curve-index]');
    if (!hit) {
      selectFigure();
      selectCurve(null);
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    const nearest = event.detail === 0 ? { index: Number(hit.dataset.curveIndex) }
      : nearestCurve(card, event);
    if (!nearest) return;
    const index = nearest.index;
    selectFigure();
    // The curve's row in the legend is where it is named and styled.
    selectCurve(index);
    if (card.mode === 'mark' && card.chart) {
      const curve = objects[id].curves.find(item => item.index === index);
      const point = nearestSample(curve, event.clientX, event.clientY, svg,
        card.chart.chart, card.chart.scales, objects[id].state.spacing);
      if (point >= 0) bridge.setPlotControl(id, 'mark', JSON.stringify([index, point]));
    }
  });
  svg.addEventListener('keydown', event => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    if (event.target.closest('[data-figure-label]')) {
      event.preventDefault();
      event.stopPropagation();
      event.target.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      return;
    }
    const hit = event.target.closest('[data-curve-index]');
    if (!hit) return;
    event.preventDefault();
    event.stopPropagation();
    view.dispatch(view.state.tr.setSelection(NodeSelection.create(view.state.doc, getPos())));
    selectCurve(Number(hit.dataset.curveIndex));
  });

  const footer = document.createElement('div');
  footer.className = 'plot-footer';
  footer.append(navigation, readout);
  plotBody.append(surface, resize);
  // The legend is on the left of the plot and Figure settings opens on its right.
  const center = htmlElement('div', 'plot-center');
  center.append(plotBody, footer);
  const workspace = htmlElement('div', 'plot-workspace');
  if (legend) workspace.append(legend.drawer);
  workspace.append(center);
  dom.append(header, workspace);
  function positionAxisEditor() {
    const axisEditor = surface.querySelector('.axis-label-editor');
    if (!axisEditor) return;
    const axis = svg.querySelector(`[data-figure-label="${axisEditor.dataset.axis}"]`);
    if (!axis) return;
    const bounds = axis.getBoundingClientRect();
    const surfaceBounds = surface.getBoundingClientRect();
    axisEditor.style.left = `${bounds.left + bounds.width / 2 - surfaceBounds.left}px`;
    axisEditor.style.top = `${bounds.top + bounds.height / 2 - surfaceBounds.top}px`;
    axisEditor.style.width = `${Math.min(axisEditor.dataset.axis === 'y' ? surfaceBounds.height - 40
      : surfaceBounds.width - 20, Math.max(200, axisEditor.dataset.axis === 'y' ? bounds.height + 40 : bounds.width + 40))}px`;
  }
  const card = {
    get id() { return id; },
    // The same for every version of the figure: what is kept while the card shows one after another.
    get family() { return objects[id]?.figure_id || id; },
    hoveredIndex: -1,
    chart: null,
    preview: null,
    surface,
    svg,
    readout,
    get expanded() { return expandedFigures.has(card.family); },
    resizing: false,
    mode: 'pan',
    continueWriting() {
      setNavigationMode('pan');
      continueWriting();
    },
    focusSettings() {
      settings.focus();
    },
    openSettings(focus = false) {
      settingsPanel.closest('.plot-card')?.classList.remove('settings-open');
      settingsFigureId = card.family;
      settingsBody.replaceChildren(figureSection);
      workspace.append(settingsPanel);
      settingsPanel.hidden = false;
      dom.classList.add('settings-open');
      card.syncTools();
      if (focus) (curveSettings || imageSettings).focusTarget.focus();
    },
    syncTools() {
      const object = objects[id];
      if (!object) return;
      const state = object.state;
      const open = settingsFigureId === card.family;
      settings.setAttribute('aria-expanded', String(open));
      if (open) settingsPanel.dataset.objectId = id;
      if (imageSettings) {
        imageSettings.colormap.value = state.colormap;
        imageSettings.scale.value = state.scale;
        imageSettings.autoLimits.checked = state.auto;
        const shownLimits = state.auto ? object.limits : [state.vmin, state.vmax];
        imageSettings.limitInputs.forEach((input, position) => {
          input.disabled = state.auto;
          if (document.activeElement !== input) input.value = String(shownLimits[position]);
        });
        return;
      }
      const { spacingRow, steppingValue, palette, defaultLineStyle, defaultLineWidth } = curveSettings;
      // A press that is still held goes on showing where it has got to.
      if (steppingValue() !== undefined) card.preview = { state: { spacing: steppingValue() } };
      spacingRow.title = spacingText(object, state.spacing);
      palette.value = state.palette;
      defaultLineStyle.value = state.default_line_style;
      if (document.activeElement !== defaultLineWidth) defaultLineWidth.value = String(state.default_line_width);
      const { selectedSection, selectedName, color, usePalette, lineStyle, numbers, ranges } = curveSettings;
      const curve = object.curves.find(item => item.index === (state.selected_index ?? null));
      // A file that gave no curve has nothing to show: its row in the legend says why.
      selectedSection.hidden = !curve?.x.length;
      if (selectedSection.hidden) return;
      selectedName.textContent = curve.name;
      selectedName.title = curve.name;
      if (card.preview?.curve?.color === undefined) color.value = curve.color;
      usePalette.hidden = !curve.own_color;
      lineStyle.value = curve.line_style;
      for (const [control, number] of Object.entries(numbers)) {
        if (document.activeElement !== number) number.value = String(curve[control]);
        if (ranges[control] && card.preview?.curve?.[control] === undefined) ranges[control].value = String(curve[control]);
      }
    },
    // The selected curve's controls, in the panel on the right of the plot.
    showCurveControls() {
      card.openSettings();
      curveSettings.selectedSection.scrollIntoView({ block: 'nearest' });
    },
    refresh() {
      const object = objects[id];
      if (!object) return;
      if (document.activeElement !== title) title.value = object.title;
      dom.setAttribute('aria-label', object.title);
      svg.setAttribute('aria-label', object.title);
      count.textContent = kind === 'curves' && object.curves?.length === 1 ? '' : object.summary;
      count.classList.toggle('attention', Boolean(object.failed));
      const analysisAction = tools.querySelector('[data-plot-action="analysis"]');
      if (analysisAction) analysisAction.hidden = !object.curves?.some(curve => curve.x.length);
      update.hidden = kind !== 'image' || !object.stale;
      dom.classList.toggle('expanded', card.expanded);
      setIcon(expand, card.expanded ? 'collapse' : 'expand', card.expanded ? strings.collapse : strings.expand);
      expand.setAttribute('aria-expanded', String(card.expanded));
      resize.setAttribute('aria-valuenow', String(object.width));
      if (!card.resizing) {
        dom.style.width = `${object.width}%`;
        surface.style.height = `${object.height}px`;
      }
      legend?.sync(object);
      card.syncTools();
      renderPlot(card);
      positionAxisEditor();
    },
    // The text shows another version of the figure: after a change to it, Undo or Redo.
    show(next) {
      if (cards.get(id) === card) cards.delete(id);
      id = next;
      dom.dataset.objectId = id;
      cards.set(id, card);
      card.preview = null;
      card.refresh();
      // Calibration, Mask Editing and Reduction go by the version the text shows.
      queueMicrotask(syncDocument);
    },
  };
  dom.setAttribute('aria-label', objects[id]?.title || id);
  card.refresh();
  cards.set(id, card);
  liveCards.add(card);
  if (settingsFigureId === card.family) card.openSettings();
  return {
    dom,
    stopEvent: event => !['dragover', 'drop'].includes(event.type),
    ignoreMutation: () => true,
    selectNode() {
      dom.classList.add('selected');
      card.syncTools();
    },
    deselectNode() {
      dom.classList.remove('selected');
      if (settingsFigureId === card.family) closeFigureSettings();
      surface.querySelector('.axis-label-editor')?.remove();
    },
    update(next) {
      const shown = objectId(next);
      if (shown === id) return true;
      if (next.type !== node.type || !objects[shown] || objects[shown].figure_id !== card.family) return false;
      card.show(shown);
      return true;
    },
    destroy() {
      const family = card.family;
      resizeObserver.disconnect();
      cancelAnimationFrame(sizeFrame);
      cancelAnimationFrame(pointerFrame);
      liveCards.delete(card);
      if (cards.get(id) === card) cards.delete(id);
      requestAnimationFrame(() => {
        if (settingsFigureId === family && !familyCard(family)) closeFigureSettings();
      });
      document.querySelector('.milkdown')?.classList.toggle(
        'has-expanded-figure', [...liveCards].some(item => item.expanded),
      );
    },
  };
}

function setCurveHighlight(card, index) {
  card.hoveredIndex = index;
  for (const entry of card.svg.closest('.plot-card').querySelectorAll('.legend-entry')) {
    entry.classList.toggle('hovered', Number(entry.dataset.curveIndex) === index);
  }
  for (const group of card.svg.querySelectorAll('g[data-curve-index]')) {
    const curveIndex = Number(group.dataset.curveIndex);
    const object = objects[card.id];
    const selected = object?.state.selected_index === curveIndex;
    const hovered = curveIndex === index;
    const line = group.querySelector('path:not([data-curve-index])');
    const curve = object?.curves.find(item => item.index === curveIndex);
    if (line && curve) {
      line.setAttribute('stroke-width', String(
        Math.max(0.75, curve.line_width * (selected || hovered ? 1.7 : 1)),
      ));
    }
  }
}

const plotViews = [
  [imageSchema.node, inlineImageView],
  [imageBlockSchema.node, imageBlockView],
].map(([schema, nativeView]) => $view(schema, () => (node, view, getPos, ...rest) => {
  if (objectId(node)) return plotNodeView(node, view, getPos);
  const rendered = nativeView.view(node, view, getPos, ...rest);
  const update = rendered.update;
  rendered.update = (next, ...args) => !objectId(next) && (update ? update.call(rendered, next, ...args) : false);
  return rendered;
}));

function renderOutline(entries) {
  outline.replaceChildren();
  outline.setAttribute('aria-label', strings.outline);
  if (!entries.length) {
    const hint = document.createElement('p');
    hint.className = 'outline-empty';
    hint.textContent = strings.outline_empty;
    outline.append(hint);
  }
  for (const entry of entries) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = `outline-entry outline-level-${Math.min(6, Math.max(1, entry.level))}`;
    const label = document.createElement('span');
    label.textContent = entry.label || strings.untitled_heading;
    button.title = label.textContent;
    button.addEventListener('mousedown', event => event.preventDefault());
    if (entry.objectId) {
      button.dataset.objectId = entry.objectId;
      const icon = iconElement(entry.kind === 'image' ? 'image' : 'plot');
      icon.classList.add('outline-figure-icon');
      button.append(icon);
    }
    button.append(label);
    button.addEventListener('click', () => navigate(entry.position));
    outline.append(button);
  }
}

function updateOutline() {
  const view = editor.action(ctx => ctx.get(editorViewCtx));
  const entries = [];
  view.state.doc.descendants((node, position) => {
    if (node.type.name === 'heading') {
      entries.push({ position, level: node.attrs.level, label: node.textContent });
    } else {
      const id = objectId(node);
      if (id) entries.push({
        position,
        level: 1,
        label: objects[id]?.title || id,
        objectId: id,
        kind: objects[id]?.kind,
      });
    }
  });
  const signature = JSON.stringify(entries);
  if (signature === outlineSignature) return;
  outlineSignature = signature;
  renderOutline(entries);
}

function navigate(position) {
  const view = editor.action(ctx => ctx.get(editorViewCtx));
  const dom = view.nodeDOM(position);
  if (dom instanceof HTMLElement) {
    dom.scrollIntoView({
      block: 'start',
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
    });
  }
}

function insertPlotAtSelection(id, after = null) {
  const object = objects[id];
  if (!object) throw new Error(strings.preview_failed);
  editor.action(ctx => {
    const view = ctx.get(editorViewCtx);
    const image = imageBlockSchema.type(ctx).create({
      src: `sciview-object:${id}`,
      caption: `sciview:${id}`,
    });
    const fragment = Fragment.fromArray([image, view.state.schema.nodes.paragraph.create()]);
    let transaction = view.state.tr;
    let position;
    if (after !== null) {
      let anchor = null;
      view.state.doc.descendants((node, offset) => {
        if (objectId(node) === after) anchor = offset + node.nodeSize;
      });
      if (anchor === null) throw new Error(strings.missing_object);
      position = anchor;
      transaction.insert(position, fragment);
    } else if (view.state.selection instanceof NodeSelection) {
      position = view.state.selection.to;
      transaction.insert(position, fragment);
    } else {
      // A result handoff must not replace selected scientific notes.
      const resolved = transaction.selection.$to;
      try {
        if (resolved.parent.isTextblock && resolved.parent.content.size === 0) {
          // An empty block (such as the one left after a slash command) becomes the figure.
          position = resolved.before();
          transaction.replaceWith(position, resolved.after(), fragment);
        } else {
          position = resolved.pos;
          transaction.split(position).insert(position, image);
        }
      } catch {
        transaction = view.state.tr;
        const fallback = transaction.selection.$to;
        position = fallback.depth ? fallback.after(1) : fallback.pos;
        transaction.insert(position, fragment);
      }
    }
    const cursor = Math.min(position + image.nodeSize + 1, transaction.doc.content.size);
    transaction.setSelection(TextSelection.near(transaction.doc.resolve(cursor), 1));
    view.dispatch(transaction.scrollIntoView());
    view.focus();
  });
}

function updateEmptyState(doc = null) {
  const current = doc || editor.action(ctx => ctx.get(editorViewCtx).state.doc);
  const empty = current.childCount === 1
    && current.firstChild?.type.name === 'paragraph'
    && current.firstChild.content.size === 0;
  emptyState.hidden = !empty;
  document.querySelector('.milkdown')?.classList.toggle('is-empty', empty);
}

function focusEditor() {
  editor.action(ctx => {
    const view = ctx.get(editorViewCtx);
    view.dispatch(view.state.tr.setSelection(TextSelection.atStart(view.state.doc)));
    view.focus();
  });
}

function insertImageAtSelection() {
  editor.action(ctx => {
    const commands = ctx.get(commandsCtx);
    commands.call(addBlockTypeCommand.key, { nodeType: imageBlockSchema.type(ctx) });
    ctx.get(editorViewCtx).focus();
  });
}

function showSaveState(state) {
  const labels = {
    saved: strings.saved_state,
    unsaved: strings.unsaved_state,
    saving: strings.saving_state,
    failed: strings.save_failed_state,
  };
  const control = document.getElementById('save-state');
  control.dataset.state = state;
  control.textContent = labels[state] || labels.unsaved;
  document.getElementById('save-button').disabled = state === 'saving';
}

function flush() {
  return editor.action(getMarkdown());
}

window.sciview = {
  flush,
  setDocumentTitle(name, dirty) {
    document.getElementById('document-name').textContent = name;
    showSaveState(dirty ? 'unsaved' : 'saved');
  },
  setSaveState: showSaveState,
  setStale(id, stale) {
    const object = objects[id];
    if (!object) return;
    object.stale = stale;
    for (const card of liveCards) if (card.id === id) card.refresh();
  },
  setDocument(markdown, values, change = applied) {
    applied = change;
    closeFigureSettings();
    objects = {};
    samples = {};
    receive(values);
    for (const kept of [expandedFigures, drawerWidths, additions]) kept.clear();
    suppress = true;
    editor.action(replaceAll(markdown, true));
    suppress = false;
    // A reopened file keeps its figure IDs, so the editor keeps their cards: show the new objects in them.
    for (const card of liveCards) card.refresh();
    updateOutline();
    updateEmptyState();
    editor.action(ctx => {
      // Start with a text caret: a document that opens with a figure would otherwise keep a
      // node selection that the Qt side, which resets its selection on load, never hears about.
      const view = ctx.get(editorViewCtx);
      const start = Selection.findFrom(view.state.doc.resolve(0), 1, true);
      if (start) view.dispatch(view.state.tr.setSelection(start));
      view.focus();
    });
  },
  updateObjects(values) {
    receive(values);
    for (const card of liveCards) card.refresh();
    updateOutline();
  },
  // The figure version `id` as it is now; its arrays are the ones the page has.
  updatePlotState(id, presentation) {
    const object = objects[id];
    if (!object) {
      bridge.failed(strings.missing_object);
      return;
    }
    for (const key of [
      'width', 'height', 'state', 'title', 'figure', 'limits', 'lut', 'summary', 'failed', 'can_add', 'spacing_step',
    ]) {
      if (key in presentation) object[key] = presentation[key];
    }
    if (presentation.curves) {
      const curves = new Map(presentation.curves.map(curve => [curve.index, curve]));
      for (const curve of object.curves) {
        const style = curves.get(curve.index);
        if (style) Object.assign(curve, style);
      }
    }
    for (const card of liveCards) if (card.id === id) card.preview = null;
    lookAt(object.figure_id, {
      view_range: object.state.view_range, show_legend: object.figure.show_legend,
      width: object.width, height: object.height,
    });
    updateOutline();
  },
  // Files being added to a figure, or why none was: shown in its legend.
  setAddition(figure, state) {
    additions.set(figure, state);
    for (const card of liveCards) if (card.family === figure) card.refresh();
  },
  addPlot(id, after = null, change = applied) {
    applied = change;
    try {
      insertPlotAtSelection(id, after);
      // The application goes by the text to know which figures the document shows.
      syncDocument();
    } catch (error) {
      bridge.failed(String(error));
    }
  },
  // Show the version `id` of a figure where the text shows its version `earlier`. One step of the
  // document's history of its own, so Undo brings the earlier version back and Redo this one.
  replacePlot(values, earlier, id, change = applied) {
    applied = change;
    receive(values);
    const view = editor.action(ctx => ctx.get(editorViewCtx));
    const transaction = closeHistory(view.state.tr);
    const selection = view.state.selection;
    let selected = null;
    view.state.doc.descendants((node, offset) => {
      if (objectId(node) !== earlier) return;
      const attrs = { ...node.attrs, src: `sciview-object:${id}` };
      attrs[node.attrs.title ? 'title' : 'caption'] = `sciview:${id}`;
      transaction.setNodeMarkup(offset, null, attrs);
      if (selection instanceof NodeSelection && selection.from === offset) selected = offset;
    });
    // The figure stays the selected block: its settings and tools stay open through the change.
    if (selected !== null) transaction.setSelection(NodeSelection.create(transaction.doc, selected));
    if (transaction.docChanged) view.dispatch(transaction);
    syncDocument();
  },
  navigate,
  toggleOutline(visible) {
    outlineRail.classList.toggle('collapsed', !visible);
    document.getElementById('work-area').classList.toggle('outline-visible', visible);
    const toggle = document.getElementById('outline-toggle');
    toggle.setAttribute('aria-expanded', String(visible));
    toggle.title = visible ? strings.outline_hide : strings.outline_show;
    toggle.setAttribute('aria-label', toggle.title);
  },
};

function configureShell() {
  document.getElementById('figure-settings-heading').textContent = strings.figure_controls;
  const closeSettings = document.getElementById('close-figure-settings');
  closeSettings.title = strings.close_inspector;
  closeSettings.setAttribute('aria-label', strings.close_inspector);
  closeSettings.addEventListener('click', () => {
    const card = familyCard(settingsFigureId);
    closeFigureSettings();
    card?.focusSettings();
  });
  settingsPanel.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    const card = familyCard(settingsFigureId);
    closeFigureSettings();
    card?.focusSettings();
  });
  document.getElementById('outline-heading').textContent = strings.outline_heading;
  document.getElementById('empty-state-intro').textContent = strings.empty_intro;
  configureEmptyAction('write', 'note', strings.empty_write, strings.empty_write_detail);
  configureEmptyAction('plot', 'plot', strings.empty_insert_result, strings.empty_plot_detail);
  configureEmptyAction('image', 'image', strings.empty_add_image, strings.empty_add_image_detail);
  setIcon(document.querySelector('[data-action="new"]'), 'new_file', strings.new);
  setIcon(document.querySelector('[data-action="open"]'), 'open_file', strings.open);
  setIcon(document.getElementById('save-button'), 'save', strings.save);
  setIcon(document.querySelector('[data-action="save-as"]'), 'save_as', strings.save_as);
  setIcon(closeSettings, 'close', strings.close_inspector);
  document.querySelector('.brand-mark').replaceChildren(iconElement('notebook'));
  const outlineToggle = document.getElementById('outline-toggle');
  outlineToggle.addEventListener('mousedown', event => event.preventDefault());
  window.sciview.toggleOutline(false);
  outlineToggle.addEventListener('click', () => {
    const visible = outlineToggle.getAttribute('aria-expanded') !== 'true';
    window.sciview.toggleOutline(visible);
  });
  emptyState.querySelector('[data-empty-action="write"]').addEventListener('click', focusEditor);
  emptyState.querySelector('[data-empty-action="plot"]').addEventListener('click', () => bridge.insertWaterfall());
  // The one plot there is to insert; a menu when there is a second kind.
  const insertWaterfall = document.querySelector('[data-action="insert-waterfall"]');
  insertWaterfall.append(iconElement('plot'), htmlElement('span', '', strings.insert_waterfall));
  insertWaterfall.title = strings.insert_waterfall;
  insertWaterfall.setAttribute('aria-label', strings.insert_waterfall);
  // The press leaves the caret where the figure will go.
  insertWaterfall.addEventListener('mousedown', event => event.preventDefault());
  insertWaterfall.addEventListener('click', () => bridge.insertWaterfall());
  emptyState.querySelector('[data-empty-action="image"]').addEventListener('click', insertImageAtSelection);
  document.getElementById('save-button').addEventListener('click', () => bridge.saveDocument());
  document.querySelector('[data-action="new"]').addEventListener('click', () => bridge.newDocument());
  document.querySelector('[data-action="open"]').addEventListener('click', () => bridge.openDocument());
  document.querySelector('[data-action="save-as"]').addEventListener('click', () => bridge.saveAs());
}

window.addEventListener('error', event => {
  if (bridge) bridge.failed(event.message);
});
window.addEventListener('unhandledrejection', event => {
  const message = String(event.reason?.stack || event.reason);
  if (bridge) bridge.failed(message);
});

document.addEventListener('click', event => {
  const link = event.target.closest('a[href]');
  if (!link || !(link.closest('.milkdown-link-preview') || event.ctrlKey || event.metaKey)) return;
  event.preventDefault();
  event.stopPropagation();
  bridge.openLink(link.getAttribute('href'));
}, true);

// Figures move only through Crepe's block handle (its draggable container is the drag target);
// gestures on the figure itself never start a drag.
document.addEventListener('dragstart', event => {
  if (event.target.closest?.('.plot-card')) {
    event.preventDefault();
    event.stopImmediatePropagation();
  }
}, true);

document.getElementById('editor').addEventListener('pointerdown', event => {
  if (event.target.closest('.plot-card, .ProseMirror, .milkdown-top-bar, .milkdown-toolbar, .milkdown-slash-menu')) return;
  const view = editor.action(ctx => ctx.get(editorViewCtx));
  if (view.state.selection instanceof NodeSelection && objectId(view.state.selection.node)) {
    cards.get(objectId(view.state.selection.node))?.continueWriting();
  }
});

document.getElementById('editor').addEventListener('keydown', event => {
  if (event.key !== 'Escape' || event.defaultPrevented) return;
  const view = editor.action(ctx => ctx.get(editorViewCtx));
  if (event.target !== view.dom) return;
  if (!(view.state.selection instanceof NodeSelection)) return;
  const card = cards.get(objectId(view.state.selection.node));
  if (!card) return;
  event.preventDefault();
  event.stopPropagation();
  card.continueWriting();
}, true);

new QWebChannel(qt.webChannelTransport, async channel => {
  bridge = channel.objects.notebook;
  const config = JSON.parse(await new Promise(resolve => bridge.configuration(resolve)));
  strings = config.strings;
  colormaps = config.colormaps;
  scales = config.scales;
  configureShell();
  const crepe = new Crepe({
    root: document.getElementById('editor'),
    features: { [Crepe.Feature.TopBar]: true },
    featureConfigs: {
      [Crepe.Feature.TopBar]: {
        buildTopBar: builder => {
          for (const group of builder.build()) {
            for (const item of group.items) {
              if (!item.icon) continue;
              const label = item.key.replaceAll('-', ' ').replace(/^./, character => character.toUpperCase());
              item.icon = `<span data-format-command="${item.key}" role="img" title="${label}" aria-label="${label}">${item.icon}</span>`;
            }
          }
        },
      },
      [Crepe.Feature.Placeholder]: { text: strings.placeholder },
      [Crepe.Feature.ImageBlock]: {
        onUpload: file => new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result);
          reader.onerror = () => reject(new Error(strings.image_failed));
          reader.readAsDataURL(file);
        }),
        onImageLoadError: () => bridge.failed(strings.image_failed),
      },
      [Crepe.Feature.BlockEdit]: {
        buildMenu: builder => builder.addGroup('sciview', strings.scientific_group).addItem('plot', {
          label: strings.plot_block,
          icon: plotIcon,
          onRun: ctx => {
            ctx.get(commandsCtx).call(clearTextInCurrentBlockCommand.key);
            bridge.insertWaterfall();
          },
        }),
      },
    },
  });
  editor = crepe.editor;
  // Serializing and shipping the whole document on every keystroke is the main typing cost;
  // coalesce it. Saves and snapshots read the editor directly through flush().
  editor.config(ctx => {
    ctx.get(listenerCtx).updated((_ctx, doc) => {
      updateEmptyState(doc);
      if (suppress) {
        updateOutline();
        return;
      }
      clearTimeout(syncTimer);
      // The document is reported as it is when the timer fires: the one it was armed for may be
      // older than a save, or belong to a notebook that has since been replaced.
      syncTimer = setTimeout(syncDocument, 250);
    });
  }).use(plotViews);
  await crepe.create();
  const toolbar = document.querySelector('.milkdown-top-bar');
  toolbar.setAttribute('role', 'toolbar');
  toolbar.setAttribute('aria-label', strings.formatting);
  // Crepe appends its document to the root; the empty-document actions follow it.
  document.getElementById('editor').append(emptyState);
  updateEmptyState();
  bridge.ready();
});
