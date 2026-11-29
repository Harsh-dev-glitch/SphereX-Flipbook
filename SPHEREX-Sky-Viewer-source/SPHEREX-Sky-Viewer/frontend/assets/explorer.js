import { coordinateDegrees, dateLabel, nextFrameIndex, coordinateLink } from './controls.js';

const $ = (id) => document.getElementById(id);
const state = { aladin: null, A: null, enginePromise: null, config: null, targets: [], sequence: null, frames: [], index: 0, currentImage: null, playing: false, loop: true, timer: null, busy: false, frameBusy: false, requestSerial: 0, overlays: {}, spectrum: null };
const frameImages = new Map();

function message(text, type = '') {
  $('message').textContent = text;
  $('message').className = `message ${type}`;
}
function empty(title, detail) {
  $('viewer-state').hidden = false;
  $('viewer-state').querySelector('h1').textContent = title;
  $('viewer-state').querySelector('p').textContent = detail;
}
function busy(value) {
  state.busy = value;
  for (const id of ['search-button', 'apply-settings', 'refresh', 'spectrum', 'examples']) $(id).disabled = value;
  $('job-progress').hidden = !value;
  $('coordinate-search').setAttribute('aria-busy', String(value));
}

async function api(url, data = null) {
  const options = data ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) } : {};
  const response = await fetch(url, options);
  let payload;
  try { payload = await response.json(); } catch { throw new Error('The server returned an unreadable response.'); }
  if (!response.ok) {
    let error = payload.detail;
    if (Array.isArray(error)) error = error.map((item) => item.msg).join('; ');
    throw new Error(typeof error === 'string' ? error : `Request failed (${response.status}).`);
  }
  return payload;
}

async function engine() {
  if (state.aladin) return state.aladin;
  if (!state.enginePromise) state.enginePromise = (async () => {
    const { default: A } = await import('./vendor/aladin-lite/dist/aladin.js');
    await A.init;
    state.A = A;
    const aladin = A.aladin('#sky-viewer', {
      target: '0 +0', fov: 0.1, cooFrame: 'ICRSd', projection: 'TAN',
      mode: 'dark', backgroundColor: '#242628',
      survey: A.image('/assets/blank.fits', { name: 'Empty viewport · not an observation', imgFormat: 'fits', opacity: 0.000001, minCut: 0, maxCut: 1 }),
      showLayersControl: false, showFullscreenControl: false, showZoomControl: false,
      showSimbadPointerControl: false, showCooGridControl: false, showSettingsControl: false,
      showSelectionModeControl: false, showColorPickerControl: false,
      showShareControl: false, showStatusBar: false, showFrame: false,
      showFov: false, showCooLocation: false, showProjectionControl: false,
      showContextMenu: false, showReticle: true, reticleColor: '#d8e5d9', reticleSize: 14,
      log: false, inertia: false, lockNorthUp: true, hipsList: []
    });
    state.aladin = aladin;
    aladin.on('positionChanged', ({ ra, dec }) => { $('view-coordinates').textContent = `RA ${ra.toFixed(6)}° / Dec ${dec.toFixed(6)}°`; });
    aladin.on('zoomChanged', () => { if (state.playing) pause(); });
    return aladin;
  })();
  try { return await state.enginePromise; }
  catch (error) { state.enginePromise = null; throw new Error(`Aladin could not initialize. WebGL2 must be supported and enabled. ${String(error).slice(0, 140)}`); }
}

function inputRequest(refresh = false) {
  const { ra, dec } = coordinateDegrees($('ra').value, $('dec').value);
  return { ra, dec, fov_arcmin: Number($('fov').value), detector: Number($('detector').value), channel: Number($('channel').value), release: $('release').value, mode: $('mode').value, stack_days: Number($('stack-days').value), subtract_zodi: $('subtract-zodi').checked, mask_bad: $('mask-bad').checked, deep: $('deep').checked, max_frames: 12, refresh };
}
function urlUpdate(request) {
  history.replaceState(null, '', coordinateLink(location.origin, request, document.body.dataset.embed === 'true'));
}
function channelOptions() {
  const detector = Number($('detector').value);
  const old = Number($('channel').value) || 9;
  $('channel').replaceChildren();
  const entries = state.config?.channels.filter((item) => item.detector === detector) || [];
  for (const channel of entries) {
    const option = new Option(`C${String(channel.channel).padStart(2, '0')} · ${channel.wavelength_um.toFixed(3)} µm${channel.blank_in_dr1_cube ? ' · dichroic' : ''}`, channel.channel);
    $('channel').add(option);
  }
  if (!entries.length) $('channel').add(new Option('Channel 9', '9'));
  $('channel').value = String(old);
}

async function pollJob(job) {
  const started = Date.now();
  while (job.state === 'running') {
    $('job-progress').querySelector('progress').value = job.progress || 0;
    $('progress-message').textContent = job.message || 'Preparing observations…';
    if (Date.now() - started > 12 * 60 * 1000) throw new Error('This preparation job is taking too long. It may continue on the server; retry once it finishes.');
    await new Promise((resolve) => setTimeout(resolve, 1000));
    job = await api(`/api/jobs/${job.job_id}`);
  }
  if (job.state === 'error') throw new Error(job.error || job.message || 'Observation retrieval failed.');
  return job.result;
}

function removeFrames() {
  if (state.aladin) {
    for (const layer of frameImages.values()) {
      try { state.aladin.removeImageLayer(layer.layer); } catch { /* Layer may not have finished loading. */ }
    }
    for (const catalog of Object.values(state.overlays)) {
      try { state.aladin.removeOverlay(catalog); } catch { /* Not on the view. */ }
    }
  }
  state.overlays = {};
  frameImages.clear();
  state.currentImage = null;
  for (const id of ['gaia', 'wise']) $(id).checked = false;
}

async function loadImages(refresh = false) {
  if (state.busy) return;
  let request;
  try {
    request = inputRequest(refresh);
    $('ra').removeAttribute('aria-invalid'); $('dec').removeAttribute('aria-invalid');
  } catch (error) {
    message(error.message, 'error');
    $('ra').setAttribute('aria-invalid', 'true'); $('dec').setAttribute('aria-invalid', 'true');
    return;
  }
  pause(); removeFrames();
  state.frames = []; state.sequence = null; state.index = 0; $('coverage-note').hidden = true;
  updateControls();
  busy(true); message(''); empty('Loading the infrared sky.', 'Searching genuine observation dates. This can take a moment.');
  try {
    // Initialize first so a failed WebGL setup cannot leave an unhandled
    // rejected promise while archive retrieval continues.
    const aladin = await engine();
    const job = await api('/api/sequences', request);
    const result = await pollJob(job);
    state.sequence = result;
    state.frames = result.frames || [];
    urlUpdate(request);
    if (!state.frames.length) {
      empty('No comparable images yet.', result.message || 'Try a different wavelength channel or retry the archive.');
      message([result.message, ...(result.warnings || [])].filter(Boolean).join(' '), 'warn');
      fillErrors(result);
      return;
    }
    aladin.gotoRaDec(request.ra, request.dec); aladin.setFoV(request.fov_arcmin / 60);
    aladin.setCooGrid({ enabled: $('coordinate-grid').checked, color: '#b8cbbb', opacity: 0.25 });
    await showFrame(0, true);
    fillFrameSelectors(); fillErrors(result); updateControls();
    const channel = result.channel;
    $('data-label').textContent = result.status === 'spectral_context'
      ? `SPHEREx DR1 survey mosaic · D${request.detector} / C${request.channel} · NOT a time sequence`
      : request.mode === 'channel' ? `SPHEREx · D${request.detector} / C${request.channel} · ${channel?.wavelength_um?.toFixed(3) || '—'} µm` : `SPHEREx · D${request.detector} broadband stack`;
    message(`${state.frames.length} observation${state.frames.length === 1 ? '' : 's'}${result.cached ? ' · cached' : ''}. ${(result.warnings || []).join(' ')}`, state.frames.length === 1 || result.warnings?.length ? 'warn' : '');
  } catch (error) {
    empty('Could not load this sky patch.', error.message);
    message(error.message, 'error');
  } finally { busy(false); updateControls(); }
}

function createImage(frame, cuts, name, opacity) {
  return new Promise((resolve, reject) => {
    let done = false;
    const timeout = setTimeout(() => { if (!done) { done = true; reject(new Error('The sky image took too long to render.')); } }, 30000);
    const image = state.A.image(frame.url, {
      name, imgFormat: 'fits', opacity: opacity || 0.000001,
      colormap: frame.kind === 'subtract' ? 'rdbu' : 'grayscale', stretch: 'asinh',
      minCut: cuts?.[0] ?? 0, maxCut: cuts?.[1] ?? 1,
      successCallback: (ra, dec, fov, loaded) => { if (!done) { done = true; clearTimeout(timeout); resolve(loaded); } },
      errorCallback: (error) => { if (!done) { done = true; clearTimeout(timeout); reject(new Error(`Image rendering failed: ${String(error).slice(0, 120)}`)); } }
    });
    const layer = `frame-${frame.id}`;
    image.layer = layer;
    frameImages.set(frame.id, image);
    state.aladin.setOverlayImageLayer(image, layer);
  });
}
async function showFrame(index, recenter = false) {
  const frame = state.frames[index];
  if (!frame) return;
  state.frameBusy = true;
  const serial = ++state.requestSerial;
  try {
    await engine();
    let image = frameImages.get(frame.id);
    if (!image || !image.added) image = await createImage(frame, state.sequence.cuts, dateLabel(frame.date), 0);
    if (serial !== state.requestSerial) return;
    for (const loaded of frameImages.values()) loaded.setOpacity(loaded === image ? 1 : 0);
    state.currentImage = image; state.index = index;
    if (recenter && state.sequence?.query) {
      state.aladin.gotoRaDec(Number(state.sequence.query.ra), Number(state.sequence.query.dec));
      state.aladin.setFoV(state.sequence.query.fov_arcmin / 60);
    }
    $('viewer-state').hidden = true;
    $('return-sequence').hidden = true;
    $('observation-date').textContent = frame.is_mosaic ? `Survey mosaic · ${dateLabel(frame.date, false)} to ${dateLabel(frame.date_end, false)}` : dateLabel(frame.date);
    $('observation-date').dateTime = frame.date;
    $('frame-counter').textContent = `${index + 1} / ${state.frames.length}`;
    $('timeline').value = String(index);
    $('timeline').setAttribute('aria-valuetext', dateLabel(frame.date));
    $('coverage-note').hidden = false;
    $('coverage-note').textContent = `Usable sky: ${frame.coverage_percent ?? '—'}%. Blank pixels are unavailable or unreliable measurements. Finer display sampling does not add telescope detail.`;
    fillMetadata(frame); updateControls();
  } catch (error) { message(error.message, 'error'); pause(); }
  finally { state.frameBusy = false; }
}
function updateControls() {
  const count = state.frames.length;
  $('play').disabled = count < 2 || state.busy;
  $('previous').disabled = count < 2 || state.busy;
  $('next').disabled = count < 2 || state.busy;
  $('timeline').disabled = count < 2;
  $('timeline').max = String(Math.max(0, count - 1));
  $('recenter').disabled = !count;
  $('frame-a').disabled = count < 2; $('frame-b').disabled = count < 2;
  $('add-images').disabled = count < 2; $('subtract-images').disabled = count < 2;
  $('first-date').textContent = count ? dateLabel(state.frames[0].date, false) : 'Earlier';
  $('last-date').textContent = count ? dateLabel(state.frames.at(-1).date, false) : 'Later';
  if (!count) { $('observation-date').textContent = 'Observation date: —'; $('frame-counter').textContent = '— / —'; }
}
function pause() {
  state.playing = false; clearTimeout(state.timer);
  $('play-symbol').textContent = '▶'; $('play-label').textContent = 'Play';
  $('play').setAttribute('aria-label', 'Play time sequence');
}
async function tick() {
  if (!state.playing) return;
  const next = nextFrameIndex(state.index, state.frames.length, 1, state.loop);
  if (next === null) { pause(); return; }
  await showFrame(next);
  if (state.playing) state.timer = setTimeout(tick, 700 / Number($('speed').value));
}
function play() {
  if (state.frames.length < 2 || state.busy) return;
  if (state.playing) { pause(); return; }
  state.playing = true; $('play-symbol').textContent = 'Ⅱ'; $('play-label').textContent = 'Pause';
  $('play').setAttribute('aria-label', 'Pause time sequence');
  state.timer = setTimeout(tick, 700 / Number($('speed').value));
}
async function step(direction) {
  if (state.frameBusy) return;
  pause();
  const next = nextFrameIndex(state.index, state.frames.length, direction, state.loop);
  if (next !== null) await showFrame(next);
}

function fillFrameSelectors() {
  for (const id of ['frame-a', 'frame-b']) {
    $(id).replaceChildren();
    state.frames.forEach((frame, index) => $(id).add(new Option(`${index + 1} · ${dateLabel(frame.date, false)}`, frame.id)));
  }
  if (state.frames.length > 1) $('frame-b').selectedIndex = state.frames.length - 1;
}
function fillMetadata(frame) {
  $('metadata-summary').textContent = (frame.warnings || []).join(' ') || 'Actual observation metadata from the SPHEREx FITS cutout.';
  const values = {
    'Observation ID': frame.observation_id, 'Observation date': dateLabel(frame.date),
    'Wavelength at query': frame.wavelength_um == null ? 'Broadband / unavailable' : `${Number(frame.wavelength_um).toFixed(5)} µm`,
    'Detector / channel': `D${frame.detector} / ${frame.channel == null ? 'broadband' : `C${frame.channel}`}`,
    'Archive processing': frame.version, 'Display processing': frame.processing_version || 'original', 'Image units': frame.unit,
    'Usable coverage': frame.coverage_percent == null ? '—' : `${frame.coverage_percent}%`,
    'Bad pixels in crop': `${frame.bad_pixel_percent ?? '—'}%`,
    'Pixels with any flag': `${frame.any_flag_percent ?? '—'}% (includes informational SOURCE)`,
    'Zodiacal model': frame.zodi_subtracted ? 'Subtracted' : 'Not subtracted',
    'Quality masking': frame.mask_bad ? 'Enabled' : 'Disabled'
  };
  if (frame.date_end) values['Stack end date'] = dateLabel(frame.date_end);
  if (frame.contributing_observations) values['Stack inputs'] = frame.contributing_observations;
  $('metadata').replaceChildren();
  for (const [label, value] of Object.entries(values)) {
    const dt = document.createElement('dt'), dd = document.createElement('dd');
    dt.textContent = label; dd.textContent = value ?? '—'; $('metadata').append(dt, dd);
  }
  if (frame.source_url) {
    const dt = document.createElement('dt'), dd = document.createElement('dd'), link = document.createElement('a');
    dt.textContent = 'Archive source'; link.href = frame.source_url; link.target = '_blank'; link.rel = 'noopener'; link.textContent = 'Original SPHEREx FITS ↗'; dd.append(link); $('metadata').append(dt, dd);
  }
  $('quality-flags').replaceChildren();
  for (const flag of frame.flags || []) {
    const row = document.createElement('div'); row.textContent = `${flag.name}: ${flag.pixels} px${flag.masked ? ' · masked' : ' · informational'}`; row.title = flag.description; row.className = flag.pixels ? 'flag-present' : ''; $('quality-flags').append(row);
  }
  if (!frame.flags?.length) $('quality-flags').textContent = 'No quality-flag definitions available.';
}
function fillErrors(result) {
  $('archive-errors').replaceChildren();
  for (const text of [...(result.warnings || []), ...(result.errors || [])]) {
    const li = document.createElement('li'); li.textContent = text; $('archive-errors').append(li);
  }
}

async function arithmetic(operation) {
  if (state.frames.length < 2) return;
  pause();
  try {
    const result = await api('/api/arithmetic', { first: $('frame-a').value, second: $('frame-b').value, operation });
    const image = await createImage(result.frame, result.cuts, operation === 'subtract' ? 'A − B' : 'A + B', 0);
    for (const loaded of frameImages.values()) loaded.setOpacity(loaded === image ? 1 : 0);
    state.currentImage = image;
    $('return-sequence').hidden = false;
    $('observation-date').textContent = `${operation === 'add' ? 'A + B' : 'A − B'} · comparison product`;
    fillMetadata(result.frame); message(result.frame.warnings.join(' '), 'warn');
  } catch (error) { message(error.message, 'error'); }
}
async function overlay(kind, checkbox) {
  if (!state.sequence?.query) { checkbox.checked = false; message('Load a sky patch before adding a catalog.', 'warn'); return; }
  if (!checkbox.checked) {
    if (state.overlays[kind]) { state.aladin.removeOverlay(state.overlays[kind]); delete state.overlays[kind]; }
    return;
  }
  checkbox.disabled = true;
  try {
    const q = state.sequence.query;
    const result = await api(`/api/catalogs/${kind}?${new URLSearchParams({ ra: q.ra, dec: q.dec, fov_arcmin: q.fov_arcmin })}`);
    const catalog = state.A.catalog({ name: result.label, color: kind === 'gaia' ? '#afbdce' : '#b5c49e', sourceSize: 6, shape: 'circle', onClick: 'showPopup' });
    catalog.addSources(result.sources.map((source) => state.A.source(source.ra, source.dec, source)));
    state.aladin.addCatalog(catalog); state.overlays[kind] = catalog;
    message(`${result.sources.length} ${result.label} sources. ${result.warnings.join(' ')}`, 'warn');
  } catch (error) { checkbox.checked = false; message(error.message, 'error'); }
  finally { checkbox.disabled = false; }
}

function svgElement(tag, attributes, text) {
  const element = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, String(value));
  if (text != null) element.textContent = text;
  return element;
}
function renderSpectrum(result) {
  state.spectrum = result;
  const points = result.points || [];
  $('spectrum-output').hidden = false;
  $('spectrum-plot').replaceChildren();
  $('spectrum-description').textContent = `${points.length} real aperture measurements. ${(result.warnings || []).join(' ')}`;
  if (!points.length) { $('spectrum-description').textContent = 'No usable spectral measurements are available. No missing measurements were filled in.'; return; }
  const xmin = Math.min(...points.map((p) => p.wavelength_um)), xmax = Math.max(...points.map((p) => p.wavelength_um));
  const ymin = Math.min(...points.map((p) => p.flux_mjy)), ymax = Math.max(...points.map((p) => p.flux_mjy));
  const spanx = xmax - xmin || .1, spany = ymax - ymin || Math.max(Math.abs(ymin), 1);
  const sx = (x) => 70 + (x - xmin) / spanx * 630, sy = (y) => 205 - (y - ymin) / spany * 160;
  const plot = $('spectrum-plot');
  plot.append(svgElement('line', { x1: 70, y1: 205, x2: 710, y2: 205, class: 'axis' }), svgElement('line', { x1: 70, y1: 30, x2: 70, y2: 205, class: 'axis' }));
  for (let i = 0; i < 5; i++) {
    const x = xmin + spanx * i / 4, y = ymin + spany * i / 4;
    plot.append(svgElement('text', { x: sx(x), y: 225, 'text-anchor': 'middle' }, x.toFixed(2)), svgElement('text', { x: 62, y: sy(y) + 3, 'text-anchor': 'end' }, y.toPrecision(3)));
  }
  plot.append(svgElement('text', { x: 380, y: 246, 'text-anchor': 'middle' }, 'Wavelength [µm]'), svgElement('text', { x: 15, y: 20 }, 'Flux [mJy]'));
  for (const point of points) {
    const circle = svgElement('circle', { cx: sx(point.wavelength_um), cy: sy(point.flux_mjy), r: 3, class: 'point' });
    circle.append(svgElement('title', {}, `${point.wavelength_um.toFixed(4)} µm / ${point.flux_mjy.toPrecision(4)} mJy / ${dateLabel(point.date)}`)); plot.append(circle);
  }
}
async function spectrum() {
  if (state.busy) return;
  let request;
  try { request = inputRequest(); } catch (error) { message(error.message, 'error'); return; }
  pause(); busy(true); message('Extracting a bounded quick-look spectrum from real SPHEREx cutouts…');
  try { const result = await pollJob(await api('/api/spectra', request)); renderSpectrum(result); message((result.warnings || []).join(' '), 'warn'); }
  catch (error) { message(error.message, 'error'); }
  finally { busy(false); updateControls(); }
}
function downloadSpectrum() {
  if (!state.spectrum?.points?.length) return;
  const rows = ['wavelength_um,flux_mjy,observation_date,detector', ...state.spectrum.points.map((p) => [p.wavelength_um, p.flux_mjy, p.date, p.detector].join(','))];
  const url = URL.createObjectURL(new Blob([rows.join('\n')], { type: 'text/csv' }));
  const anchor = document.createElement('a'); anchor.href = url; anchor.download = 'spherex-quicklook-spectrum.csv'; anchor.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}
async function share(embed = false) {
  let query;
  try { query = state.sequence?.query || inputRequest(); } catch (error) { message(error.message, 'error'); return; }
  const url = coordinateLink(location.origin, query, embed);
  const text = embed ? `<iframe src="${url.replaceAll('&', '&amp;')}" title="SPHEREx Sky Explorer" width="100%" height="760" loading="lazy"></iframe>` : url;
  $('share-output').hidden = false; $('share-output').value = text;
  try { await navigator.clipboard.writeText(text); message(embed ? 'Embed code copied.' : 'Coordinate link copied.'); }
  catch { $('share-output').focus(); $('share-output').select(); message('Copy the selected link/code. Clipboard access is unavailable in this browser.'); }
}

function events() {
  $('coordinate-search').addEventListener('submit', (event) => { event.preventDefault(); loadImages(); });
  $('apply-settings').addEventListener('click', () => loadImages());
  $('refresh').addEventListener('click', () => loadImages(true));
  $('examples').addEventListener('change', () => {
    const preset = state.targets.find((item) => item.target_id === $('examples').value);
    if (!preset) return;
    $('ra').value = preset.ra.toFixed(8); $('dec').value = preset.dec.toFixed(8);
    $('fov').value = String(preset.fov_arcmin);
    if (preset.prepared_demo) {
      const q = preset.prepared_demo.query;
      for (const id of ['release', 'detector', 'mode', 'stack-days']) $(id).value = String(q[id.replace('-', '_')] ?? $(id).value);
      channelOptions(); $('channel').value = String(q.channel); $('fov').value = String(q.fov_arcmin);
      $('mask-bad').checked = q.mask_bad; $('subtract-zodi').checked = q.subtract_zodi; $('deep').checked = q.deep;
      $('mode').dispatchEvent(new Event('change'));
    }
    message(`${preset.description} Coordinates: ${preset.preset_epoch}.${preset.prepared_demo ? ` ${preset.prepared_demo.frames} genuine prepared DR1 dates available; press Search.` : ''}`, 'warn');
  });
  $('detector').addEventListener('change', channelOptions);
  $('mode').addEventListener('change', () => { $('stack-label').hidden = $('mode').value !== 'detector_stack'; $('channel').disabled = $('mode').value !== 'channel'; });
  $('play').addEventListener('click', play);
  $('previous').addEventListener('click', () => step(-1)); $('next').addEventListener('click', () => step(1));
  $('timeline').addEventListener('input', () => { pause(); showFrame(Number($('timeline').value)); });
  $('speed').addEventListener('change', () => { if (state.playing) { pause(); play(); } });
  $('loop').addEventListener('click', () => { state.loop = !state.loop; $('loop').setAttribute('aria-pressed', String(state.loop)); });
  $('recenter').addEventListener('click', () => { pause(); showFrame(state.index, true); });
  $('fullscreen').addEventListener('click', async () => {
    try { if (document.fullscreenElement) await document.exitFullscreen(); else await $('viewer-shell').requestFullscreen(); }
    catch { message('Fullscreen is unavailable here.', 'warn'); }
  });
  $('add-images').addEventListener('click', () => arithmetic('add')); $('subtract-images').addEventListener('click', () => arithmetic('subtract'));
  $('return-sequence').addEventListener('click', () => showFrame(state.index));
  $('gaia').addEventListener('change', () => overlay('gaia', $('gaia'))); $('wise').addEventListener('change', () => overlay('wise', $('wise')));
  $('coordinate-grid').addEventListener('change', () => state.aladin?.setCooGrid({ enabled: $('coordinate-grid').checked, color: '#b8cbbb', opacity: 0.25 }));
  $('spectrum').addEventListener('click', spectrum); $('spectrum-download').addEventListener('click', downloadSpectrum);
  $('share').addEventListener('click', () => share()); $('embed').addEventListener('click', () => share(true));
  document.addEventListener('visibilitychange', () => { if (document.hidden) pause(); });
  document.addEventListener('keydown', (event) => {
    if (['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON'].includes(document.activeElement?.tagName) || !state.frames.length) return;
    if (event.key === ' ') { event.preventDefault(); play(); }
    if (event.key === 'ArrowLeft') { event.preventDefault(); step(-1); }
    if (event.key === 'ArrowRight') { event.preventDefault(); step(1); }
  });
}

async function init() {
  events();
  const params = new URLSearchParams(location.search);
  if (params.get('embed') === '1') document.body.dataset.embed = 'true';
  try {
    const [config, presets] = await Promise.all([api('/api/config'), api('/api/targets')]);
    state.config = config; state.targets = presets.targets;
    for (const target of state.targets) $('examples').add(new Option(target.name, target.target_id));
    $('release').replaceChildren();
    for (const [key, value] of Object.entries(config.releases)) $('release').add(new Option(value.label, key));
    for (const id of ['ra', 'dec', 'detector', 'channel', 'release', 'mode']) if (params.has(id)) $(id).value = params.get(id);
    if (params.has('fov_arcmin')) {
      const fov = Number(params.get('fov_arcmin'));
      if (![1,3,6,10,20,30].includes(fov)) { message('Choose a sky area from 1 to 30 arcmin. This preview does not support larger areas.', 'error'); document.body.dataset.appReady = 'true'; return; }
      $('fov').value = String(fov);
    }
    channelOptions();
    if (params.has('channel')) $('channel').value = params.get('channel');
    $('mode').dispatchEvent(new Event('change'));
    if (params.has('ra') && params.has('dec')) loadImages();
  } catch (error) { message(`Could not read application settings: ${error.message}`, 'error'); }
  // Engine loads on demand, so the static Figma-like empty state stays light.
  document.body.dataset.appReady = 'true';
}
init();
