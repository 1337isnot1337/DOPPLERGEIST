'use strict';
const $ = id => document.getElementById(id);
const terminal = new Set(['needs_input', 'succeeded', 'inconclusive', 'failed', 'cancelled']);
let activeJob = null, renderedJob = null, timer = null, maxBytes = 100 * 1024 * 1024;
let artifactJob = null, artifactPaths = new Set(), artifactMeta = new Map(), mediaJob = null, mediaIndex = null;
let reviews = {schema_version: 1, labels: {}}, groupReviews = {schema_version: 1, groups: {}}, evidenceKey = '';
let groupMerges = {schema_version: 1, merges: []}, manualLines = {schema_version: 1, lines: {}};
let mergeSelection = new Set(), focusGroupId = null, focusGeometry = null, focusLine = null, focusLineSaved = false, focusLineGroup = null, focusLineDirty = false;
let focusCropCache = new Map(), focusCropPending = new Map();
let focusLineAuto = null, autoFitCache = new Map();
let focusAudioKey = '', focusAudioBusy = false;
let hideFalsePositives = false, hideFlaggedShapes = false, reanalysisPending = false;
let collapsedGroups = new Set(), groupsInitializedForJob = null;
let selectedGroup = null, overviewJob = null, overviewMeta = null;
const GROUP_REVIEW_MODE = true;
let groupSort = 'time', sourceReview = null, keyboardHelpVisible = false;
let groupFilter = 'all', overviewFullBand = false;
let hypothesisMap = null, candidateSignature = '';
try { hideFalsePositives = localStorage.getItem('dopplergeist-hide-false') === '1'; } catch (_) { /* optional */ }
try { hideFlaggedShapes = localStorage.getItem('dopplergeist-hide-flagged') === '1'; } catch (_) { /* optional */ }
try {
  const savedSort = localStorage.getItem('dopplergeist-group-sort');
  if (['time', 'flagged', 'plausibility', 'ridges'].includes(savedSort)) groupSort = savedSort;
} catch (_) { /* optional */ }
const GROUP_SORTS = {time: 'Time', flagged: 'Most flagged', plausibility: 'Plausibility', ridges: 'Most ridges'};
const LOW_SHARED_OBSERVATION_FRACTION = 0.25;
const BROAD_FREQUENCY_SPAN_RATIO = 8;
const node = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
const artifactUrl = (id, path) => `/api/jobs/${id}/artifacts/${path.split('/').map(encodeURIComponent).join('/')}`;
const REVIEW_LABELS = {confirmed: 'Confirmed curve', false_positive: 'False positive', unreviewed: 'Unreviewed'};
const reviewLabel = event => reviews.labels?.[event.event_id]?.label || 'unreviewed';
const reviewNote = event => reviews.labels?.[event.event_id]?.note || '';
function resetEvidence() {
  artifactJob = null; artifactPaths = new Set(); artifactMeta = new Map();
  mediaJob = null; mediaIndex = null;
  reviews = {schema_version: 1, labels: {}};
  groupReviews = {schema_version: 1, groups: {}};
  groupMerges = {schema_version: 1, merges: []};
  manualLines = {schema_version: 1, lines: {}};
  mergeSelection = new Set(); focusGroupId = null; focusGeometry = null; focusLine = null; focusLineSaved = false; focusLineGroup = null; focusLineDirty = false;
  focusCropCache = new Map(); focusCropPending = new Map();
  focusLineAuto = null; autoFitCache = new Map();
  focusAudioKey = ''; focusAudioBusy = false;
  const focusDialog = $('group-focus');
  if (focusDialog?.open) focusDialog.close();
  selectedGroup = null; overviewJob = null; overviewMeta = null;
  overviewFullBand = false;
  const fullBand = $('overview-full-band');
  if (fullBand) fullBand.checked = false;
  groupFilter = 'all';
  evidenceKey = '';
  candidateSignature = '';
  if (hypothesisMap) { hypothesisMap.remove(); hypothesisMap = null; }
  collapsedGroups = new Set(); groupsInitializedForJob = null; sourceReview = null;
}
function hasArtifact(id, path) {
  return artifactJob === id && artifactPaths.has(path);
}
function artifactVersion(id, path) {
  if (artifactJob !== id) return null;
  return artifactMeta.get(path)?.mtime_ns ?? null;
}
function openLightbox(src, alt) {
  const dialog = $('lightbox'), image = $('lightbox-image');
  if (!dialog || !image) { window.open(src, '_blank', 'noopener'); return; }
  image.src = src; image.alt = alt;
  if (typeof dialog.showModal === 'function') dialog.showModal();
  else dialog.hidden = false;
}
// Older services and unavailable capability responses expose only legacy CONUS.
const CONUS_PROFILE = {country: 'US', coverage: 'conus', name: 'Contiguous United States (CONUS)', bounds_wsen: [-125, 24, -66, 50]};
let countryProfiles = [CONUS_PROFILE], areaControl = null, countrySelectionSupported = false;
const BOUND_INPUTS = ['bbox-w', 'bbox-s', 'bbox-e', 'bbox-n'];

function selectedProfile() {
  const profile = countryProfiles.find(item => item.country === $('country').value);
  if (!profile) throw new Error('Choose a country supported by this service.');
  return profile;
}

function setCountryProfiles(values, defaultCountry = 'US') {
  const profiles = values === undefined ? [CONUS_PROFILE] : values;
  const countries = new Set();
  if (!Array.isArray(profiles) || !profiles.length || profiles.some(profile => {
    if (!profile || !/^[A-Z]{2}$/.test(profile.country) || typeof profile.coverage !== 'string' || !profile.coverage
        || typeof profile.name !== 'string' || !profile.name.trim() || countries.has(profile.country)) return true;
    countries.add(profile.country);
    const b = profile.bounds_wsen;
    return !Array.isArray(b) || b.length !== 4 || b.some(value => !Number.isFinite(value))
      || !(-180 <= b[0] && b[0] < b[2] && b[2] <= 180 && -90 <= b[1] && b[1] < b[3] && b[3] <= 90);
  })) throw new Error('The service returned an invalid country catalog.');
  const previous = countryProfiles.find(profile => profile.country === $('country').value);
  countryProfiles = profiles.map(profile => ({...profile, bounds_wsen: profile.bounds_wsen.slice()}));
  countrySelectionSupported = values !== undefined;
  // Newer services label each profile with a continent; group those options.
  const groups = new Map();
  for (const profile of countryProfiles) {
    const option = node('option', profile.name); option.value = profile.country;
    const label = typeof profile.continent === 'string' ? profile.continent : '';
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(option);
  }
  $('country').replaceChildren(...[...groups].flatMap(([label, options]) => {
    if (!label) return options;
    const group = document.createElement('optgroup'); group.label = label; group.append(...options); return [group];
  }));
  $('country').value = countries.has(previous?.country) ? previous.country
    : (countries.has(defaultCountry) ? defaultCountry : countryProfiles[0].country);
  const current = selectedProfile();
  const changed = !previous || previous.country !== current.country
    || previous.bounds_wsen.some((value, index) => value !== current.bounds_wsen[index]);
  if (areaControl) areaControl.refreshCountry(changed);
  $('supported-areas').textContent = countryProfiles.length > 10
    ? `${countryProfiles.length} countries and territories, grouped by continent in the country selector`
    : countryProfiles.map(profile => profile.name).join('; ');
  if (renderedJob) renderCoverage(renderedJob.coverage, renderedJob.status);
}

function renderCoverage(coverage, status) {
  const limitations = $('limitations'), container = $('coverage');
  limitations.replaceChildren(); container.replaceChildren();
  if (!coverage || !terminal.has(status)) return;
  // Jobs saved before technical_details existed mix both kinds in limitations.
  const plain = coverage.technical_details ? coverage.limitations || [] : [];
  if (plain.length) {
    const list = node('ul');
    list.append(...plain.map(text => node('li', text)));
    limitations.append(node('h3', 'Limits of this result'), list);
  }
  const details = node('details');
  details.append(node('summary', 'Technical details'),
    node('p', `Search ${coverage.search_complete ? 'complete' : 'incomplete'} · flight data ${coverage.data_status}`, 'help'));
  const area = coverage.requested_area;
  if (area) {
    const profile = countryProfiles.find(item => (!area.country || item.country === area.country)
      && (!area.coverage || item.coverage === area.coverage));
    const name = profile?.name || ({US: CONUS_PROFILE.name, DE: 'Germany'})[area.country]
      || ({conus: CONUS_PROFILE.name, germany: 'Germany'})[area.coverage] || area.country || area.coverage || 'unspecified';
    const bounds = area.bounds_wsen;
    const full = bounds && profile && bounds.every((value, index) => value === profile.bounds_wsen[index]);
    details.append(node('p', bounds && !full
      ? `Requested ${name} bounds (west, south, east, north): ${bounds.map(value => typeof value === 'number' ? value.toFixed(6) : value).join(', ')}`
      : `Requested area: ${name}`, 'help'));
  }
  for (const text of coverage.technical_details || coverage.limitations || []) details.append(node('p', text, 'help'));
  if (coverage.missing_data?.length) details.append(node('p', `Missing: ${coverage.missing_data.join('; ')}`, 'help'));
  container.append(details);
}
async function api(path, options) {
  let response;
  try { response = await fetch(path, options); }
  catch (_) { throw new Error('the service did not answer. Check that it is still running'); }
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || `Request failed (${response.status})`);
  return value;
}
let connectionLost = false;

function showError(message = '') {
  $('connection').textContent = message;
  $('group-focus-error').textContent = $('group-focus')?.open ? message : '';
}

function uploadError(message, field) {
  $('upload-error').textContent = message;
  $('upload-error').scrollIntoView({block: 'nearest'});
  if (field) $(field).focus({preventScroll: true});
}

// The service draws one missing curve image at a time, and a browser opens only about six
// connections to a host. Asking for one at a time keeps the page responsive.
const waitingImages = [];
let imageRequested = false;
const drawnImages = new IntersectionObserver(entries => {
  for (const {isIntersecting, target} of entries) {
    if (!isIntersecting) continue;
    drawnImages.unobserve(target);
    waitingImages.push(target);
  }
  requestNextImage();
}, {rootMargin: '200px'});

function requestNextImage() {
  if (imageRequested) return;
  let image;
  do { image = waitingImages.shift(); } while (image && !image.isConnected);
  if (!image) return;
  imageRequested = true;
  const finished = () => { imageRequested = false; requestNextImage(); };
  image.addEventListener('load', finished, {once: true});
  image.addEventListener('error', finished, {once: true});
  image.src = image.dataset.src;
}

const STATUS_TEXT = {queued: 'Waiting in queue', running: 'Running', needs_input: 'Needs input', succeeded: 'Location supported',
  inconclusive: 'Inconclusive', failed: 'Failed', cancelled: 'Cancelled', unreadable: 'Unreadable'};

const RECENT_JOBS = 12, MOST_JOBS = 200;
let recentLimit = RECENT_JOBS, recentTimer = null, recentShown = '';

async function renderRecent() {
  let jobs;
  try { ({jobs} = await api(`/api/jobs?limit=${Math.min(recentLimit + 1, MOST_JOBS)}`)); }
  catch (_) { jobs = null; /* The list is optional. Other requests report a lost connection. */ }
  // Jobs change while another one is open, so look again as long as one is unfinished.
  clearTimeout(recentTimer);
  if (!jobs || jobs.some(job => ['queued', 'running'].includes(job.status))) recentTimer = setTimeout(updateRecent, 10000);
  const shown = JSON.stringify([jobs, activeJob, recentLimit]);
  if (!jobs || shown === recentShown) return;
  recentShown = shown;
  $('older-jobs').hidden = jobs.length <= recentLimit;
  const focused = document.activeElement?.closest('#recent a')?.href;
  $('recent').replaceChildren(...jobs.slice(0, recentLimit).map(job => {
    const item = node('li'), link = node('a', job.filename || `Job ${job.job_id.slice(0, 12)}`);
    link.href = `/?job=${job.job_id}`;
    if (job.job_id === activeJob) link.setAttribute('aria-current', 'page');
    const details = [STATUS_TEXT[job.status] || job.status];
    if (job.submitted_at) details.push(new Date(job.submitted_at).toLocaleString([], {dateStyle: 'medium', timeStyle: 'short'}));
    if (job.duration_s) details.push(formatDuration(job.duration_s));
    details.push(job.time_window ? `recorded ${job.time_window.start_utc.slice(0, 16).replace('T', ' ')} UTC` : 'no recording time');
    item.append(link, node('span', details.join(' · ')));
    return item;
  }));
  $('recent-panel').hidden = !jobs.length;
  if (focused) [...$('recent').querySelectorAll('a')].find(link => link.href === focused)?.focus({preventScroll: true});
}
function updateRecent() { if (!document.hidden) void renderRecent(); }
document.addEventListener('visibilitychange', updateRecent);
function renderArtifacts(id, items, {status, reason_code: reason, coverage}) {
  artifactJob = id; artifactPaths = new Set(items.map(item => item.path));
  artifactMeta = new Map(items.map(item => [item.path, item]));
  // A timed-out job can resume even when earlier stages reported full coverage.
  const unfinished = status === 'inconclusive' && (reason === 'work_limit' || !coverage?.search_complete);
  $('resume').hidden = !(['cancelled', 'failed'].includes(status) || unfinished)
    || !items.some(item => item.path === 'resume.json' || item.path.startsWith('reviewed-events/'));
  $('artifacts').replaceChildren(); $('diagnostics').replaceChildren();
  for (const item of items) {
    const href = artifactUrl(id, item.path);
    const li = node('li'); const a = node('a', item.path); a.href = href; a.download = '';
    li.append(a, node('span', ` · ${(item.bytes / 1024).toFixed(1)} KB`, 'muted')); $('artifacts').append(li);
    const perCurveImage = /^discovery\/[^/]+\.png$/i.test(item.path)
      && item.path !== 'discovery/discovery.png';
    if (/\.png$/i.test(item.path) && !perCurveImage
        && /event|spectro|discovery|model|location/i.test(item.path)) {
      const figure = node('figure', undefined, 'diagnostic'); const img = node('img');
      img.src = href; img.alt = `Analysis evidence: ${item.path}`; img.loading = 'lazy';
      figure.append(img, node('figcaption', item.path)); $('diagnostics').append(figure);
    }
  }
  const diagnostics = $('diagnostics-details');
  if (diagnostics) diagnostics.hidden = !$('diagnostics').children.length;
}

async function loadMediaIndex(id) {
  if (mediaJob === id) return;
  mediaJob = id; mediaIndex = null;
  if (!hasArtifact(id, 'discovery/event-media.json')) return;
  try {
    const value = await api(artifactUrl(id, 'discovery/event-media.json'));
    if (mediaJob === id && value && typeof value === 'object') mediaIndex = value;
  } catch (_) { /* Older or partial jobs may not have a readable media index. */ }
}

async function refreshEvidence(id, value, force = false) {
  if (id !== activeJob || !value) return;
  const key = `${id}:${value.status}:${value.progress ?? ''}:${value.events?.length || 0}:${(value.review?.excluded_event_ids || []).join(',')}`;
  if (!force && key === evidenceKey) return;
  evidenceKey = key;
  try {
    const [reviewValue, artifactValue, groupValue, mergeValue, lineValue] = await Promise.all([
      api(`/api/jobs/${id}/reviews`),
      api(`/api/jobs/${id}/artifacts`),
      api(`/api/jobs/${id}/group-reviews`).catch(() => ({schema_version: 1, groups: {}})),
      api(`/api/jobs/${id}/group-merges`).catch(() => ({schema_version: 1, merges: []})),
      api(`/api/jobs/${id}/manual-lines`).catch(() => ({schema_version: 1, lines: {}})),
    ]);
    if (id !== activeJob) return;
    reviews = reviewValue;
    groupReviews = groupValue;
    groupMerges = mergeValue;
    manualLines = lineValue;
    renderArtifacts(id, artifactValue.artifacts, value);
    await loadMediaIndex(id);
    await loadOverview(id);
    if (id !== activeJob) return;
    renderOverview(value);
    renderEvents(value);
  } catch (error) {
    evidenceKey = '';
    if (id === activeJob) showError(`Could not read curve evidence: ${error.message}`);
  }
}

async function loadOverview(id) {
  if (overviewJob === id) return;
  overviewJob = id;
  overviewMeta = null;
  if (!hasArtifact(id, 'discovery/overview.json')) return;
  try {
    const value = await api(artifactUrl(id, 'discovery/overview.json'));
    if (overviewJob === id && value && typeof value === 'object') overviewMeta = value;
  } catch (_) {
    // Older jobs may not have the full-spectrogram overview.
  }
}
function coordinateCopyControl(lat, lon) {
  const control = node('div', undefined, 'coordinate-copy');
  const button = node('button', 'Copy coordinates', 'secondary');
  const status = node('span', '', 'help');
  const coordinates = `${lat.toFixed(6)}, ${lon.toFixed(6)}`;
  let resetTimer = null;

  button.type = 'button';
  button.setAttribute('aria-label', `Copy coordinates ${coordinates}`);
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  status.setAttribute('aria-atomic', 'true');

  button.addEventListener('click', async () => {
    clearTimeout(resetTimer);
    status.textContent = '';
    button.disabled = true;
    try {
      if (!navigator.clipboard
          || typeof navigator.clipboard.writeText !== 'function') {
        throw new Error('Clipboard unavailable');
      }
      await navigator.clipboard.writeText(coordinates);
      status.textContent = 'Copied!';
      resetTimer = setTimeout(() => { status.textContent = ''; }, 2500);
    } catch (_) {
      status.textContent = 'Copy failed. Select and copy the coordinates above.';
    } finally {
      button.disabled = false;
    }
  });

  control.append(button, status);
  return control;
}

const STAGES = [
  ['intake', 'Audio intake'], ['discovery', 'Event discovery'], ['acquisition', 'Flight data'],
  ['search', 'Location search'], ['refinement', 'Refinement'], ['decision', 'Decision'],
];

const countLabel = (count, noun) => `${count} ${noun}${count === 1 ? '' : 's'}`;

function formatDuration(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const h = Math.floor(total / 3600), m = Math.floor((total % 3600) / 60), s = total % 60;
  if (h) return `${h} h ${m} min`;
  if (m) return `${m} min ${s} s`;
  return `${s} s`;
}

const shortTime = value => value.replace('T', ' ').replace(/(\.\d+)?Z$/, '');

function stageLabel(value) {
  if (terminal.has(value.status)) return '';
  if (value.status === 'queued') return 'Waiting in queue';
  const index = STAGES.findIndex(([name]) => name === value.stage);
  const label = index < 0 ? (value.stage || '').replaceAll('_', ' ')
    : `Step ${index + 1}/${STAGES.length}: ${STAGES[index][1]}`;
  const elapsed = Number.isFinite(value.elapsed_seconds) ? ` · ${formatDuration(value.elapsed_seconds)} elapsed` : '';
  return `${label}${elapsed}`;
}

// The aircraft of a candidate by registration, each with its track of that day.
function aircraftLinks(candidate, names = {}) {
  const list = node('span');
  const flights = new Map(candidate.flight_ids.map(flight => [flight.split(/[@:]/)[0], names[flight] || flight]));
  for (const [address, name] of flights) {
    const link = node('a', name);
    link.href = `https://adsb.lol/?icao=${encodeURIComponent(address)}&showTrace=${candidate.recording_start_utc.slice(0, 10)}`;
    link.title = 'Show the track of this aircraft on adsb.lol';
    link.target = '_blank'; link.rel = 'noopener noreferrer';
    list.append(list.childNodes.length ? ', ' : '', link);
  }
  return list;
}

function mapLink(candidate, text) {
  const link = node('a', text);
  link.href = `https://www.openstreetmap.org/?mlat=${candidate.lat}&mlon=${candidate.lon}#map=14/${candidate.lat}/${candidate.lon}`;
  link.target = '_blank'; link.rel = 'noopener noreferrer';
  return link;
}

// Neighbouring points of one flyover fill the first ranks. The service lists the first
// place, the best place of other aircraft, and places of the same aircraft more than 1 km apart.
function listedPlaces(value) {
  const places = (value.places || [])
    .map(place => ({...place, candidate: value.candidates[place.rank - 1]}))
    .filter(place => place.candidate);
  if (!places.length && value.candidates.length) places.push({rank: 1, candidate: value.candidates[0]});
  return value.status === 'succeeded' ? places.slice(0, 1) : places;
}

// The fit is the score per matched flyover, at most 1. Jobs without one show only the score.
function hasPoorFit(value) {
  return (value.places?.[0]?.fit ?? 1) < 0.5;
}

// Green scores as well as the first place, red half as much or less. After a poor fit nothing is green.
function scoreColor(score, value) {
  const best = hasPoorFit(value) ? Infinity : value.candidates[0].score;
  const share = best > 0 ? Math.max(0, Math.min(1, 2 * score / best - 1)) : 0;
  return `hsl(${Math.round(120 * share)} 85% 50%)`;
}

function placeNumber(number, color) {
  const label = node('span', String(number), 'place-number');
  label.style.background = color;
  return label;
}

function otherPlaces(value) {
  const others = listedPlaces(value).slice(1);
  if (!others.length) return '';
  const section = node('section', undefined, 'other-places');
  section.append(node('h3', 'Other possible places'),
    node('p', 'The best place of other aircraft, and other places for the same one. A wrong place can rank first.', 'help'));
  const table = node('table'), head = node('tr');
  for (const title of ['No.', 'Place', 'Aircraft', 'From the first', 'Score']) {
    const cell = node('th', title); cell.scope = 'col'; head.append(cell);
  }
  const body = node('tbody');
  others.forEach(({candidate, distance_m: distance}, index) => {
    const row = node('tr');
    const cells = [placeNumber(index + 2, scoreColor(candidate.score, value)),
      mapLink(candidate, `${candidate.lat.toFixed(5)}, ${candidate.lon.toFixed(5)}`),
      aircraftLinks(candidate, value.aircraft), `${(distance / 1000).toFixed(1)} km`, candidate.score.toFixed(3)];
    for (const content of cells) { const cell = node('td'); cell.append(content); row.append(cell); }
    body.append(row);
  });
  const top = node('thead'); top.append(head); table.append(top, body);
  section.append(table);
  return section;
}

function bestPlaceCard(value) {
  const candidate = value.candidates[0], fit = value.places?.[0]?.fit, poor = hasPoorFit(value);
  const card = node('div', undefined, `candidate top-candidate${poor ? ' poor-fit' : ''}`);
  card.append(node('strong', `1. ${candidate.lat.toFixed(6)}, ${candidate.lon.toFixed(6)}`));
  const facts = node('p', undefined, 'candidate-facts');
  let score = `Score ${candidate.score.toFixed(3)} · ranking only`;
  if (Number.isFinite(fit)) {
    facts.append(node('span', poor ? 'Poor fit' : value.status === 'succeeded' ? 'Supported' : 'Unconfirmed', 'fit'));
    score = `Score ${candidate.score.toFixed(3)} (${fit.toFixed(2)} per flyover) · ranking only`;
  }
  facts.append(node('span', score));
  if (candidate.uncertainty) {
    const u = candidate.uncertainty;
    facts.append(node('span', u.kind === 'calibrated'
      ? `Calibrated uncertainty: ${u.radius_m.toFixed(0)} m · ${u.method.replaceAll('_', ' ')}`
      : `Shifts by up to ${u.radius_m.toFixed(0)} m when the assumptions vary`));
    if (u.coverage_probability !== undefined) facts.append(node('span', `Calibrated coverage: ${(100 * u.coverage_probability).toFixed(0)}% · ${u.calibration_reference}`));
  } else facts.append(node('span', 'How far off the place may be is not known'));
  card.append(facts);
  const trip = node('p', undefined, 'candidate-trip');
  const aircraft = node('span', 'Aircraft: '); aircraft.append(aircraftLinks(candidate, value.aircraft));
  trip.append(aircraft);
  trip.append(node('span', `Estimated recording start: ${shortTime(candidate.recording_start_utc)} UTC`));
  card.append(trip);
  const links = node('div', undefined, 'candidate-links');
  links.append(mapLink(candidate, 'OpenStreetMap'));
  if (Number.isFinite(candidate.lat) && Number.isFinite(candidate.lon)) {
    links.append(coordinateCopyControl(candidate.lat, candidate.lon));
  }
  card.append(links);
  const help = node('details');
  help.append(node('summary', 'What the numbers mean'),
    node('p', 'The score ranks the possible places. Nearby points can score about the same, and the first place can be wrong. The colours compare each score with the highest score. They do not show the chance of finding the recording location.', 'help'));
  if (Number.isFinite(fit)) {
    help.append(node('p', 'Each matched flyover contributes up to one point. The page flags an average below 0.50 as a poor fit and shows every point in red. This display rule does not affect the decision.', 'help'));
  }
  if (candidate.uncertainty && candidate.uncertainty.kind !== 'calibrated') {
    help.append(node('p', 'For the shift, the fit was repeated with slightly different values for the speed of sound, the aircraft height, the start time and the measured pitch. The true place can be farther away than this.', 'help'));
  }
  card.append(help);
  return card;
}

function pointPopup(title, candidate, names = {}) {
  const popup = node('div', undefined, 'hypothesis-popup');
  popup.append(node('strong', title));
  popup.append(node('p', `${candidate.lat.toFixed(6)}, ${candidate.lon.toFixed(6)}`));
  popup.append(node('p', `Score ${candidate.score.toFixed(3)} · ranking only`));
  if (candidate.flight_ids?.length) {
    popup.append(node('p', `Aircraft: ${[...new Set(candidate.flight_ids.map(flight => names[flight] || flight))].join(', ')}`));
  }
  return popup;
}

function renderHypothesisMap(container, value) {
  if (hypothesisMap) {
    hypothesisMap.remove();
    hypothesisMap = null;
  }
  const mapped = candidate => Number.isFinite(candidate.lat) && Number.isFinite(candidate.lon);
  const points = value.candidates.map((candidate, index) => ({candidate, rank: index + 1}))
    .filter(({candidate}) => mapped(candidate));
  if (!points.length) {
    container.textContent = 'No finite candidate coordinates to map.';
    return;
  }
  if (typeof L === 'undefined') {
    container.textContent = 'Map unavailable. Candidate coordinates are listed above.';
    return;
  }
  const map = L.map(container, {scrollWheelZoom: false, worldCopyJump: true});
  hypothesisMap = map;
  const coordinates = points.map(({candidate}) => [candidate.lat, candidate.lon]);
  if (coordinates.length === 1) {
    map.setView(coordinates[0], 13);
  } else {
    map.fitBounds(L.latLngBounds(coordinates).pad(0.14), {maxZoom: 13});
  }
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);
  // A soft halo plus a small core reads as a density map while keeping every
  // ranked point individually inspectable.
  for (const {candidate} of points) {
    L.circleMarker([candidate.lat, candidate.lon], {
      radius: 16, stroke: false, fillColor: scoreColor(candidate.score, value), fillOpacity: 0.07,
      interactive: false,
    }).addTo(map);
  }
  // Draw the best last, so that it stays visible among points at almost the same place.
  for (const {candidate, rank} of points.slice().reverse()) {
    const color = scoreColor(candidate.score, value);
    L.circleMarker([candidate.lat, candidate.lon], {radius: 4.5, color: '#33413a', weight: 1, fillColor: color, fillOpacity: 0.92})
      .bindPopup(pointPopup(`Rank ${rank} of ${value.candidates.length}`, candidate, value.aircraft)).addTo(map);
  }
  listedPlaces(value).forEach(({candidate, rank}, index) => {
    if (!mapped(candidate)) return;
    const marker = L.marker([candidate.lat, candidate.lon], {
      icon: L.divIcon({className: '', html: placeNumber(index + 1, scoreColor(candidate.score, value)), iconSize: [24, 24]}),
      zIndexOffset: 1000 * (points.length - index),
    }).bindPopup(pointPopup(`Place ${index + 1} (rank ${rank} of ${value.candidates.length})`, candidate, value.aircraft)).addTo(map);
    marker.getElement().setAttribute('aria-label', `Place ${index + 1}`);
  });
  const legend = L.control({position: 'bottomright'});
  legend.onAdd = () => {
    const box = L.DomUtil.create('div', 'hypothesis-legend');
    box.append(node('strong', 'Score'));
    const levels = hasPoorFit(value) ? [['rank-low', 'poor fit']]
      : [['rank-best', 'like place 1'], ['rank-mid', 'three quarters'], ['rank-low', 'half or less']];
    for (const [cls, label] of levels) {
      const row = node('span');
      row.append(node('i', undefined, cls), document.createTextNode(label));
      box.append(row);
    }
    return box;
  };
  legend.addTo(map);
}

function hypothesisMapPanel(value) {
  const panel = node('section', undefined, 'hypothesis-map-panel');
  const head = node('div', undefined, 'hypothesis-map-head');
  head.append(node('strong', 'Map of possible places'),
    node('span', 'The numbers are the places listed above. The small dots are more points from the search.', 'help'));
  const mapElement = node('div', undefined, 'hypothesis-map');
  mapElement.setAttribute('role', 'group');
  mapElement.setAttribute('aria-label', 'Map of possible places, numbered as in the list and colored by score');
  panel.append(head, mapElement);
  setTimeout(() => {
    if (renderedJob?.job_id !== value.job_id || !document.body.contains(mapElement)) return;
    renderHypothesisMap(mapElement, value);
  }, 0);
  return panel;
}

// While this is set, the upload form edits the time and area of a saved job.
let searchAgainJob = null;
let ownFormValues = null;

function readForm() {
  return Object.fromEntries(['start', 'end', 'time-source', 'country', ...BOUND_INPUTS].map(id => [id, $(id).value]));
}

function restoreForm(values) {
  $('country').value = values.country;
  areaControl?.refreshCountry(true);
  for (const [id, value] of Object.entries(values)) $(id).value = value;
  showLocalTime();
  try { areaControl?.setBounds(readSearchBounds(), true, false); }
  catch (_) { /* The user had not finished typing the area. */ }
}

async function startSearchAgain(id) {
  if (!id) return;
  if (searchAgainJob === id) { showSearchAgainForm(); return; }
  let saved, profile;
  try {
    saved = await api(artifactUrl(id, 'request.json'));
    const {country, coverage} = saved.search;
    profile = countryProfiles.find(item => (country ? item.country === country : item.coverage === coverage));
    if (!profile) throw new Error('its search area is not offered by this service');
  } catch (error) {
    if (id === activeJob) showError(`The saved time and area cannot be used: ${error.message}.`);
    return;
  }
  if (id !== activeJob) return;
  // The next upload must not inherit the time and area of this job.
  ownFormValues ??= readForm();
  searchAgainJob = id;
  setSearchAgainForm(true);
  setJobMode(true);
  areaControl?.invalidateSize();
  const time = value => (value || '').slice(0, 19);
  const savedWindow = saved.time_window;
  $('start').value = time(savedWindow?.start_utc);
  // The field has whole seconds. Round the end up so that the window never shrinks.
  $('end').value = savedWindow && /\.\d*[1-9]/.test(savedWindow.end_utc)
    ? new Date(Date.parse(`${time(savedWindow.end_utc)}Z`) + 1000).toISOString().slice(0, 19) : time(savedWindow?.end_utc);
  $('time-source').value = savedWindow?.source_detail || '';
  showLocalTime();
  $('country').value = profile.country;
  areaControl?.refreshCountry(true);
  if (saved.search.bounds_wsen) areaControl?.setBounds(saved.search.bounds_wsen, true);
  showSearchAgainForm();
}

function showSearchAgainForm() {
  $('upload-heading').scrollIntoView({block: 'start'});
  $('start').focus({preventScroll: true});
}

function setSearchAgainForm(active) {
  $('upload-heading').textContent = active ? 'Search this recording again' : 'New analysis';
  $('submit-label').textContent = active ? 'Search again' : 'Upload & analyze';
  $('search-again-note').hidden = !active;
  $('audio-drop').hidden = active;
  $('audio').required = !active;
  $('upload-error').textContent = '';
}

function stopSearchAgain() {
  if (!searchAgainJob) return;
  searchAgainJob = null;
  setSearchAgainForm(false);
  if (ownFormValues) restoreForm(ownFormValues);
  ownFormValues = null;
  setJobMode(Boolean(activeJob));
}

function renderRequired(value) {
  const required = $('required');
  const uncombined = value.reason_code === 'unreconciled_discovery_group' && !value.group_review;
  const noCurves = Array.isArray(value.events) && !value.events.length;
  required.hidden = !value.required_fields?.length && !uncombined;
  required.replaceChildren();
  if (required.hidden) return;
  if (uncombined) {
    required.append(node('p', 'The curves could not be combined into one flyover automatically, so no location was searched. In the table below, mark the groups that follow an aircraft as Good, then choose "Analyze good groups".'));
    return;
  }
  if (noCurves) {
    required.append(node('p', 'No aircraft curves were found in this recording, so a recording time cannot help yet. A longer or clearer part of the original recording may contain a flyover that can be measured.'));
    return;
  }
  const time = value.required_fields.includes('time_window');
  required.append(node('p', time
    ? 'The curves are measured and saved. To search for a location, add when the recording started.'
    : `Required input: ${value.required_fields.join(', ')}.`));
  const button = node('button', time ? 'Add the recording time' : 'Change time or area');
  button.type = 'button';
  button.addEventListener('click', () => startSearchAgain(value.job_id));
  required.append(button);
  if (time) void renderTimeHints(value.job_id, required);
}

async function renderTimeHints(id, container) {
  let hints;
  try { hints = (await api(artifactUrl(id, 'intake/intake.json'))).time_hints; }
  catch (_) { return; }
  if (id !== activeJob || !container.isConnected || !Array.isArray(hints) || !hints.length) return;
  const details = node('details', undefined, 'time-hints');
  details.append(node('summary', 'Time tags in this file'));
  details.append(node('p', 'A phone, an editor or an upload can write these tags, and they may mark the end of a recording or a later export. Use one only if you know what it means for this file.', 'help'));
  const list = node('ul');
  for (const text of new Set(hints.map(hint => `${hint.tag}: ${hint.value}`))) list.append(node('li', text, 'mono'));
  details.append(list);
  container.append(details);
}

function setJobMode(active) {
  document.body.classList.toggle('job-active', active && !searchAgainJob);
  const action = $('new-analysis');
  if (action) action.hidden = !active;
}

function leaveJob() {
  stopSearchAgain();
  clearTimeout(timer); timer = null;
  activeJob = null;
  resetEvidence();
  renderedJob = null;
  if (typeof eventsSignature !== 'undefined') eventsSignature = '';
  setJobMode(false);
  showError();
  for (const id of ['search-again', 'cancel', 'resume', 'delete']) $(id).hidden = true;
  $('recent').querySelector('[aria-current]')?.removeAttribute('aria-current');
  $('job').hidden = true;
  $('empty').hidden = false;
  $('group-review').replaceChildren();
  $('overview').hidden = true;
  $('candidates').replaceChildren();
  $('limitations').replaceChildren();
  $('coverage').replaceChildren();
  $('review-assist').hidden = true;
  $('guidance-details').hidden = true;
  $('guidance').replaceChildren();
  $('events').replaceChildren();
  $('source-review').replaceChildren();
  history.replaceState(null, '', '/');
  window.scrollTo({top: 0});
  requestAnimationFrame(() => areaControl?.invalidateSize());
}

function render(value) {
  const before = renderedJob;
  const changed = renderedJob?.job_id !== value.job_id || renderedJob.status !== value.status;
  renderedJob = value;
  if (changed) void renderRecent();
  setJobMode(true);
  $('empty').hidden = true; $('job').hidden = false;
  $('job').dataset.status = value.status;
  const window = value.recording?.time_window, area = value.coverage?.requested_area;
  const country = area && countryProfiles.find(item => (area.country ? item.country === area.country : item.coverage === area.coverage));
  $('job-context').textContent = [
    value.recording && formatDuration(value.recording.duration_s),
    window && (window.start_utc === window.end_utc ? `started ${shortTime(window.start_utc)} UTC`
      : `started between ${shortTime(window.start_utc)} and ${shortTime(window.end_utc)} UTC`),
    country && `search area: ${area.bounds_wsen && String(area.bounds_wsen) !== String(country.bounds_wsen) ? 'part of ' : ''}${country.name}`,
  ].filter(Boolean).join(' · ');
  $('job-id').textContent = value.filename || `JOB ${value.job_id.slice(0, 12)}`;
  $('job-id').title = `Job ${value.job_id}`;
  $('status').textContent = value.status.replaceAll('_', ' ');
  $('stage').textContent = stageLabel(value);
  const progress = $('progress');
  if (value.progress_stale) {
    progress.removeAttribute('value');
    progress.setAttribute('aria-label', 'Progress unavailable because the saved percentage is stale');
  } else {
    progress.value = Number.isFinite(value.progress) ? value.progress : (terminal.has(value.status) ? 1 : 0);
    progress.setAttribute('aria-label', 'Analysis progress');
  }
  $('cancel').hidden = terminal.has(value.status);
  $('delete').hidden = !terminal.has(value.status);
  $('resume').hidden = true;
  $('search-again').hidden = !terminal.has(value.status) || Boolean(value.required_fields?.length);
  const staleAge = Number.isFinite(value.progress_age_seconds)
    ? ` Last progress update was ${formatDuration(value.progress_age_seconds)} ago; the worker may have stopped.` : '';
  const message = value.progress_stale
    ? `${value.message || 'The saved percentage is stale and hidden.'}${staleAge}`
    : (value.message || 'Analysis is running. You can return to this job using its saved link.');
  $('message').textContent = value.note ? `${message} ${value.note}` : message;
  $('message').title = message;
  renderRequired(value);
  $('guidance').replaceChildren(); $('guidance').hidden = true; $('guidance-details').hidden = true;
  renderCoverage(value.coverage, value.status);
  const signature = JSON.stringify([value.status, value.candidates, value.places, value.aircraft]);
  if (signature !== candidateSignature) {
    candidateSignature = signature;
    if (hypothesisMap) { hypothesisMap.remove(); hypothesisMap = null; }
    $('candidates').replaceChildren();
    if (value.candidates?.length) {
      if (hasPoorFit(value)) {
        $('candidates').append(node('p', 'The flight track fits the measured curves poorly. Check the time and area before using these places. A jet or an aircraft missing from the data could also explain the mismatch.', 'notice'));
      }
      $('candidates').append(node('h3', value.status === 'succeeded' ? 'Supported location' : 'Best match'));
      $('candidates').append(bestPlaceCard(value), otherPlaces(value), hypothesisMapPanel(value));
    }
  }
  const assist = $('review-assist');
  if (value.review?.user_assisted) {
    const excluded = value.review.excluded_event_ids?.length || 0;
    const source = value.review.source_job_id ? ` from job ${value.review.source_job_id.slice(0, 12)}` : '';
    assist.textContent = `User-assisted re-analysis${source}: ${excluded} curve${excluded === 1 ? '' : 's'} marked false positive ${excluded === 1 ? 'was' : 'were'} excluded before search. This is not an automatic result.`;
    assist.hidden = false;
  } else if (value.group_review) {
    const groups = value.group_review.groups?.length || 0;
    const targets = value.group_review.target_event_ids?.length || 0;
    const source = value.group_review.source_job_id ? ` from job ${value.group_review.source_job_id.slice(0, 12)}` : '';
    assist.textContent = `Reviewed curve groups${source}: ${groups} good group${groups === 1 ? '' : 's'} re-measured${value.candidates?.length || value.coverage?.search_complete ? ' and searched' : ''}, ${targets} target${targets === 1 ? '' : 's'}. This is a user-assisted result.`;
    assist.hidden = false;
  } else {
    assist.textContent = ''; assist.hidden = true;
  }
  $('keyboard-help').hidden = GROUP_REVIEW_MODE;
  // Rebuilding the table takes the keyboard focus away, so do it only for new curves.
  if (changed || value.events !== before?.events) {
    void loadSourceReview(value);
    renderEvents(value);
    renderOverview(value);
  }
}
const svgNode = (tag, attributes = {}) => {
  const element = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  return element;
};

function formatEventSeconds(value) {
  return Number.isFinite(value) ? value.toFixed(1) : '—';
}

function formatQuality(value) {
  if (!Number.isFinite(value)) return String(value);
  return Math.abs(value) >= 1000 || (Math.abs(value) < 0.001 && value !== 0)
    ? value.toExponential(2) : String(Number(value.toPrecision(4)));
}

function medianValue(values) {
  const sorted = [...values].sort((left, right) => left - right);
  return sorted[Math.floor(sorted.length / 2)];
}

function ridgeGapInfo(event) {
  const hop = Number(event.quality?.hop_s);
  const threshold = Number.isFinite(hop) && hop > 0
    ? Math.max(0.5, Math.min(1.5, 2 * hop)) : 1.0;
  let count = 0, maximum = 0;
  const ridge = event.ridge || [];
  for (let index = 1; index < ridge.length; index += 1) {
    const gap = ridge[index].time_s - ridge[index - 1].time_s;
    if (gap > threshold + 1e-9) {
      count += 1; maximum = Math.max(maximum, gap);
    }
  }
  return {count, maximum, threshold};
}

function ridgeShape(event) {
  const ridge = event.ridge || [];
  const gaps = ridgeGapInfo(event);
  if (ridge.length < 8) return {warning: gaps.count ? 'gap' : '', reversals: 0, gaps};
  const frequencies = ridge.map(point => point.frequency_hz);
  const smoothed = frequencies.map((_, index) => medianValue(
    frequencies.slice(Math.max(0, index - 2), Math.min(frequencies.length, index + 3))));
  const minimumChange = Math.max(0.5, (event.band_hz[1] - event.band_hz[0]) * 0.01);
  let previousSign = 0, reversals = 0;
  for (let index = 1; index < smoothed.length; index += 1) {
    const change = smoothed[index] - smoothed[index - 1];
    if (Math.abs(change) < minimumChange) continue;
    const sign = Math.sign(change);
    if (previousSign && sign !== previousSign) reversals += 1;
    previousSign = sign;
  }
  return {
    warning: gaps.count ? 'gap' : (reversals ? 'non-monotonic' : ''),
    reversals, gaps,
  };
}

function eventGroups(value) {
  const groups = new Map();
  for (const event of value.events || []) {
    const key = event.harmonic_group_id || event.event_id;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(event);
  }
  return groups;
}

function mergeEntries() {
  return Array.isArray(groupMerges?.merges) ? groupMerges.merges : [];
}

function mergedMemberIds(groupId) {
  const entry = mergeEntries().find(item => item.merged_id === groupId);
  return entry ? entry.member_ids.slice() : null;
}

function memberToMerge() {
  const mapping = new Map();
  for (const entry of mergeEntries()) {
    for (const member of entry.member_ids || []) mapping.set(member, entry.merged_id);
  }
  return mapping;
}

function logicalGroupEntries(value) {
  const raw = eventGroups(value);
  const memberMap = memberToMerge();
  const entries = [];
  let order = 0;
  for (const [groupId, group] of raw) {
    if (memberMap.has(groupId)) continue;
    const retained = mergeEntries().find(merge => merge.merged_id === groupId);
    entries.push({groupId, group, memberIds: retained?.member_ids ?? [groupId],
      merged: Boolean(retained), retained: Boolean(retained), order: order++});
  }
  for (const merge of mergeEntries()) {
    if (raw.has(merge.merged_id)) continue;
    const memberIds = (merge.member_ids || []).filter(groupId => raw.has(groupId));
    if (!memberIds.length) continue;
    entries.push({
      groupId: merge.merged_id,
      group: memberIds.flatMap(groupId => raw.get(groupId)),
      memberIds,
      merged: true,
      order: order++,
    });
  }
  return entries;
}

function logicalGroupEntriesOrdered(value) {
  const entries = logicalGroupEntries(value);
  const byId = new Map(entries.map(entry => [entry.groupId, entry]));
  return orderedGroups(new Map(entries.map(entry => [entry.groupId, entry.group])), value.job_id)
    .map(([groupId]) => byId.get(groupId))
    .filter(Boolean);
}

function groupEndTime(group) {
  let end = -Infinity;
  for (const event of group) {
    if (Number.isFinite(event.end_s)) end = Math.max(end, event.end_s);
  }
  return end;
}

function groupBand(group) {
  let low = Infinity, high = -Infinity;
  for (const event of group) {
    if (Number.isFinite(event.band_hz?.[0])) low = Math.min(low, event.band_hz[0]);
    if (Number.isFinite(event.band_hz?.[1])) high = Math.max(high, event.band_hz[1]);
  }
  return [low, high];
}

// Groups are numbered by their start. Merging must not renumber the others.
function rawGroupIndex(value, groupId) {
  return [...eventGroups(value)]
    .map(([id, group], order) => ({id, order, start: groupStartTime(group)}))
    .sort((left, right) => (left.start - right.start) || (left.order - right.order))
    .findIndex(entry => entry.id === groupId);
}

function rawGroupShortLabel(value, groupId) {
  const index = rawGroupIndex(value, groupId);
  return index < 0 ? 'G?' : `G${index + 1}`;
}

function groupMediaFor(groupId, jobId) {
  return mediaJob === jobId ? mediaIndex?.groups?.[groupId] || null : null;
}

function groupQualityFor(groupId, jobId) {
  const quality = groupMediaFor(groupId, jobId)?.quality;
  return quality && typeof quality === 'object' ? quality : {};
}

function formatFraction(value) {
  if (!Number.isFinite(value)) return String(value);
  return `${Number((value * 100).toPrecision(4))}%`;
}

function groupEvidenceWarnings(quality) {
  const warnings = [];
  if (Number.isFinite(quality?.frequency_span_ratio)
      && quality.frequency_span_ratio > BROAD_FREQUENCY_SPAN_RATIO) {
    warnings.push({
      label: 'Broad frequency span',
      note: `Frequency span ratio ${formatQuality(quality.frequency_span_ratio)} exceeds ${BROAD_FREQUENCY_SPAN_RATIO}; the group may combine unrelated ridge components.`,
    });
  }
  if (Number.isFinite(quality?.shared_observation_fraction)
      && quality.shared_observation_fraction < LOW_SHARED_OBSERVATION_FRACTION) {
    warnings.push({
      label: 'Low shared observations',
      note: `Shared observation fraction ${formatFraction(quality.shared_observation_fraction)} is below ${formatFraction(LOW_SHARED_OBSERVATION_FRACTION)}; harmonic grouping support is weak.`,
    });
  }
  return warnings;
}

function groupEvidenceDetails(groupId, jobId) {
  const media = groupMediaFor(groupId, jobId);
  const quality = groupQualityFor(groupId, jobId);
  const warnings = groupEvidenceWarnings(quality);
  const details = node('details', undefined, 'group-evidence');
  details.append(node('summary', 'Group evidence'));
  const rows = [];
  if (Number.isFinite(quality.shared_observation_fraction)) {
    rows.push(['Shared observation fraction', formatFraction(quality.shared_observation_fraction)]);
  }
  if (quality.harmonic_support !== undefined) {
    rows.push(['Harmonic support', formatQuality(quality.harmonic_support)]);
  }
  if (Number.isFinite(quality.time_overlap_fraction)) {
    rows.push(['Time overlap fraction', formatFraction(quality.time_overlap_fraction)]);
  }
  if (Number.isFinite(quality.frequency_span_ratio)) {
    rows.push(['Frequency span ratio', formatQuality(quality.frequency_span_ratio)]);
  }
  if (quality.flagged_ridges !== undefined) {
    rows.push(['Flagged ridges', formatQuality(flaggedCount(quality))]);
  }
  if (Number.isFinite(quality.plausibility_score)) {
    rows.push(['Plausibility score', formatQuality(quality.plausibility_score)]);
  }
  if (media && typeof media.grouping_basis === 'string' && media.grouping_basis.trim()) {
    rows.push(['Grouping basis', media.grouping_basis]);
  }
  if (media && typeof media.physical_source_multiplicity === 'string'
      && media.physical_source_multiplicity.trim()) {
    rows.push(['Physical source multiplicity', media.physical_source_multiplicity]);
  }
  if (rows.length) {
    const list = node('ul');
    for (const [label, value] of rows) {
      list.append(node('li', `${label}: ${value}`));
    }
    details.append(list);
  } else {
    details.append(node('p', 'No group quality fields were recorded for this group.', 'help'));
  }
  for (const warning of warnings) {
    details.append(node('p', warning.note, 'help shape-warning'));
  }
  return details;
}

function groupStartTime(group) {
  let start = Infinity;
  for (const event of group) {
    if (Number.isFinite(event.start_s)) start = Math.min(start, event.start_s);
  }
  return start;
}

function flaggedCount(quality) {
  const flags = quality?.flagged_ridges;
  return Array.isArray(flags) ? flags.length : Number.isFinite(flags) ? flags : null;
}

function groupFlaggedCount(group, quality) {
  return flaggedCount(quality) ?? group.filter(event => ridgeShape(event).warning).length;
}

function orderedGroups(groups, jobId) {
  const entries = [...groups.entries()].map(([groupId, group], order) => ({
    groupId, group, order, start: groupStartTime(group),
  }));
  const byTime = (left, right) => (left.start - right.start) || (left.order - right.order);
  entries.sort((left, right) => {
    if (groupSort === 'flagged') {
      const difference = groupFlaggedCount(right.group, groupQualityFor(right.groupId, jobId))
        - groupFlaggedCount(left.group, groupQualityFor(left.groupId, jobId));
      return difference || byTime(left, right);
    }
    if (groupSort === 'plausibility') {
      const leftScore = groupQualityFor(left.groupId, jobId).plausibility_score;
      const rightScore = groupQualityFor(right.groupId, jobId).plausibility_score;
      const leftKnown = Number.isFinite(leftScore), rightKnown = Number.isFinite(rightScore);
      if (leftKnown !== rightKnown) return leftKnown ? -1 : 1;
      if (leftKnown && leftScore !== rightScore) return rightScore - leftScore;
      return byTime(left, right);
    }
    if (groupSort === 'ridges') {
      return (right.group.length - left.group.length) || byTime(left, right);
    }
    return byTime(left, right);
  });
  return entries.map(entry => [entry.groupId, entry.group]);
}

const GROUP_COLORS = ['#39ff14', '#00e5ff', '#ffe600', '#ff3df2', '#ff7a00',
  '#a99bff', '#7cff9b', '#00ffb3', '#ff5c8a', '#b6ff00', '#00b3ff', '#ffb000'];
const svgElement = tag => document.createElementNS('http://www.w3.org/2000/svg', tag);

function groupIdentityEntries(value) {
  const entries = logicalGroupEntries(value);
  return entries
    .map(entry => ({...entry, start: groupStartTime(entry.group)}))
    .sort((left, right) => (left.start - right.start) || (left.order - right.order));
}

function groupReviewFor(groupId, value = renderedJob) {
  const entry = groupReviews.groups?.[groupId];
  if (entry && (entry.real_curve === 'good' || entry.real_curve === 'bad')) {
    return {real_curve: entry.real_curve, target: !!entry.target, note: entry.note || ''};
  }
  const group = eventGroups(value).get(groupId) || [];
  if (group.length && group.every(event => reviewLabel(event) === 'confirmed')) {
    return {real_curve: 'good', target: false, note: ''};
  }
  if (group.length && group.every(event => reviewLabel(event) === 'false_positive')) {
    return {real_curve: 'bad', target: false, note: ''};
  }
  return {real_curve: 'unreviewed', target: false, note: ''};
}

function groupShortLabel(value, groupId) {
  const merged = groupIdentityEntries(value).filter(entry => entry.merged)
    .findIndex(entry => entry.groupId === groupId);
  return merged < 0 ? rawGroupShortLabel(value, groupId) : `M${merged + 1}`;
}

function groupStateLabel(state) {
  return state === 'good' ? 'Good' : state === 'bad' ? 'Bad' : 'Unreviewed';
}

function groupColor(groupId, value = renderedJob) {
  const state = groupReviewFor(groupId, value);
  if (state.real_curve === 'bad') return '#69747a';
  const entry = groupIdentityEntries(value).find(item => item.groupId === groupId);
  const index = rawGroupIndex(value, entry?.merged ? entry.memberIds[0] : groupId);
  return GROUP_COLORS[Math.max(0, index) % GROUP_COLORS.length];
}

function overviewFreqY(meta, frequency) {
  const [low, high] = meta.frequency_hz;
  const fraction = meta.scale === 'log'
    ? Math.log(Math.max(frequency, low) / low) / Math.log(high / low)
    : (frequency - low) / (high - low);
  return meta.height - Math.min(1, Math.max(0, fraction)) * meta.height;
}

function overviewRange(value, meta) {
  const [low, high] = meta.frequency_hz;
  if (overviewFullBand) return [low, high];
  let maxBand = low;
  for (const event of value?.events || []) {
    if (Number.isFinite(event.band_hz?.[1])) maxBand = Math.max(maxBand, event.band_hz[1]);
  }
  return [low, Math.min(high, Math.max(2500, maxBand * 1.2))];
}

function overviewFractions(meta, range) {
  const [low, high] = range;
  const top = overviewFreqY(meta, high) / meta.height;
  const bottom = overviewFreqY(meta, low) / meta.height;
  return {top, bottom: Math.max(top + 1e-9, bottom)};
}

function overviewDisplayY(meta, frequency, displayHeight, range) {
  const fractions = overviewFractions(meta, range);
  const share = (overviewFreqY(meta, frequency) / meta.height - fractions.top)
    / (fractions.bottom - fractions.top);
  return Math.max(0, Math.min(1, share)) * displayHeight;
}

const OVERVIEW_MAX_PX_PER_S = 12;

function sizeOverview(value, meta) {
  const wrap = $('overview-image-wrap');
  if (!wrap || !meta) return {displayHeight: 420, width: 0, range: meta?.frequency_hz || [40, 8000]};
  const displayHeight = Math.min(560, Math.max(400, Math.round(window.innerHeight * 0.58)));
  const range = overviewRange(value, meta);
  const fractions = overviewFractions(meta, range);
  const imageHeight = displayHeight / (fractions.bottom - fractions.top);
  const aspect = meta.width / meta.height;
  const scroll = $('overview-scroll');
  const available = Math.max(280, scroll?.clientWidth || 0);
  // The image has a fixed pixel width. Past this scale a short recording only
  // turns into wide blocks that need scrolling.
  const natural = Math.min(imageHeight * aspect, OVERVIEW_MAX_PX_PER_S * (meta.end_s - meta.start_s));
  const width = Math.max(available, Math.round(natural));
  wrap.style.width = `${width}px`;
  wrap.style.height = `${displayHeight}px`;
  wrap.dataset.displayHeight = String(displayHeight);
  const stack = $('overview-image-stack');
  if (stack) {
    stack.style.width = `${width}px`;
    stack.style.height = `${imageHeight}px`;
    stack.style.top = `${-fractions.top * imageHeight}px`;
  }
  const yAxis = $('overview-y-axis');
  if (yAxis) yAxis.style.height = `${displayHeight}px`;
  return {displayHeight, width, range};
}

function renderOverviewAxes(meta, displayHeight, range, width) {
  const yAxis = $('overview-y-axis');
  if (yAxis) {
    yAxis.replaceChildren();
    const [low, high] = range;
    const ticks = [40, 100, 200, 500, 1000, 2000, 4000, 8000]
      .filter(frequency => frequency >= low && frequency <= high);
    for (const frequency of ticks) {
      const label = node('span', `${frequency}`);
      label.style.top = `${overviewDisplayY(meta, frequency, displayHeight, range)}px`;
      yAxis.append(label);
    }
  }
  const xAxis = $('overview-x-axis');
  if (xAxis) {
    xAxis.replaceChildren();
    const duration = meta.end_s - meta.start_s;
    const step = [5, 10, 15, 30, 60, 120, 300, 600, 1800].find(seconds => seconds * width / duration >= 90) || 3600;
    for (let time = 0; time <= duration + 1e-6; time += step) {
      const minutes = Math.floor(time / 60);
      const seconds = Math.round(time % 60);
      const label = node('span', `${minutes}:${String(seconds).padStart(2, '0')}`);
      label.style.left = `${100 * time / duration}%`;
      xAxis.append(label);
    }
  }
}

function focusGroupInOverview(groupId) {
  if (!groupId || !renderedJob) return;
  const scroll = $('overview-scroll');
  const wrap = $('overview-image-wrap');
  const meta = overviewJob === renderedJob.job_id ? overviewMeta : null;
  if (!scroll || !wrap || !meta) return;
  const entry = groupIdentityEntries(renderedJob).find(item => item.groupId === groupId);
  if (!entry || !Number.isFinite(entry.start)) return;
  const width = wrap.offsetWidth || parseFloat(wrap.style.width) || 0;
  if (!width) return;
  const fraction = (entry.start - meta.start_s) / Math.max(1e-9, meta.end_s - meta.start_s);
  const x = fraction * width;
  const left = Math.max(0, Math.min(x - scroll.clientWidth / 2, scroll.scrollWidth - scroll.clientWidth));
  scroll.scrollLeft = left;
}

function focusGroupRow(groupId) {
  const row = [...document.querySelectorAll('.group-row')].find(item => item.dataset.groupId === groupId);
  if (row) row.focus({preventScroll: false});
}

function selectGroup(groupId, options = {}) {
  selectedGroup = groupId;
  for (const row of document.querySelectorAll('.group-row')) {
    const selected = row.dataset.groupId === groupId;
    row.classList.toggle('selected', selected);
    row.setAttribute('aria-selected', String(selected));
  }
  if (renderedJob) drawOverview(renderedJob);
  if (options.scroll !== false) focusGroupInOverview(groupId);
  if (options.focus) focusGroupRow(groupId);
}

function visibleGroupIds() {
  return [...document.querySelectorAll('.group-row')].map(row => row.dataset.groupId);
}

function stepGroup(step) {
  const ids = visibleGroupIds();
  if (!ids.length) return;
  let index = ids.indexOf(selectedGroup);
  if (index < 0) index = step > 0 ? -1 : 0;
  selectGroup(ids[(index + step + ids.length) % ids.length], {scroll: true, focus: true});
}

function reviewedGroupId() {
  const focused = document.activeElement instanceof Element
    ? document.activeElement.closest('.group-row') : null;
  return selectedGroup || focused?.dataset.groupId || null;
}

function drawOverview(value) {
  const svg = $('overview-svg');
  const meta = overviewMeta;
  if (!svg || !meta || overviewJob !== value.job_id) return;
  svg.setAttribute('viewBox', `0 0 ${meta.width} ${meta.height}`);
  svg.replaceChildren();
  const entries = groupIdentityEntries(value);
  for (const entry of entries) {
    const state = groupReviewFor(entry.groupId, value);
    const selected = entry.groupId === selectedGroup;
    const bad = state.real_curve === 'bad';
    const color = selected ? '#ffffff' : groupColor(entry.groupId, value);
    const groupNode = svgElement('g');
    groupNode.dataset.groupId = entry.groupId;
    for (const event of entry.group) {
      const ridge = event.ridge || [];
      if (ridge.length < 2) continue;
      const threshold = ridgeGapInfo(event).threshold;
      const segments = [];
      let current = [];
      for (let index = 0; index < ridge.length; index += 1) {
        if (index && ridge[index].time_s - ridge[index - 1].time_s > threshold) {
          if (current.length) segments.push(current);
          current = [];
        }
        // A curve outside the image must not appear as a line along its edge.
        if (ridge[index].frequency_hz >= meta.frequency_hz[0] && ridge[index].frequency_hz <= meta.frequency_hz[1]) current.push(ridge[index]);
      }
      if (current.length) segments.push(current);
      for (const segment of segments) {
        if (segment.length < 2) continue;
        const points = segment.map(point => (
          `${(point.time_s - meta.start_s) / (meta.end_s - meta.start_s) * meta.width},`
          + `${overviewFreqY(meta, point.frequency_hz)}`
        )).join(' ');
        const halo = svgElement('polyline');
        halo.setAttribute('points', points);
        halo.setAttribute('fill', 'none');
        halo.setAttribute('stroke', '#000');
        halo.setAttribute('stroke-width', bad ? '2.5' : '4.5');
        halo.setAttribute('opacity', bad ? '0.25' : '0.6');
        halo.setAttribute('vector-effect', 'non-scaling-stroke');
        const line = svgElement('polyline');
        line.setAttribute('points', points);
        line.setAttribute('fill', 'none');
        line.setAttribute('stroke', color);
        line.setAttribute('stroke-width', selected ? '3' : (bad ? '1' : '2'));
        line.setAttribute('opacity', bad ? '0.35' : '0.95');
        line.setAttribute('stroke-linecap', 'round');
        line.setAttribute('stroke-linejoin', 'round');
        line.setAttribute('vector-effect', 'non-scaling-stroke');
        if (bad) line.setAttribute('stroke-dasharray', '4 4');
        groupNode.append(halo, line);
      }
    }
    svg.append(groupNode);
  }
  // The drawing is stretched to the image, so undo that for the text.
  const stack = $('overview-image-stack');
  const scaleX = meta.width / (parseFloat(stack.style.width) || meta.width);
  const scaleY = meta.height / (parseFloat(stack.style.height) || meta.height);
  for (const entry of entries) {
    const first = entry.group.find(event => event.ridge?.length && event.ridge[0].frequency_hz >= meta.frequency_hz[0]);
    if (!first) continue;
    const point = first.ridge[0];
    const label = svgElement('text');
    const x = (point.time_s - meta.start_s) / (meta.end_s - meta.start_s) * meta.width;
    label.setAttribute('transform', `translate(${x} ${overviewFreqY(meta, point.frequency_hz)}) scale(${scaleX} ${scaleY})`);
    label.setAttribute('x', '4');
    label.setAttribute('y', '-5');
    label.setAttribute('fill', entry.groupId === selectedGroup ? '#ffffff' : groupColor(entry.groupId, value));
    label.setAttribute('font-size', '13');
    label.setAttribute('font-family', 'ui-monospace,monospace');
    label.setAttribute('font-weight', '700');
    label.setAttribute('paint-order', 'stroke');
    label.setAttribute('stroke', '#000');
    label.setAttribute('stroke-width', '3');
    const groupState = groupReviewFor(entry.groupId, value);
    label.textContent = `${groupState.target ? '★ ' : ''}${groupShortLabel(value, entry.groupId)}`;
    svg.append(label);
  }
}

function renderOverview(value, force = false) {
  const section = $('overview');
  if (!section) return;
  if (!value?.events?.length) {
    section.hidden = true;
    $('group-review').replaceChildren();
    return;
  }
  section.hidden = false;
  const scroll = $('overview-scroll');
  const left = scroll?.scrollLeft || 0;
  const image = $('overview-image');
  const meta = overviewJob === value.job_id ? overviewMeta : null;
  const fullBand = $('overview-full-band');
  if (fullBand) fullBand.disabled = !meta;
  if (meta) {
    const label = $('overview-band-label');
    if (label) label.textContent = `Full ${meta.frequency_hz[0]}–${meta.frequency_hz[1]} Hz`;
    const {displayHeight, width, range} = sizeOverview(value, meta);
    renderOverviewAxes(meta, displayHeight, range, width);
    const version = artifactVersion(value.job_id, 'discovery/overview.png');
    image.src = `${artifactUrl(value.job_id, 'discovery/overview.png')}${version ? `?v=${encodeURIComponent(version)}` : ''}`;
    image.alt = `Full-recording spectrogram from ${meta.start_s.toFixed(0)} to ${meta.end_s.toFixed(0)} seconds`;
    drawOverview(value);
    $('overview-status').textContent = `${range[0].toFixed(0)}–${range[1].toFixed(0)} Hz (${meta.scale}) · ${formatDuration(meta.end_s - meta.start_s)} · ${countLabel(groupIdentityEntries(value).length, 'group')}`;
  } else {
    image.removeAttribute('src');
    $('overview-svg').replaceChildren();
    $('overview-status').textContent = hasArtifact(value.job_id, 'discovery/overview.json')
      ? 'Loading full spectrogram…'
      : 'Full spectrogram not generated for this job; the group review and detailed curves below are still available.';
  }
  renderGroupReview(value);
  if (focusGroupId && $('group-focus')?.open) renderGroupFocus();
  if (scroll && !force) scroll.scrollLeft = left;
}

function entryEvidenceWarnings(entry, jobId) {
  const warnings = [];
  const seen = new Set();
  for (const groupId of entry.memberIds || [entry.groupId]) {
    for (const warning of groupEvidenceWarnings(groupQualityFor(groupId, jobId))) {
      if (seen.has(warning.label)) continue;
      seen.add(warning.label);
      warnings.push(warning);
    }
  }
  return warnings;
}

function entryFlaggedCount(entry, jobId) {
  let total = null;
  for (const groupId of entry.memberIds || [entry.groupId]) {
    const quality = groupQualityFor(groupId, jobId);
    const count = flaggedCount(quality);
    if (count !== null) total = (total || 0) + count;
  }
  return total ?? entry.group.filter(event => ridgeShape(event).warning).length;
}

function groupFlagsCell(entry, value) {
  const flags = node('div', undefined, 'group-flags');
  const shapeFlags = entry.group.filter(event => ridgeShape(event).warning).length;
  const turnFlags = entry.group.filter(event => event.quality?.doppler_shape_valid === 0
    && [1, 2].includes(event.quality.doppler_shape_code)).length;
  if (shapeFlags) {
    const badge = node('span', `⚠ ${shapeFlags}`, 'badge warning');
    badge.title = `${shapeFlags} ridge${shapeFlags === 1 ? '' : 's'} with a gap or non-monotonic shape flag`;
    flags.append(badge);
  }
  if (turnFlags) {
    const badge = node('span', 'U/turn', 'badge error');
    badge.title = `${turnFlags} ridge${turnFlags === 1 ? '' : 's'} reverse direction. This warning does not exclude ridges from the search.`;
    flags.append(badge);
  }
  for (const warning of entryEvidenceWarnings(entry, value.job_id)) {
    const badge = node('span', warning.label === 'Broad frequency span' ? 'wide span' : 'low shared', 'badge warning');
    badge.title = warning.note;
    flags.append(badge);
  }
  if (manualLines.lines?.[entry.groupId]) {
    const badge = node('span', 'manual', 'badge warning');
    badge.title = 'A user-assisted manual Doppler line is saved for this group.';
    flags.append(badge);
  }
  if (!flags.children.length) flags.append(node('span', '—', 'muted'));
  return flags;
}

const FOCUSABLE = 'button, input, select, a[href]';

// Rebuilding the table removes the focused control. Return a function that
// focuses its replacement, or the row that took its place.
function keepGroupFocus(container) {
  const active = document.activeElement;
  if (!container.contains(active)) return () => {};
  const row = active.closest('.group-row');
  const rowIndex = row ? visibleGroupIds().indexOf(row.dataset.groupId) : -1;
  const index = [...(row || container).querySelectorAll(FOCUSABLE)].indexOf(active);
  return () => {
    const rows = [...container.querySelectorAll('.group-row')];
    const same = row && rows.find(item => item.dataset.groupId === row.dataset.groupId);
    const scope = row ? same || rows[Math.min(rowIndex, rows.length - 1)] : container;
    const control = same || !row ? scope?.querySelectorAll(FOCUSABLE)[index] : null;
    (control && !control.disabled ? control : scope)?.focus({preventScroll: true});
  };
}

function renderGroupReview(value) {
  const container = $('group-review');
  if (!container) return;
  const restoreFocus = keepGroupFocus(container);
  buildGroupReview(container, value);
  restoreFocus();
}

function buildGroupReview(container, value) {
  container.replaceChildren();
  const entries = logicalGroupEntriesOrdered(value).map(entry => ({
    ...entry, start: groupStartTime(entry.group),
  }));
  if (!entries.length) return;
  const counts = {all: entries.length, good: 0, bad: 0, unreviewed: 0, targets: 0};
  for (const entry of entries) {
    const state = groupReviewFor(entry.groupId, value);
    counts[state.real_curve] += 1;
    if (state.target) counts.targets += 1;
  }
  const matches = entry => {
    const state = groupReviewFor(entry.groupId, value);
    if (groupFilter === 'targets') return state.target;
    return groupFilter === 'all' || state.real_curve === groupFilter;
  };
  const toolbar = node('div', undefined, 'review-toolbar');
  toolbar.setAttribute('role', 'toolbar');
  toolbar.setAttribute('aria-label', 'Curve group review');
  const countsLine = node('div', undefined, 'review-counts');
  countsLine.append(node('strong', countLabel(counts.all, 'group')));
  countsLine.append(node('span', `${counts.good} good`, 'count-good'));
  countsLine.append(node('span', `${counts.bad} bad`, 'count-bad'));
  countsLine.append(node('span', `${counts.unreviewed} unreviewed`, 'count-unreviewed'));
  countsLine.append(node('span', `★ ${counts.targets} target${counts.targets === 1 ? '' : 's'}`, 'count-targets'));
  const filterRow = node('div', undefined, 'review-filters');
  filterRow.setAttribute('role', 'group');
  filterRow.setAttribute('aria-label', 'Group filters');
  for (const [key, label, count] of [
    ['all', 'All', counts.all], ['unreviewed', 'Unreviewed', counts.unreviewed],
    ['good', 'Good', counts.good], ['bad', 'Bad', counts.bad], ['targets', 'Targets', counts.targets],
  ]) {
    const button = node('button', undefined, 'filter-button');
    button.type = 'button';
    button.dataset.filter = key;
    button.setAttribute('aria-pressed', String(groupFilter === key));
    button.append(document.createTextNode(label), node('span', String(count), 'filter-count'));
    button.addEventListener('click', () => {
      groupFilter = key;
      if (renderedJob) renderOverview(renderedJob, true);
    });
    filterRow.append(button);
  }
  const mergeControls = node('div', undefined, 'merge-controls');
  const selectedCount = mergeSelection.size;
  const mergeButton = node('button', `Merge selected${selectedCount ? ` (${selectedCount})` : ''}`,
    'secondary merge-button');
  mergeButton.type = 'button';
  mergeButton.disabled = selectedCount < 2;
  mergeButton.title = 'Merge two or more groups into one persistent review and search unit.';
  mergeButton.addEventListener('click', () => mergeGroupsSelected(mergeButton));
  const clearSelection = node('button', 'Clear', 'secondary clear-selection');
  clearSelection.type = 'button';
  clearSelection.disabled = selectedCount === 0;
  clearSelection.addEventListener('click', () => {
    mergeSelection.clear();
    if (renderedJob) renderOverview(renderedJob, true);
  });
  mergeControls.append(mergeButton, clearSelection);
  const shortcut = node('span', 'j/k move · g good · b bad · t target', 'shortcut-hint');
  shortcut.setAttribute('aria-hidden', 'true');
  const analyze = node('button', `Analyze good groups (${counts.good})`, 'analyze-button');
  analyze.id = 'overview-analyze';
  analyze.type = 'button';
  analyze.disabled = counts.good === 0 || reanalysisPending;
  analyze.addEventListener('click', () => startGroupReanalysis(counts.good, analyze));
  const toolbarTop = node('div', undefined, 'review-toolbar-top');
  toolbarTop.append(countsLine, filterRow, mergeControls, shortcut);
  toolbar.append(toolbarTop, analyze);
  container.append(toolbar);

  const tableWrap = node('div', undefined, 'group-table-wrap');
  const table = node('table', undefined, 'group-table');
  const thead = node('thead');
  const headRow = node('tr');
  for (const [label, cls] of [['Sel', 'col-select'], ['Group', 'col-group'], ['Time', 'col-time'],
    ['Band', 'col-band'], ['Ridges', 'col-ridges'], ['Real curve', 'col-curve'],
    ['Target', 'col-target'], ['Flags', 'col-flags']]) {
    const th = node('th', label, cls);
    th.scope = 'col';
    headRow.append(th);
  }
  thead.append(headRow);
  const tbody = node('tbody');
  const visible = entries.filter(matches);
  for (const entry of visible) {
    const state = groupReviewFor(entry.groupId, value);
    const row = node('tr', undefined, `group-row ${state.real_curve}${state.target ? ' target' : ''}${entry.merged ? ' merged' : ''}${entry.groupId === selectedGroup ? ' selected' : ''}`);
    row.dataset.groupId = entry.groupId;
    row.title = entry.merged ? `Merged from ${entry.memberIds.join(', ')}` : entry.groupId;
    row.tabIndex = 0;
    row.setAttribute('aria-selected', String(entry.groupId === selectedGroup));
    row.addEventListener('click', click => {
      if (click.target.closest('input, select, button, a')) return;
      selectGroup(entry.groupId, {scroll: true});
      openGroupFocus(entry.groupId);
    });
    row.addEventListener('keydown', key => {
      if (key.target !== row) return;
      if (key.key === 'Enter' || key.key === ' ') {
        key.preventDefault();
        selectGroup(entry.groupId, {scroll: true});
        openGroupFocus(entry.groupId);
      }
    });
    const selectCell = node('td', undefined, 'group-select');
    selectCell.dataset.label = 'Select';
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.className = 'merge-check';
    checkbox.dataset.groupId = entry.groupId;
    checkbox.disabled = entry.merged || entry.groupId.startsWith('merged-');
    checkbox.checked = !checkbox.disabled && mergeSelection.has(entry.groupId);
    checkbox.setAttribute('aria-label', `Select ${groupShortLabel(value, entry.groupId)} for merging`);
    checkbox.addEventListener('click', click => click.stopPropagation());
    checkbox.addEventListener('change', () => {
      if (checkbox.checked) mergeSelection.add(entry.groupId);
      else mergeSelection.delete(entry.groupId);
      renderOverview(renderedJob, true);
    });
    selectCell.append(checkbox);
    const groupCell = node('td', undefined, 'group-cell');
    groupCell.dataset.label = 'Group';
    const swatch = node('span', '', 'overview-group-swatch');
    swatch.style.background = groupColor(entry.groupId, value);
    const labelWrap = node('span', undefined, 'group-label');
    labelWrap.append(node('span', state.target ? '★' : '', 'group-star'));
    labelWrap.append(node('span', groupShortLabel(value, entry.groupId), 'overview-group-name'));
    if (entry.merged) {
      const members = entry.memberIds.map(groupId => rawGroupShortLabel(value, groupId)).join(' + ');
      labelWrap.append(node('span', `${entry.memberIds.length} groups`, 'merged-count'));
      labelWrap.append(node('span', members, 'merged-members'));
    }
    groupCell.append(swatch, labelWrap);
    if (entry.merged && !entry.retained) {
      const unmerge = node('button', 'Unmerge', 'secondary row-unmerge');
      unmerge.type = 'button';
      unmerge.title = `Restore the original member groups: ${entry.memberIds.join(', ')}`;
      unmerge.addEventListener('click', click => {
        click.stopPropagation();
        unmergeGroup(entry.groupId);
      });
      groupCell.append(unmerge);
    }
    const end = groupEndTime(entry.group);
    const [low, high] = groupBand(entry.group);
    const timeCell = node('td', `${formatEventSeconds(entry.start)}–${formatEventSeconds(end)} s`, 'group-meta');
    timeCell.dataset.label = 'Time';
    const bandCell = node('td', `${Math.round(low)}–${Math.round(high)} Hz`, 'group-meta');
    bandCell.dataset.label = 'Band';
    const ridgeCell = node('td', String(entry.group.length), 'group-meta');
    ridgeCell.dataset.label = 'Ridges';
    const curveCell = node('td', undefined, 'group-curve');
    curveCell.dataset.label = 'Real curve';
    const select = node('select', undefined, 'review-select');
    select.dataset.groupId = entry.groupId;
    select.setAttribute('aria-label', `Real curve for ${groupShortLabel(value, entry.groupId)}`);
    for (const [optionValue, optionLabel] of [['good', 'Good'], ['bad', 'Bad'], ['unreviewed', 'Unreviewed']]) {
      const option = node('option', optionLabel);
      option.value = optionValue;
      select.append(option);
    }
    select.value = state.real_curve;
    select.addEventListener('click', event => event.stopPropagation());
    select.addEventListener('change', () => {
      selectGroup(entry.groupId, {scroll: true});
      const realCurve = select.value;
      target.disabled = realCurve !== 'good';
      if (realCurve !== 'good') target.checked = false;
      saveGroupReview(entry.groupId, realCurve, target.checked);
    });
    curveCell.append(select);
    const targetCell = node('td', undefined, 'group-target');
    targetCell.dataset.label = 'Target';
    const target = document.createElement('input');
    target.type = 'checkbox';
    target.className = 'target-check';
    target.dataset.groupId = entry.groupId;
    target.checked = !!state.target;
    target.disabled = state.real_curve !== 'good';
    target.setAttribute('aria-label', `Target ${groupShortLabel(value, entry.groupId)}`);
    target.title = 'Mark this good group as a reanalysis target';
    target.addEventListener('click', event => event.stopPropagation());
    target.addEventListener('change', () => {
      selectGroup(entry.groupId, {scroll: true});
      saveGroupReview(entry.groupId, 'good', target.checked);
    });
    targetCell.append(target);
    const flagsCell = node('td');
    flagsCell.dataset.label = 'Flags';
    flagsCell.append(groupFlagsCell(entry, value));
    row.append(selectCell, groupCell, timeCell, bandCell, ridgeCell, curveCell, targetCell, flagsCell);
    tbody.append(row);
  }
  table.append(thead, tbody);
  tableWrap.append(table);
  container.append(tableWrap);
}

async function mergeGroupsSelected(button) {
  if (!activeJob || mergeSelection.size < 2) return;
  const memberIds = [...mergeSelection].sort();
  button.disabled = true;
  try {
    const value = await api(`/api/jobs/${activeJob}/group-merges`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({member_ids: memberIds}),
    });
    if (activeJob !== renderedJob?.job_id) return;
    groupMerges = value;
    mergeSelection.clear();
    evidenceKey = '';
    const merged = value.merges.find(entry => entry.member_ids.join(',') === memberIds.join(','));
    if (merged) selectedGroup = merged.merged_id;
    renderOverview(renderedJob, true);
    renderEvents(renderedJob, true);
  } catch (error) {
    showError(`Could not merge groups: ${error.message}`);
    button.disabled = false;
  }
}

async function unmergeGroup(mergedId) {
  if (!activeJob) return;
  try {
    const value = await api(`/api/jobs/${activeJob}/group-merges/unmerge`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({merged_id: mergedId}),
    });
    if (activeJob !== renderedJob?.job_id) return;
    groupMerges = value;
    for (const groupId of [...mergeSelection]) {
      if (groupId === mergedId) mergeSelection.delete(groupId);
    }
    if (selectedGroup === mergedId) selectedGroup = null;
    evidenceKey = '';
    renderOverview(renderedJob, true);
    renderEvents(renderedJob, true);
    if ($('group-focus')?.open) {
      const fallback = groupIdentityEntries(renderedJob)[0]?.groupId;
      if (fallback) openGroupFocus(fallback); else $('group-focus').close();
    }
  } catch (error) {
    showError(`Could not unmerge groups: ${error.message}`);
  }
}

const SOUND_SPEED_MPS = 343.0;

function straightDoppler(time, f0, speed, slant, cpa) {
  const c = SOUND_SPEED_MPS;
  const u = time - cpa + slant / c;
  const beta = speed / c;
  const tau = (u - Math.sqrt((beta * u) ** 2 + (1 - beta * beta) * (slant / c) ** 2))
    / (1 - beta * beta);
  const radial = speed * speed * tau / Math.sqrt(slant * slant + (speed * tau) ** 2);
  return f0 * c / (c + radial);
}

function entryForFocus(groupId = focusGroupId) {
  if (!renderedJob || !groupId) return null;
  return groupIdentityEntries(renderedJob).find(entry => entry.groupId === groupId) || null;
}

function focusCropMetaFor(jobId, groupId) {
  if (!jobId || !groupId) return null;
  return focusCropCache.get(`${jobId}:${groupId}`) || null;
}

async function loadFocusCrop(entry) {
  const jobId = renderedJob?.job_id;
  if (!jobId || !entry) return null;
  const key = `${jobId}:${entry.groupId}`;
  if (focusCropCache.has(key)) return focusCropCache.get(key);
  if (focusCropPending.has(key)) return focusCropPending.get(key);
  const request = api(`/api/jobs/${jobId}/group-spectrogram?group_id=${encodeURIComponent(entry.groupId)}`)
    .then(value => {
      if (!value || typeof value.image !== 'string'
          || !Number.isFinite(value.start_s) || !Number.isFinite(value.end_s)
          || !Array.isArray(value.frequency_hz) || value.frequency_hz.length !== 2
          || !value.frequency_hz.every(Number.isFinite)
          || !Number.isFinite(value.width) || !Number.isFinite(value.height)) return null;
      const meta = {
        image: value.image,
        width: value.width,
        height: value.height,
        start_s: value.start_s,
        end_s: value.end_s,
        frequency_hz: value.frequency_hz.slice(),
        scale: value.scale === 'linear' ? 'linear' : 'log',
        source: typeof value.source === 'string' ? value.source : '',
      };
      focusCropCache.set(key, meta);
      return meta;
    })
    .catch(() => {
      // A job without decoded high-rate samples keeps the overview crop. Cache
      // the miss so polling does not retry the render on every refresh.
      focusCropCache.set(key, null);
      return null;
    })
    .finally(() => focusCropPending.delete(key));
  focusCropPending.set(key, request);
  return request;
}

function focusFrequencyTicks(meta, crop) {
  if (meta.scale !== 'linear') {
    return [40, 80, 100, 150, 200, 300, 500, 800, 1000, 1500, 2000, 3000, 4000, 6000, 8000]
      .filter(frequency => frequency >= crop.f0 && frequency <= crop.f1);
  }
  const span = Math.max(1e-9, crop.f1 - crop.f0);
  const steps = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000];
  const step = steps.find(candidate => span / candidate <= 8) || 10000;
  const ticks = [];
  const first = Math.ceil(crop.f0 / step) * step;
  for (let frequency = first; frequency <= crop.f1 + 1e-9; frequency += step) {
    ticks.push(Number(frequency.toFixed(6)));
  }
  return ticks;
}

function formatFrequencyTick(frequency) {
  return Math.abs(frequency - Math.round(frequency)) < 1e-6
    ? String(Math.round(frequency)) : frequency.toFixed(1);
}

function infoNumber(value, fallback = NaN) {
  return Number.isFinite(value) ? value : fallback;
}

function medianNumber(values) {
  const ordered = values.filter(Number.isFinite).sort((left, right) => left - right);
  return ordered.length ? ordered[Math.floor(ordered.length / 2)] : NaN;
}

function focusCrop(entry, meta) {
  const start = groupStartTime(entry.group);
  const end = groupEndTime(entry.group);
  const [bandLow, bandHigh] = groupBand(entry.group);
  const duration = Math.max(1e-9, meta.end_s - meta.start_s);
  const timePad = Math.max(2, (end - start) * 0.12);
  let t0 = Math.max(meta.start_s, start - timePad);
  let t1 = Math.min(meta.end_s, end + timePad);
  const minimumSpan = Math.max(3, (12 * duration) / Math.max(1, meta.width));
  if (t1 - t0 < minimumSpan) {
    const centre = 0.5 * (t0 + t1);
    t0 = Math.max(meta.start_s, centre - minimumSpan / 2);
    t1 = Math.min(meta.end_s, t0 + minimumSpan);
    if (t1 - t0 < minimumSpan) t0 = Math.max(meta.start_s, t1 - minimumSpan);
  }
  const [metaLow, metaHigh] = meta.frequency_hz;
  let f0 = Math.max(metaLow, bandLow * 0.85);
  let f1 = Math.min(metaHigh, bandHigh * 1.18);
  const minimumRatio = 1.04;
  if (f1 / Math.max(1e-9, f0) < minimumRatio) {
    const centre = Math.sqrt(Math.max(1e-9, f0) * f1);
    f0 = Math.max(metaLow, centre / Math.sqrt(minimumRatio));
    f1 = Math.min(metaHigh, centre * Math.sqrt(minimumRatio));
  }
  const fractions = {
    left: (t0 - meta.start_s) / duration,
    right: (t1 - meta.start_s) / duration,
    top: overviewFreqY(meta, f1) / meta.height,
    bottom: overviewFreqY(meta, f0) / meta.height,
  };
  return {
    t0, t1, f0, f1,
    x0: fractions.left * meta.width,
    x1: fractions.right * meta.width,
    y0: fractions.top * meta.height,
    y1: fractions.bottom * meta.height,
    cropW: Math.max(1e-9, (fractions.right - fractions.left) * meta.width),
    cropH: Math.max(1e-9, (fractions.bottom - fractions.top) * meta.height),
  };
}

function niceTimeStep(span) {
  for (const step of [1, 2, 5, 10, 15, 30, 60, 120, 300, 600]) {
    if (span / step <= 7) return step;
  }
  return 900;
}

function formatClock(seconds) {
  const minutes = Math.floor(Math.max(0, seconds) / 60);
  const rest = Math.max(0, seconds) - minutes * 60;
  return `${minutes}:${rest.toFixed(rest < 10 ? 1 : 0).padStart(rest < 10 ? 4 : 2, '0')}`;
}

function openGroupFocus(groupId) {
  if (!renderedJob) return;
  const entry = entryForFocus(groupId);
  if (!entry) return;
  const dialog = $('group-focus');
  if (!dialog) return;
  if (focusGroupId !== groupId) {
    focusGroupId = groupId;
    focusLine = null;
    focusLineSaved = false;
    focusLineGroup = null;
    focusLineDirty = false;
  }
  if (typeof dialog.showModal === 'function' && !dialog.open) dialog.showModal();
  else dialog.hidden = false;
  renderGroupFocus();
  const jobId = renderedJob.job_id;
  loadFocusCrop(entry).then(meta => {
    if (!meta || activeJob !== jobId || focusGroupId !== entry.groupId) return;
    renderGroupFocus();
  });
}

function focusStep(step) {
  const ids = visibleGroupIds();
  const all = groupIdentityEntries(renderedJob).map(entry => entry.groupId);
  const sequence = ids.length ? ids : all;
  if (!sequence.length) return;
  let index = sequence.indexOf(focusGroupId);
  if (index < 0) index = 0;
  const next = sequence[(index + step + sequence.length) % sequence.length];
  focusGroupId = null;
  selectGroup(next, {scroll: true});
  openGroupFocus(next);
}

function drawFocusCurves() {
  const svg = $('group-focus-svg');
  if (!svg || !focusGeometry || !renderedJob) return;
  const {entry, meta, crop, displayWidth} = focusGeometry;
  svg.setAttribute('viewBox', `${crop.x0} ${crop.y0} ${crop.cropW} ${crop.cropH}`);
  svg.replaceChildren();
  const color = groupColor(entry.groupId, renderedJob);
  const state = groupReviewFor(entry.groupId, renderedJob);
  for (const event of entry.group) {
    const ridge = event.ridge || [];
    if (ridge.length < 2) continue;
    const threshold = ridgeGapInfo(event).threshold;
    const segments = [];
    let current = [];
    for (let index = 0; index < ridge.length; index += 1) {
      if (index && ridge[index].time_s - ridge[index - 1].time_s > threshold) {
        if (current.length) segments.push(current);
        current = [];
      }
      current.push(ridge[index]);
    }
    if (current.length) segments.push(current);
    for (const segment of segments) {
      if (segment.length < 2) continue;
      const points = segment.map(point => (
        `${(point.time_s - meta.start_s) / (meta.end_s - meta.start_s) * meta.width},`
        + `${overviewFreqY(meta, point.frequency_hz)}`
      )).join(' ');
      const halo = svgElement('polyline');
      halo.setAttribute('points', points);
      halo.setAttribute('fill', 'none');
      halo.setAttribute('stroke', '#000');
      halo.setAttribute('stroke-width', state.real_curve === 'bad' ? '5' : '7');
      halo.setAttribute('opacity', state.real_curve === 'bad' ? '0.5' : '0.85');
      halo.setAttribute('stroke-linejoin', 'round');
      halo.setAttribute('vector-effect', 'non-scaling-stroke');
      const line = svgElement('polyline');
      line.setAttribute('points', points);
      line.setAttribute('fill', 'none');
      line.setAttribute('stroke', color);
      line.setAttribute('stroke-width', state.real_curve === 'bad' ? '1.6' : '2.6');
      line.setAttribute('opacity', state.real_curve === 'bad' ? '0.65' : '1');
      line.setAttribute('stroke-linecap', 'round');
      line.setAttribute('stroke-linejoin', 'round');
      line.setAttribute('vector-effect', 'non-scaling-stroke');
      if (state.real_curve === 'bad') line.setAttribute('stroke-dasharray', '5 4');
      svg.append(halo, line);
    }
  }
  if (focusLine) {
    const samples = [];
    const count = 160;
    for (let index = 0; index <= count; index += 1) {
      const time = crop.t0 + (crop.t1 - crop.t0) * index / count;
      const frequency = straightDoppler(time, focusLine.f0_hz, focusLine.speed_mps,
        focusLine.slant_range_m, focusLine.cpa_receive_s);
      if (!Number.isFinite(frequency)) continue;
      samples.push([time, frequency]);
    }
    const points = samples.map(([time, frequency]) => (
      `${(time - meta.start_s) / (meta.end_s - meta.start_s) * meta.width},`
      + `${overviewFreqY(meta, frequency)}`
    )).join(' ');
    const halo = svgElement('polyline');
    halo.setAttribute('points', points);
    halo.setAttribute('fill', 'none');
    halo.setAttribute('stroke', '#000');
    halo.setAttribute('stroke-width', '6');
    halo.setAttribute('opacity', '0.8');
    halo.setAttribute('vector-effect', 'non-scaling-stroke');
    const line = svgElement('polyline');
    line.setAttribute('points', points);
    line.setAttribute('fill', 'none');
    line.setAttribute('stroke', '#ffe600');
    line.setAttribute('stroke-width', '2.4');
    line.setAttribute('stroke-dasharray', '7 4');
    line.setAttribute('vector-effect', 'non-scaling-stroke');
    line.setAttribute('data-manual-line', 'true');
    svg.append(halo, line);
  }
  if (state.target) {
    const first = entry.group.find(event => (event.ridge || []).length);
    if (first) {
      const point = first.ridge[0];
      const star = svgElement('text');
      star.setAttribute('x', (point.time_s - meta.start_s) / (meta.end_s - meta.start_s) * meta.width);
      star.setAttribute('y', overviewFreqY(meta, point.frequency_hz) - crop.cropH * 0.04);
      star.setAttribute('fill', '#ffe600');
      star.setAttribute('font-size', String(Math.max(0.3, 16 * crop.cropW / Math.max(1, displayWidth))));
      star.setAttribute('font-weight', '700');
      star.setAttribute('paint-order', 'stroke');
      star.setAttribute('stroke', '#000');
      star.setAttribute('stroke-width', '3');
      star.textContent = '★';
      svg.append(star);
    }
  }
}

function drawFocusAxes(meta, crop, displayWidth, displayHeight) {
  const yAxis = $('group-focus-y-axis');
  yAxis.replaceChildren();
  yAxis.style.height = `${displayHeight}px`;
  const ticks = focusFrequencyTicks(meta, crop);
  for (const frequency of ticks) {
    const label = node('span', formatFrequencyTick(frequency));
    label.style.top = `${(overviewFreqY(meta, frequency) - crop.y0) / crop.cropH * displayHeight}px`;
    yAxis.append(label);
  }
  const xAxis = $('group-focus-x-axis');
  xAxis.replaceChildren();
  xAxis.style.width = `${displayWidth}px`;
  const span = crop.t1 - crop.t0;
  const step = niceTimeStep(span);
  const first = Math.ceil(crop.t0 / step) * step;
  for (let time = first; time <= crop.t1 + 1e-9; time += step) {
    const label = node('span', formatClock(time));
    label.style.left = `${(time - crop.t0) / span * 100}%`;
    xAxis.append(label);
  }
}

function solveLinear4(matrix, vector) {
  const rows = matrix.map((row, index) => [...row, vector[index]]);
  for (let column = 0; column < 4; column += 1) {
    let pivot = column;
    for (let row = column + 1; row < 4; row += 1) {
      if (Math.abs(rows[row][column]) > Math.abs(rows[pivot][column])) pivot = row;
    }
    if (Math.abs(rows[pivot][column]) < 1e-12) return null;
    [rows[column], rows[pivot]] = [rows[pivot], rows[column]];
    const divisor = rows[column][column];
    for (let item = column; item < 5; item += 1) rows[column][item] /= divisor;
    for (let row = 0; row < 4; row += 1) {
      if (row === column) continue;
      const factor = rows[row][column];
      if (!factor) continue;
      for (let item = column; item < 5; item += 1) {
        rows[row][item] -= factor * rows[column][item];
      }
    }
  }
  return rows.map(row => row[4]);
}

// Fit a monotonic straight-pass curve to the dominant measured ridge. This is
// a display/review starting point, not a new measurement: it only uses the
// saved ridge samples and never replaces the source evidence.
function straightPassFit(entry) {
  const jobId = renderedJob?.job_id || '';
  const key = `${jobId}:${entry.groupId}`;
  if (autoFitCache.has(key)) return autoFitCache.get(key);
  const start = groupStartTime(entry.group);
  const end = groupEndTime(entry.group);
  const [bandLow, bandHigh] = groupBand(entry.group);
  const candidates = [];
  for (const event of entry.group) {
    const raw = (event.ridge || [])
      .filter(point => Number.isFinite(point.time_s) && Number.isFinite(point.frequency_hz))
      .sort((left, right) => left.time_s - right.time_s);
    if (raw.length < 5) continue;
    candidates.push({
      eventId: event.event_id,
      points: raw,
      median: medianNumber(raw.map(point => point.frequency_hz)),
      count: raw.length,
    });
  }
  if (!candidates.length || !(end > start)) {
    autoFitCache.set(key, null);
    return null;
  }
  // A harmonic group can contain several octave-related ridges. Fit the
  // lowest-frequency cluster, then take its longest ridge; this is the
  // fundamental curve the reviewer is normally looking at.
  // Short fragments below it, such as mains hum, do not describe the flyover.
  const longest = Math.max(...candidates.map(item => item.count));
  const substantial = candidates.filter(item => item.count >= longest / 2);
  const minimumMedian = Math.min(...substantial.map(item => item.median));
  let pool = substantial.filter(item => item.median <= minimumMedian * 1.5);
  if (!pool.length) pool = candidates;
  pool.sort((left, right) => right.count - left.count);
  const reference = pool[0];
  let points = reference.points;
  if (points.length > 120) {
    const sampled = [];
    for (let index = 0; index < 120; index += 1) {
      sampled.push(points[Math.round(index * (points.length - 1) / 119)]);
    }
    points = sampled;
  }
  const times = points.map(point => point.time_s);
  const frequencies = points.map(point => point.frequency_hz);
  const count = points.length;
  const smooth = frequencies.map((_, index) => {
    let total = 0, samples = 0;
    for (let item = Math.max(0, index - 2); item <= Math.min(count - 1, index + 2); item += 1) {
      total += frequencies[item];
      samples += 1;
    }
    return total / samples;
  });
  let cpa = times[Math.floor(count / 2)];
  let steepest = Infinity;
  for (let index = 1; index < count - 1; index += 1) {
    const span = times[index + 1] - times[index - 1];
    if (!(span > 0)) continue;
    const slope = (smooth[index + 1] - smooth[index - 1]) / span;
    if (slope < steepest) {
      steepest = slope;
      cpa = times[index];
    }
  }
  if (!Number.isFinite(cpa)) {
    const lowest = points.reduce((best, point) => (!best || point.frequency_hz < best.frequency_hz ? point : best), null);
    cpa = lowest?.time_s ?? 0.5 * (start + end);
  }
  const frequencyAt = value => {
    if (value <= times[0]) return frequencies[0];
    if (value >= times[count - 1]) return frequencies[count - 1];
    for (let index = 1; index < count; index += 1) {
      if (times[index] >= value) {
        const span = times[index] - times[index - 1];
        const fraction = span > 0 ? (value - times[index - 1]) / span : 0;
        return frequencies[index - 1] + fraction * (frequencies[index] - frequencies[index - 1]);
      }
    }
    return frequencies[count - 1];
  };
  const initialF0 = frequencyAt(cpa);
  const lower = [Math.max(20, bandLow * 0.7), 10, 50, start];
  const upper = [Math.min(8000, Math.max(bandHigh * 1.2, bandLow * 0.7 + 1)), 342.9, 20000, end];
  const clampVector = vector => vector.map((value, index) => (
    Math.max(lower[index], Math.min(upper[index], value))));
  const residual = vector => {
    const values = new Array(count);
    for (let index = 0; index < count; index += 1) {
      const predicted = straightDoppler(times[index], vector[0], vector[1], vector[2], vector[3]);
      if (!Number.isFinite(predicted)) return null;
      values[index] = predicted - frequencies[index];
    }
    return values;
  };
  const costOf = vector => {
    const values = residual(vector);
    if (!values) return Infinity;
    let total = 0;
    for (const value of values) total += value * value;
    return total;
  };
  const fitFrom = startVector => {
    let parameters = clampVector(startVector);
    let damping = 1e-3;
    let best = parameters.slice();
    let bestCost = costOf(parameters);
    for (let iteration = 0; iteration < 30; iteration += 1) {
      const values = residual(parameters);
      if (!values) break;
      const current = costOf(parameters);
      const jacobian = Array.from({length: count}, () => [0, 0, 0, 0]);
      for (let column = 0; column < 4; column += 1) {
        const epsilon = Math.max(1e-6, Math.abs(parameters[column]) * 1e-6);
        const shifted = parameters.slice();
        shifted[column] += epsilon;
        const shiftedValues = residual(shifted);
        if (!shiftedValues) continue;
        for (let row = 0; row < count; row += 1) {
          jacobian[row][column] = (shiftedValues[row] - values[row]) / epsilon;
        }
      }
      const normal = [[0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]];
      const gradient = [0, 0, 0, 0];
      for (let row = 0; row < count; row += 1) {
        for (let left = 0; left < 4; left += 1) {
          gradient[left] += jacobian[row][left] * values[row];
          for (let right = 0; right < 4; right += 1) {
            normal[left][right] += jacobian[row][left] * jacobian[row][right];
          }
        }
      }
      let accepted = false;
      for (let attempt = 0; attempt < 8; attempt += 1) {
        const system = normal.map((row, left) => row.map((value, right) => (
          left === right ? value + damping * Math.max(Math.abs(normal[left][left]), 1e-9) : value)));
        const step = solveLinear4(system, gradient.map(value => -value));
        if (!step) {
          damping *= 10;
          continue;
        }
        const candidate = clampVector(parameters.map((value, index) => value + step[index]));
        const candidateCost = costOf(candidate);
        if (candidateCost < current) {
          parameters = candidate;
          if (candidateCost < bestCost) {
            bestCost = candidateCost;
            best = parameters.slice();
          }
          damping = Math.max(1e-9, damping * 0.5);
          accepted = true;
          break;
        }
        damping *= 4;
      }
      if (!accepted) break;
    }
    return {parameters: best, cost: bestCost};
  };
  let best = null;
  for (const speed of [80, 140, 220, 300]) {
    for (const slant of [800, 2500, 6000, 15000]) {
      const candidate = fitFrom([initialF0, speed, slant, cpa]);
      if (candidate && (!best || candidate.cost < best.cost)) best = candidate;
    }
  }
  if (!best || !Number.isFinite(best.cost)) {
    autoFitCache.set(key, null);
    return null;
  }
  const line = {
    f0_hz: Math.max(bandLow, Math.min(bandHigh, best.parameters[0])),
    speed_mps: Math.max(10, Math.min(300, best.parameters[1])),
    slant_range_m: Math.max(100, Math.min(20000, best.parameters[2])),
    cpa_receive_s: Math.max(start, Math.min(end, best.parameters[3])),
  };
  const residuals = points.map(point => Math.abs(
    point.frequency_hz - straightDoppler(point.time_s, line.f0_hz, line.speed_mps,
      line.slant_range_m, line.cpa_receive_s))).filter(Number.isFinite);
  if (!residuals.length) {
    autoFitCache.set(key, null);
    return null;
  }
  const fit = {
    line,
    rmse: Math.sqrt(residuals.reduce((total, value) => total + value * value, 0) / residuals.length),
    median: medianNumber(residuals),
    points: count,
    eventId: reference.eventId,
  };
  autoFitCache.set(key, fit);
  return fit;
}

function autoManualParameters(entry) {
  const fit = straightPassFit(entry);
  if (fit) return fit.line;
  const start = groupStartTime(entry.group);
  const end = groupEndTime(entry.group);
  const [bandLow, bandHigh] = groupBand(entry.group);
  let best = null, bestScore = -Infinity;
  for (const event of entry.group) {
    const quality = event.quality || {};
    const score = Number.isFinite(quality.f0_hz) ? 1e6 + infoNumber(quality.sequence_score, 0)
      : infoNumber(quality.sequence_score, 0);
    if (score > bestScore) { best = event; bestScore = score; }
  }
  const quality = best?.quality || {};
  const frequencies = entry.group.flatMap(event => (event.ridge || []).map(point => point.frequency_hz));
  const minimumPoint = entry.group.flatMap(event => (event.ridge || []))
    .reduce((lowest, point) => (!lowest || point.frequency_hz < lowest.frequency_hz ? point : lowest), null);
  const clamp = (value, low, high, fallback) => (
    Number.isFinite(value) ? Math.max(low, Math.min(high, value)) : fallback);
  return {
    f0_hz: clamp(infoNumber(quality.f0_hz), bandLow, bandHigh, medianNumber(frequencies)),
    speed_mps: clamp(infoNumber(quality.speed_mps), 10, 300, 200),
    slant_range_m: clamp(infoNumber(quality.slant_m ?? quality.slant_range_m), 100, 20000, 1000),
    cpa_receive_s: clamp(infoNumber(quality.cpa_receive_s, infoNumber(best?.cpa_receive_s, minimumPoint?.time_s)),
      start, end, 0.5 * (start + end)),
  };
}

function manualResidual(entry, line) {
  const residuals = [];
  for (const event of entry.group) {
    for (const point of event.ridge || []) {
      if (!Number.isFinite(point.time_s) || !Number.isFinite(point.frequency_hz)) continue;
      const predicted = straightDoppler(point.time_s, line.f0_hz, line.speed_mps,
        line.slant_range_m, line.cpa_receive_s);
      if (Number.isFinite(predicted)) residuals.push(Math.abs(point.frequency_hz - predicted));
    }
  }
  if (!residuals.length) return null;
  return {median: medianNumber(residuals), count: residuals.length};
}

function syncManualControls(entry) {
  const start = groupStartTime(entry.group);
  const end = groupEndTime(entry.group);
  const [bandLow, bandHigh] = groupBand(entry.group);
  const controls = {
    f0: {element: $('manual-f0'), value: $('manual-f0-value'), min: bandLow, max: bandHigh, step: 0.01,
      format: value => `${value.toFixed(1)} Hz`},
    speed: {element: $('manual-speed'), value: $('manual-speed-value'), min: 10, max: 300, step: 0.1,
      format: value => `${value.toFixed(0)} m/s`},
    slant: {element: $('manual-slant'), value: $('manual-slant-value'), min: 100, max: 20000, step: 1,
      format: value => `${(value / 1000).toFixed(2)} km`},
    cpa: {element: $('manual-cpa'), value: $('manual-cpa-value'), min: start, max: end, step: 0.01,
      format: value => `${value.toFixed(1)} s`},
  };
  const keys = {f0: 'f0_hz', speed: 'speed_mps', slant: 'slant_range_m', cpa: 'cpa_receive_s'};
  for (const [key, control] of Object.entries(controls)) {
    control.element.min = String(control.min);
    control.element.max = String(control.max);
    control.element.step = String(control.step);
    const value = Math.max(control.min, Math.min(control.max, focusLine[keys[key]]));
    control.element.value = String(value);
    const snapped = Number(control.element.value);
    focusLine[keys[key]] = Number.isFinite(snapped) ? snapped : value;
    control.value.textContent = control.format(focusLine[keys[key]]);
  }
}

function updateManualStatus(entry) {
  const status = $('manual-line-status');
  if (!status) return;
  if (!focusLineSaved && !focusLineDirty) {
    status.textContent = focusLineAuto
      ? `Automatic starting fit · RMSE ${focusLineAuto.rmse.toFixed(1)} Hz over ${focusLineAuto.points} measured samples; adjust and use.`
        + (focusLineAuto.rmse > 1.5 ? ' Poor straight-pass fit; check the curve shape.' : '')
      : 'No manual line saved; sliders show an automatic starting estimate.';
    return;
  }
  if (focusLineDirty) {
    status.textContent = focusLineSaved
      ? 'Unsaved slider changes; Use this line replaces the saved line.'
      : 'Unsaved manual line; Use this line to save it.';
    return;
  }
  const residual = manualResidual(entry, focusLine);
  status.textContent = residual
    ? `Saved user-assisted line · median residual ${residual.median.toFixed(1)} Hz over ${residual.count} measured samples.`
    : 'Saved user-assisted line.';
}

function groupAudioEvent(entry) {
  const events = (entry.group || []).filter(event => (event.ridge || []).length);
  if (!events.length) return null;
  return events.reduce((best, event) => (
    !best || (event.ridge || []).length > (best.ridge || []).length ? event : best), null);
}

function focusAudioUrl(jobId, path) {
  const version = artifactVersion(jobId, path) ?? (mediaJob === jobId ? mediaIndex?.version : null);
  return `${artifactUrl(jobId, path)}${version ? `?v=${encodeURIComponent(version)}` : ''}`;
}

function appendGroupAudioPlayer(container, jobId, path, label, ariaLabel) {
  container.append(node('span', label, 'help'));
  const player = document.createElement('audio');
  player.controls = true;
  player.preload = 'metadata';
  player.src = focusAudioUrl(jobId, path);
  player.setAttribute('aria-label', ariaLabel);
  container.append(player);
}

async function renderGroupAudio(entry, value) {
  const container = $('group-audio');
  const meta = $('group-audio-meta');
  if (!container) return;
  const event = groupAudioEvent(entry);
  if (!event) {
    if (meta) meta.textContent = '';
    container.textContent = 'No measured ridge is available for audio.';
    return;
  }
  if (mediaJob !== value.job_id) await loadMediaIndex(value.job_id);
  if (activeJob !== value.job_id || focusGroupId !== entry.groupId || !$('group-focus')?.open) return;
  const media = mediaJob === value.job_id ? mediaIndex?.events?.[event.event_id] || null : null;
  const audio = media?.audio || null;
  const rawPath = audio?.raw ? `discovery/${audio.raw}` : `discovery/${event.event_id}-audio.wav`;
  const rawAvailable = !!audio?.raw || hasArtifact(value.job_id, rawPath);
  const bandPath = audio?.band_limited ? `discovery/${audio.band_limited}` : null;
  const bandAvailable = !!bandPath && hasArtifact(value.job_id, bandPath);
  const signature = `${value.job_id}:${entry.groupId}:${event.event_id}:${rawAvailable}:${bandAvailable}:${focusAudioBusy}`;
  if (signature === focusAudioKey) return;
  focusAudioKey = signature;
  container.replaceChildren();
  if (meta) {
    meta.textContent = `Representative ridge ${event.event_id} · ${formatEventSeconds(event.start_s)}–${formatEventSeconds(event.end_s)} s`;
  }
  const bounds = `${formatEventSeconds(event.start_s)}–${formatEventSeconds(event.end_s)} s`;
  if (rawAvailable) {
    appendGroupAudioPlayer(container, value.job_id, rawPath,
      `Raw excerpt · ${bounds}${audio?.truncated ? ' · centered excerpt' : ''}`,
      `Raw audio excerpt for ${entry.groupId}`);
  }
  if (bandAvailable) {
    appendGroupAudioPlayer(container, value.job_id, bandPath,
      'Band-limited excerpt · illustrative, not used for detection or scoring',
      `Band-limited audio excerpt for ${entry.groupId}`);
  }
  if (!rawAvailable) {
    const box = node('div', undefined, 'group-audio-actions');
    box.append(node('span', 'Listening excerpts are generated on demand from the preserved recording.', 'help'));
    const button = node('button', focusAudioBusy ? 'Generating…' : 'Generate group audio', 'secondary');
    button.type = 'button';
    button.disabled = focusAudioBusy;
    button.addEventListener('click', () => generateGroupAudio(event, value, button));
    box.append(button);
    container.append(box);
  }
}

async function generateGroupAudio(event, value, button) {
  if (focusAudioBusy) return;
  focusAudioBusy = true;
  focusAudioKey = '';
  button.disabled = true;
  button.textContent = 'Generating…';
  try {
    await api(`/api/jobs/${value.job_id}/events/${encodeURIComponent(event.event_id)}/audio`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}',
    });
    mediaJob = null;
    await refreshEvidence(value.job_id, renderedJob, true);
    focusAudioBusy = false;
    focusAudioKey = '';
    if (activeJob === value.job_id && $('group-focus')?.open) renderGroupFocus();
  } catch (error) {
    focusAudioBusy = false;
    focusAudioKey = '';
    button.disabled = false;
    button.textContent = 'Generate group audio';
    showError(`Could not generate group audio: ${error.message}`);
  }
}

function renderGroupFocus() {
  const dialog = $('group-focus');
  const value = renderedJob;
  if (!dialog?.open && dialog?.hidden !== false) return;
  const entry = entryForFocus();
  if (!entry || !value) {
    if (dialog?.open) dialog.close();
    return;
  }
  const state = groupReviewFor(entry.groupId, value);
  const overview = overviewJob === value.job_id ? overviewMeta : null;
  const cropMeta = focusCropMetaFor(value.job_id, entry.groupId);
  const meta = cropMeta || overview;
  $('group-focus-title').textContent = `${groupShortLabel(value, entry.groupId)} · ${entry.merged ? 'merged group' : 'group'}`;
  $('group-focus-title').title = entry.merged ? entry.memberIds.join(', ') : entry.groupId;
  const stateBadge = $('group-focus-state');
  stateBadge.textContent = `${groupStateLabel(state.real_curve)}${state.target ? ' · target' : ''}`;
  stateBadge.className = `badge ${state.real_curve}`;
  const ids = visibleGroupIds();
  const position = Math.max(0, ids.indexOf(entry.groupId));
  $('group-focus-position').textContent = ids.length ? `${position + 1} / ${ids.length}` : '';
  const start = groupStartTime(entry.group);
  const end = groupEndTime(entry.group);
  const [low, high] = groupBand(entry.group);
  const flags = entry.group.filter(event => ridgeShape(event).warning).length;
  $('group-focus-meta').textContent =
    `${formatEventSeconds(start)}–${formatEventSeconds(end)} s · ${Math.round(low)}–${Math.round(high)} Hz · `
    + `${entry.group.length} ridge${entry.group.length === 1 ? '' : 's'}`
    + `${flags ? ` · ${flags} shape flag${flags === 1 ? '' : 's'}` : ''}`
    + `${entry.merged ? ` · merged from ${entry.memberIds.length} groups` : ''}`
    + `${cropMeta ? ' · high-resolution crop' : ''}`;
  $('group-focus-flags').replaceChildren(...groupFlagsCell(entry, value).childNodes);
  $('group-focus-curve').value = state.real_curve;
  const target = $('group-focus-target');
  target.checked = !!state.target;
  target.disabled = state.real_curve !== 'good';
  $('group-focus-merge-info').textContent = entry.merged
    ? `Members: ${entry.memberIds.map(groupId => rawGroupShortLabel(value, groupId)).join(' + ')}`
    : '';
  $('group-focus-unmerge').hidden = !entry.merged;
  const lineKey = `${value.job_id}:${entry.groupId}`;
  if (focusLineGroup !== lineKey) {
    const saved = manualLines.lines?.[entry.groupId];
    const fit = saved ? null : straightPassFit(entry);
    focusLine = saved
      ? {f0_hz: saved.f0_hz, speed_mps: saved.speed_mps,
         slant_range_m: saved.slant_range_m, cpa_receive_s: saved.cpa_receive_s}
      : (fit ? fit.line : autoManualParameters(entry));
    focusLineAuto = fit;
    focusLineSaved = !!saved;
    focusLineGroup = lineKey;
    focusLineDirty = false;
  }
  if (!meta) {
    $('group-focus-image').removeAttribute('src');
    $('group-focus-svg').replaceChildren();
    $('group-focus-y-axis').replaceChildren();
    $('group-focus-x-axis').replaceChildren();
    $('group-focus-meta').textContent += ' · full-spectrogram overview unavailable for this job';
    focusGeometry = null;
    syncManualControls(entry);
    updateManualStatus(entry);
    renderGroupAudio(entry, value);
    return;
  }
  const crop = cropMeta
    ? {t0: meta.start_s, t1: meta.end_s, f0: meta.frequency_hz[0], f1: meta.frequency_hz[1],
       x0: 0, y0: 0, cropW: meta.width, cropH: meta.height}
    : focusCrop(entry, meta);
  const scroll = $('group-focus-scroll');
  const available = Math.max(240, (dialog.clientWidth || window.innerWidth) - 92);
  const displayWidth = Math.max(240, Math.min(available, 1200));
  const maxHeight = Math.max(220, Math.min(480, Math.round(window.innerHeight * 0.46)));
  const displayHeight = Math.max(230, Math.min(maxHeight, Math.round(displayWidth * 0.38)));
  focusGeometry = {entry, meta, crop, displayWidth};
  const wrap = $('group-focus-image-wrap');
  wrap.style.width = `${displayWidth}px`;
  wrap.style.height = `${displayHeight}px`;
  wrap.classList.toggle('high-res-crop', !!cropMeta);
  if (scroll) scroll.style.width = `${displayWidth}px`;
  const scaleX = displayWidth / crop.cropW;
  const scaleY = displayHeight / crop.cropH;
  const stack = $('group-focus-image-stack');
  if (cropMeta) {
    stack.style.width = `${displayWidth}px`;
    stack.style.height = `${displayHeight}px`;
    stack.style.left = '0px';
    stack.style.top = '0px';
  } else {
    stack.style.width = `${meta.width * scaleX}px`;
    stack.style.height = `${meta.height * scaleY}px`;
    stack.style.left = `${-crop.x0 * scaleX}px`;
    stack.style.top = `${-crop.y0 * scaleY}px`;
  }
  const image = $('group-focus-image');
  if (cropMeta) {
    image.src = `${artifactUrl(value.job_id, cropMeta.image)}?v=${encodeURIComponent(cropMeta.image)}`;
  } else {
    const version = artifactVersion(value.job_id, 'discovery/overview.png');
    image.src = `${artifactUrl(value.job_id, 'discovery/overview.png')}${version ? `?v=${encodeURIComponent(version)}` : ''}`;
  }
  image.alt = `Zoomed spectrogram ${formatEventSeconds(crop.t0)} to ${formatEventSeconds(crop.t1)} seconds and ${Math.round(crop.f0)} to ${Math.round(crop.f1)} hertz`;
  drawFocusAxes(meta, crop, displayWidth, displayHeight);
  syncManualControls(entry);
  drawFocusCurves();
  updateManualStatus(entry);
  renderGroupAudio(entry, value);
}

async function useManualLine(button) {
  if (!activeJob || !focusGroupId || !focusLine) return;
  const entry = entryForFocus();
  if (!entry) return;
  const previous = button.textContent;
  button.disabled = true;
  button.textContent = 'Saving…';
  try {
    const value = await api(`/api/jobs/${activeJob}/manual-lines`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({group_id: focusGroupId, line: focusLine}),
    });
    if (activeJob !== renderedJob?.job_id) return;
    manualLines = value;
    focusLineSaved = true;
    focusLineDirty = false;
    const state = groupReviewFor(focusGroupId, renderedJob);
    if (state.real_curve !== 'good') {
      await saveGroupReview(focusGroupId, 'good', state.target);
    } else {
      evidenceKey = '';
      renderOverview(renderedJob, true);
      renderEvents(renderedJob, true);
    }
    if ($('group-focus')?.open) renderGroupFocus();
  } catch (error) {
    showError(`Could not save the manual line: ${error.message}`);
  } finally {
    button.disabled = false;
    button.textContent = previous;
  }
}

async function resetManualLine(button) {
  if (!activeJob || !focusGroupId || !focusLine) return;
  const entry = entryForFocus();
  if (!entry) return;
  button.disabled = true;
  try {
    if (focusLineSaved) {
      const value = await api(`/api/jobs/${activeJob}/manual-lines`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({group_id: focusGroupId, line: null}),
      });
      if (activeJob !== renderedJob?.job_id) return;
      manualLines = value;
    }
    const fit = straightPassFit(entry);
    focusLineAuto = fit;
    focusLine = fit ? fit.line : autoManualParameters(entry);
    focusLineSaved = false;
    focusLineDirty = false;
    evidenceKey = '';
    renderOverview(renderedJob, true);
    renderEvents(renderedJob, true);
    if ($('group-focus')?.open) renderGroupFocus();
  } catch (error) {
    showError(`Could not reset the manual line: ${error.message}`);
  } finally {
    button.disabled = false;
  }
}

function autoManualLine() {
  const entry = entryForFocus();
  if (!entry) return;
  const fit = straightPassFit(entry);
  focusLineAuto = fit;
  focusLine = fit ? fit.line : autoManualParameters(entry);
  focusLineDirty = true;
  syncManualControls(entry);
  drawFocusCurves();
  updateManualStatus(entry);
}

function updateManualFromSlider() {
  const entry = entryForFocus();
  if (!entry || !focusLine) return;
  const mapping = {
    'manual-f0': ['f0_hz', value => `${value.toFixed(1)} Hz`],
    'manual-speed': ['speed_mps', value => `${value.toFixed(0)} m/s`],
    'manual-slant': ['slant_range_m', value => `${(value / 1000).toFixed(2)} km`],
    'manual-cpa': ['cpa_receive_s', value => `${value.toFixed(1)} s`],
  };
  for (const [id, [key, format]] of Object.entries(mapping)) {
    const element = $(id);
    if (!element) continue;
    const value = Number(element.value);
    if (!Number.isFinite(value)) continue;
    focusLine[key] = value;
    $(`${id}-value`).textContent = format(value);
  }
  focusLineDirty = true;
  drawFocusCurves();
  updateManualStatus(entry);
}

async function saveGroupReview(groupId, realCurve, target) {
  if (!activeJob) return;
  try {
    const value = await api(`/api/jobs/${activeJob}/group-reviews`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({group_id: groupId, real_curve: realCurve, target: !!target}),
    });
    if (activeJob !== renderedJob?.job_id) return;
    groupReviews = value;
    evidenceKey = '';
    renderOverview(renderedJob, true);
    renderEvents(renderedJob, true);
    showError();
    if (focusGroupId === groupId && $('group-focus')?.open) renderGroupFocus();
  } catch (error) {
    // Show the saved state again, because the control already changed.
    if (renderedJob) renderOverview(renderedJob, true);
    showError(`Could not save group review: ${error.message}.`);
  }
}

async function startGroupReanalysis(count, button) {
  if (reanalysisPending || !activeJob || count < 1) return;
  if (!confirm(`Analyze ${count} good curve group${count === 1 ? '' : 's'}? A new job will re-measure the groups and search; this job is preserved.`)) return;
  reanalysisPending = true;
  button.disabled = true;
  try {
    const queued = await api(`/api/jobs/${activeJob}/reanalyze-groups`, {method: 'POST'});
    selectJob(queued.job_id);
  } catch (error) {
    showError(`Could not start group analysis: ${error.message}`);
    button.disabled = false;
  } finally {
    reanalysisPending = false;
  }
}

function ridgeChart(event) {
  if (!Array.isArray(event.ridge) || event.ridge.length < 2) return null;
  const width = 340, height = 128, left = 38, right = 8, top = 10, bottom = 22;
  const stride = Math.max(1, Math.ceil(event.ridge.length / 600));
  const ridge = stride === 1 ? event.ridge
    : event.ridge.filter((_, index) => index % stride === 0 || index === event.ridge.length - 1);
  const t0 = Math.min(event.start_s, ridge[0].time_s);
  const t1 = Math.max(event.end_s, ridge[ridge.length - 1].time_s);
  let f0 = event.band_hz[0], f1 = event.band_hz[1];
  const fpad = Math.max(1, (f1 - f0) * 0.05);
  f0 -= fpad; f1 += fpad;
  const dx = Math.max(1e-9, t1 - t0), df = Math.max(1e-9, f1 - f0);
  const x = value => left + ((value - t0) / dx) * (width - left - right);
  const y = value => height - bottom - ((value - f0) / df) * (height - top - bottom);
  const svg = svgNode('svg', {
    viewBox: `0 0 ${width} ${height}`, class: 'ridge-chart', role: 'img',
    'aria-label': `Measured ridge for ${event.event_id}: ${formatEventSeconds(t0)} to ${formatEventSeconds(t1)} seconds, ${Math.round(event.band_hz[0])} to ${Math.round(event.band_hz[1])} hertz`,
  });
  svg.append(svgNode('rect', {x: 0, y: 0, width, height, fill: '#0d1517'}));
  svg.append(svgNode('line', {x1: left, y1: top, x2: left, y2: height - bottom, stroke: '#334247'}));
  svg.append(svgNode('line', {x1: left, y1: height - bottom, x2: width - right, y2: height - bottom, stroke: '#334247'}));
  const segments = ridgeSegments(event);
  for (const segment of segments) {
    if (segment.length < 2) continue;
    svg.append(svgNode('polyline', {
      points: segment.map(point => `${x(point.time_s).toFixed(1)},${y(point.frequency_hz).toFixed(1)}`).join(' '),
      fill: 'none', stroke: '#baf078', 'stroke-width': '1.8',
      'stroke-linejoin': 'round', 'stroke-linecap': 'round',
    }));
  }
  const label = (attributes, text) => {
    const element = svgNode('text', {fill: '#a6b8bd', 'font-size': '9', ...attributes});
    element.textContent = text; svg.append(element);
  };
  label({x: left - 4, y: top + 4, 'text-anchor': 'end'}, String(Math.round(f1)));
  label({x: left - 4, y: height - bottom + 4, 'text-anchor': 'end'}, String(Math.round(f0)));
  label({x: left, y: height - 6}, `${formatEventSeconds(t0)} s`);
  label({x: width - right, y: height - 6, 'text-anchor': 'end'}, `${formatEventSeconds(t1)} s`);
  return svg;
}

function ridgeSegments(event) {
  const segments = []; let current = [];
  const threshold = ridgeGapInfo(event).threshold;
  for (const point of event.ridge || []) {
    if (current.length && point.time_s - current[current.length - 1].time_s > threshold + 1e-9) {
      segments.push(current); current = [];
    }
    current.push(point);
  }
  if (current.length) segments.push(current);
  // Split the original measurements before thinning. Keep both sides of every
  // real gap, and never interpret skipped display points as missing samples.
  const stride = Math.max(1, Math.ceil((event.ridge?.length || 0) / 600));
  return segments.map(segment => segment.filter((_, index) =>
    index === 0 || index === segment.length - 1 || index % stride === 0));
}

function groupChart(events, groupId) {
  const curves = events
    .filter(event => Array.isArray(event.ridge) && event.ridge.length >= 2)
    .map(event => ({event, points: event.ridge}));
  if (!curves.length) return null;
  const width = 900, height = 260, left = 45, right = 12, top = 16, bottom = 28;
  let t0 = Infinity, t1 = -Infinity, f0 = Infinity, f1 = -Infinity;
  for (const {points} of curves) {
    for (const point of points) {
      t0 = Math.min(t0, point.time_s); t1 = Math.max(t1, point.time_s);
      f0 = Math.min(f0, point.frequency_hz); f1 = Math.max(f1, point.frequency_hz);
    }
  }
  const tpad = Math.max(2, (t1 - t0) * 0.03);
  const fpad = Math.max(1, (f1 - f0) * 0.05);
  t0 = Math.max(0, t0 - tpad); t1 += tpad; f0 -= fpad; f1 += fpad;
  if (t1 - t0 < 1) t1 = t0 + 1;
  if (f1 - f0 < 10) { const center = (f0 + f1) / 2; f0 = center - 5; f1 = center + 5; }
  const logScale = f1 / Math.max(0.1, f0) > 8;
  const low = logScale ? Math.max(0.1, f0) : f0;
  const x = value => left + ((value - t0) / (t1 - t0)) * (width - left - right);
  const y = value => {
    const share = logScale
      ? Math.log(Math.max(low, value) / low) / Math.log(f1 / low)
      : (value - low) / (f1 - low);
    return height - bottom - share * (height - top - bottom);
  };
  const svg = svgNode('svg', {
    viewBox: `0 0 ${width} ${height}`, class: 'group-chart', role: 'img',
    'aria-label': `${groupId}: ${curves.length} compounded measured ridges${logScale ? ', log frequency' : ''}`,
  });
  svg.append(svgNode('rect', {x: 0, y: 0, width, height, fill: '#0d1517'}));
  svg.append(svgNode('line', {x1: left, y1: top, x2: left, y2: height - bottom, stroke: '#334247'}));
  svg.append(svgNode('line', {x1: left, y1: height - bottom, x2: width - right, y2: height - bottom, stroke: '#334247'}));
  curves.forEach(({event, points}, index) => {
    const color = `hsl(${Math.round(index * 360 / Math.max(1, curves.length))}, 75%, 68%)`;
    const segments = []; let current = [];
    const gap = ridgeGapInfo(event).threshold;
    for (const point of points) {
      if (current.length && point.time_s - current[current.length - 1].time_s > gap) {
        segments.push(current); current = [];
      }
      current.push(point);
    }
    if (current.length) segments.push(current);
    for (const segment of segments) {
      if (segment.length < 2) continue;
      svg.append(svgNode('polyline', {
        points: segment.map(point => `${x(point.time_s).toFixed(1)},${y(point.frequency_hz).toFixed(1)}`).join(' '),
        fill: 'none', stroke: color, 'stroke-width': '1.4',
        'stroke-linejoin': 'round', 'stroke-linecap': 'round',
      }));
    }
  });
  const label = (attributes, text) => {
    const element = svgNode('text', {fill: '#a6b8bd', 'font-size': '10', ...attributes});
    element.textContent = text; svg.append(element);
  };
  label({x: left - 5, y: top + 4, 'text-anchor': 'end'}, String(Math.round(f1)));
  label({x: left - 5, y: height - bottom + 4, 'text-anchor': 'end'}, String(Math.round(low)));
  label({x: left, y: height - 7}, `${formatEventSeconds(t0)} s`);
  label({x: width - right, y: height - 7, 'text-anchor': 'end'}, `${formatEventSeconds(t1)} s`);
  label({x: left + 5, y: top + 10, fill: '#f3f8f5'}, `${curves.length} compounded ridges · each colour is one ridge${logScale ? ' · log frequency' : ''}`);
  return svg;
}

async function submitReview(jobId, eventIds, label, note = '') {
  try {
    const saved = await api(`/api/jobs/${jobId}/reviews`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({label, event_ids: eventIds, note}),
    });
    if (jobId !== activeJob) return;
    reviews = saved;
    $('connection').textContent = '';
    renderEvents(renderedJob, true);
  } catch (error) {
    if (jobId !== activeJob) return;
    showError(`Could not save review labels: ${error.message}`);
    renderEvents(renderedJob, true);
  }
}

function reviewControl(event, jobId) {
  const wrapper = node('div', undefined, 'event-review');
  const row = node('div', undefined, 'review-row');
  row.append(node('label', 'Review', 'review-label'));
  const select = node('select', undefined, 'review-select');
  select.setAttribute('aria-label', `Review ${event.event_id}`);
  for (const [value, text] of Object.entries(REVIEW_LABELS)) {
    const option = node('option', text); option.value = value; select.append(option);
  }
  select.value = reviewLabel(event);
  const note = node('input', undefined, 'review-note');
  note.type = 'text'; note.maxLength = 1000;
  note.placeholder = 'Optional review note';
  note.value = reviewNote(event);
  let saveTimer = null;
  const save = (always = false) => {
    if (!always && select.value === 'unreviewed') return;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => submitReview(jobId, [event.event_id], select.value, note.value.trim()), 250);
  };
  select.addEventListener('change', () => save(true));
  note.addEventListener('change', () => save(false));
  row.append(select);
  wrapper.append(row, note, node('p', 'Annotations do not change this job\'s scores, candidates or location.', 'help'));
  return wrapper;
}

function groupReviewControl(group, jobId) {
  const labels = new Set(group.map(reviewLabel));
  const select = node('select', undefined, 'review-select');
  select.setAttribute('aria-label', 'Review all curves in this harmonic group');
  select.title = 'Applies to every ridge in this group; per-curve notes are replaced.';
  const prompt = node('option', 'Group review…'); prompt.value = ''; select.append(prompt);
  for (const [value, text] of Object.entries(REVIEW_LABELS)) {
    const option = node('option', text); option.value = value; select.append(option);
  }
  select.value = labels.size === 1 ? [...labels][0] : '';
  select.addEventListener('change', () => {
    if (select.value) submitReview(jobId, group.map(event => event.event_id), select.value, '');
  });
  return select;
}

function groupBulkControls(group, groupId, jobId) {
  const controls = node('div', undefined, 'group-bulk');
  const flagged = group.filter(event => ridgeShape(event).warning && reviewLabel(event) === 'unreviewed');
  const unreviewed = group.filter(event => reviewLabel(event) === 'unreviewed');
  const labeled = group.filter(event => reviewLabel(event) !== 'unreviewed');
  const add = (text, title, enabled, action) => {
    const button = node('button', text, 'secondary');
    button.type = 'button';
    button.disabled = !enabled;
    button.title = title;
    button.addEventListener('click', action);
    controls.append(button);
  };
  add(`Mark flagged false positive${flagged.length ? ` (${flagged.length})` : ''}`,
    flagged.length
      ? 'Marks flagged, unreviewed curves in this group as false positives. Confirmed curves are not changed.'
      : 'No flagged, unreviewed curves in this group.',
    flagged.length > 0,
    () => submitReview(jobId, flagged.map(event => event.event_id), 'false_positive', ''));
  add(`Mark all unreviewed false positive${unreviewed.length ? ` (${unreviewed.length})` : ''}`,
    unreviewed.length
      ? 'Marks every unreviewed curve in this group as a false positive after confirmation.'
      : 'No unreviewed curves in this group.',
    unreviewed.length > 0,
    () => {
      if (!confirm(`Mark ${unreviewed.length} unreviewed curve${unreviewed.length === 1 ? '' : 's'} in group ${groupId} as false positive? Existing review notes for these curves will be replaced.`)) return;
      submitReview(jobId, unreviewed.map(event => event.event_id), 'false_positive', '');
    });
  add('Clear group labels',
    labeled.length
      ? `Removes review labels and notes from all ${group.length} curves in this group.`
      : 'No review labels to clear in this group.',
    labeled.length > 0,
    () => submitReview(jobId, group.map(event => event.event_id), 'unreviewed', ''));
  return controls;
}

async function loadSourceReview(value) {
  const sourceId = value.review?.source_job_id;
  if (!sourceId) {
    sourceReview = null;
    renderSourceReview(value);
    return;
  }
  if (sourceReview?.jobId === sourceId) {
    renderSourceReview(value);
    return;
  }
  sourceReview = {jobId: sourceId, state: 'loading'};
  renderSourceReview(value);
  try {
    const [source, labels] = await Promise.all([
      api(`/api/jobs/${sourceId}`),
      api(`/api/jobs/${sourceId}/reviews`),
    ]);
    if (activeJob !== value.job_id) return;
    sourceReview = {jobId: sourceId, state: 'ready', result: source, reviews: labels};
  } catch (error) {
    if (activeJob !== value.job_id) return;
    sourceReview = {jobId: sourceId, state: 'unavailable', error: error.message};
  }
  if (activeJob === value.job_id) renderSourceReview(value);
}

function renderSourceReview(value) {
  const container = $('source-review');
  if (!container) return;
  container.replaceChildren();
  const sourceId = value.review?.source_job_id;
  if (!sourceId) { container.hidden = true; return; }
  const excluded = Array.isArray(value.review.excluded_event_ids) ? value.review.excluded_event_ids : [];
  const details = node('details', undefined, 'source-review');
  details.append(node('summary', `Excluded by review · ${excluded.length} curve${excluded.length === 1 ? '' : 's'}`));
  const context = node('p', 'Labels recorded in ', 'help');
  const link = node('a', `source job ${sourceId.slice(0, 12)}`);
  link.href = `/?job=${encodeURIComponent(sourceId)}`;
  context.append(link, document.createTextNode('.'));
  details.append(context);
  if (!sourceReview || sourceReview.state === 'loading') {
    details.append(node('p', 'Reading the source job and its review labels…', 'help'));
  } else if (sourceReview.state === 'unavailable') {
    details.append(node('p', `The source job is unavailable (${sourceReview.error}). The excluded event IDs are listed below; their review labels could not be read.`, 'help'));
  }
  const sourceEvents = new Map();
  if (sourceReview?.state === 'ready') {
    for (const event of sourceReview.result?.events || []) {
      if (event && typeof event.event_id === 'string') sourceEvents.set(event.event_id, event);
    }
    if (!sourceEvents.size) {
      details.append(node('p', 'The source result has no retained event records.', 'help'));
    }
  }
  const list = node('ul', undefined, 'source-review-list');
  for (const eventId of excluded) {
    const sourceEvent = sourceEvents.get(eventId);
    const label = sourceReview?.state === 'ready'
      ? REVIEW_LABELS[sourceReview.reviews?.labels?.[eventId]?.label] || 'Unreviewed'
      : 'Label unavailable';
    const note = sourceReview?.state === 'ready' ? sourceReview.reviews?.labels?.[eventId]?.note || '' : '';
    const line = node('li');
    line.append(node('strong', eventId), document.createTextNode(
      sourceEvent
        ? ` · ${formatEventSeconds(sourceEvent.start_s)}–${formatEventSeconds(sourceEvent.end_s)} s · `
          + `${Math.round(sourceEvent.band_hz[0])}–${Math.round(sourceEvent.band_hz[1])} Hz · `
          + `${sourceEvent.harmonic_group_id || 'no harmonic group'} · ${label}${note ? ` · “${note}”` : ''}`
        : ` · ${label}${note ? ` · “${note}”` : ''} · not present in the source result`));
    list.append(line);
  }
  if (excluded.length) details.append(list);
  container.append(details);
  container.hidden = false;
}

function renderedEventCards() {
  return [...($('events')?.querySelectorAll('.event-card[data-event-id]') || [])];
}

function focusedEventCard() {
  const active = document.activeElement;
  return active instanceof Element ? active.closest('.event-card[data-event-id]') : null;
}

function moveEventFocus(step) {
  const cards = renderedEventCards();
  if (!cards.length) return;
  const current = focusedEventCard();
  const index = current ? cards.indexOf(current) : -1;
  const next = index < 0
    ? (step > 0 ? 0 : cards.length - 1)
    : (index + step + cards.length) % cards.length;
  cards[next].focus();
}

function setKeyboardHelp(visible) {
  keyboardHelpVisible = visible;
  const help = $('keyboard-help');
  if (help) help.hidden = !visible;
}

function reviewFocusedEvent(label) {
  if (GROUP_REVIEW_MODE) return;
  const card = focusedEventCard();
  if (!card || !activeJob) return;
  const event = (renderedJob?.events || []).find(item => item.event_id === card.dataset.eventId);
  if (!event) return;
  submitReview(activeJob, [event.event_id], label, label === 'unreviewed' ? '' : reviewNote(event));
}

function editableTarget(target) {
  return target instanceof Element
    && Boolean(target.closest('input, select, textarea, [contenteditable="true"]'))
    || (target instanceof HTMLElement && target.isContentEditable);
}

async function applyGroupLabel(groupId, label) {
  if (!groupId || !renderedJob) return;
  const state = groupReviewFor(groupId, renderedJob);
  await saveGroupReview(groupId, label, label === 'good' ? state.target : false);
  if (selectedGroup === groupId) focusGroupRow(groupId);
}

async function toggleGroupTarget(groupId) {
  if (!groupId || !renderedJob) return;
  const state = groupReviewFor(groupId, renderedJob);
  await saveGroupReview(groupId, 'good', state.real_curve === 'good' ? !state.target : true);
  if (selectedGroup === groupId) focusGroupRow(groupId);
}

function handleGroupReviewKey(event) {
  const key = event.key.toLowerCase();
  if (event.repeat && (key === 'g' || key === 'b' || key === 't')) return;
  if (key === 'j' || key === 'arrowdown') {
    if (!visibleGroupIds().length) return;
    event.preventDefault();
    stepGroup(1);
  } else if (key === 'k' || key === 'arrowup') {
    if (!visibleGroupIds().length) return;
    event.preventDefault();
    stepGroup(-1);
  } else if (key === 'g' || key === 'b') {
    const groupId = reviewedGroupId();
    if (!groupId) return;
    event.preventDefault();
    if (selectedGroup !== groupId) selectGroup(groupId, {scroll: true});
    void applyGroupLabel(groupId, key === 'g' ? 'good' : 'bad');
  } else if (key === 't') {
    const groupId = reviewedGroupId();
    if (!groupId) return;
    event.preventDefault();
    if (selectedGroup !== groupId) selectGroup(groupId, {scroll: true});
    void toggleGroupTarget(groupId);
  }
}

document.addEventListener('keydown', event => {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
  if (editableTarget(event.target)) return;
  if ($('lightbox')?.open) return;
  if ($('group-focus')?.open) return;
  if (!activeJob) return;
  if (GROUP_REVIEW_MODE) {
    handleGroupReviewKey(event);
    return;
  }
  if (event.key === 'j' || event.key === 'ArrowDown') {
    if (!renderedEventCards().length) return;
    event.preventDefault();
    moveEventFocus(1);
  } else if (event.key === 'k' || event.key === 'ArrowUp') {
    if (!renderedEventCards().length) return;
    event.preventDefault();
    moveEventFocus(-1);
  } else if (event.key === 'f' || event.key === 'c' || event.key === 'u') {
    if (!focusedEventCard()) return;
    event.preventDefault();
    reviewFocusedEvent({f: 'false_positive', c: 'confirmed', u: 'unreviewed'}[event.key]);
  } else if (event.key === '?') {
    event.preventDefault();
    setKeyboardHelp(!keyboardHelpVisible);
  }
});

async function startReanalysis(count, button) {
  if (reanalysisPending) return;
  if (!confirm(`Start a new user-assisted analysis without ${count} curve${count === 1 ? '' : 's'} marked false positive? The current job and its result will not change.`)) return;
  reanalysisPending = true; button.disabled = true;
  try {
    const queued = await api(`/api/jobs/${activeJob}/reanalyze`, {method: 'POST'});
    selectJob(queued.job_id);
  } catch (error) {
    showError(`Could not start re-analysis: ${error.message}`);
    button.disabled = false;
  } finally {
    reanalysisPending = false;
  }
}

function eventCard(value, event) {
  const id = event.event_id;
  const label = GROUP_REVIEW_MODE ? 'measured' : reviewLabel(event);
  const shape = ridgeShape(event);
  const card = node('article', undefined, `event-card ${label}`);
  card.dataset.eventId = id;
  card.tabIndex = -1;
  if (!GROUP_REVIEW_MODE) card.setAttribute('aria-keyshortcuts', 'F C U');
  const head = node('div', undefined, 'event-card-head');
  head.append(node('strong', id), node('span', GROUP_REVIEW_MODE ? 'Measured ridge' : REVIEW_LABELS[label], `badge ${label}`));
  if (shape.warning) {
    head.append(node('span', shape.warning === 'gap' ? 'Gap' : 'Non-monotonic', 'badge warning'));
  }
  card.append(head);
  card.append(node('p', `${formatEventSeconds(event.start_s)}–${formatEventSeconds(event.end_s)} s · ${Math.round(event.band_hz[0])}–${Math.round(event.band_hz[1])} Hz${event.harmonic_group_id ? ` · ${event.harmonic_group_id}` : ''}`, 'mono'));
  if (shape.warning === 'gap') {
    card.append(node('p', `Measured ridge is broken at ${shape.gaps.count} gap${shape.gaps.count === 1 ? '' : 's'} greater than ${shape.gaps.threshold.toFixed(1)} s (max ${shape.gaps.maximum.toFixed(1)} s). The line is not connected across the gap; values after it are a separate fragment.`, 'help shape-warning'));
  } else if (shape.warning === 'non-monotonic') {
    card.append(node('p', `Measured ridge reverses direction ${shape.reversals} time${shape.reversals === 1 ? '' : 's'}. A simple straight-pass Doppler curve is monotonic; this is not a confirmed Doppler shape.`, 'help shape-warning'));
  }
  const chart = ridgeChart(event);
  if (chart) card.append(chart);
  const media = mediaJob === value.job_id ? mediaIndex?.events?.[id] || null : null;
  const mediaVersion = mediaJob === value.job_id ? mediaIndex?.version : null;
  const mediaUrl = path => {
    const version = artifactVersion(value.job_id, path) ?? mediaVersion;
    return `${artifactUrl(value.job_id, path)}${version ? `?v=${encodeURIComponent(version)}` : ''}`;
  };
  const reviewedMatch = /^review-group-(\d+)$/.exec(id);
  const imagePath = reviewedMatch ? `reviewed-events/group-${reviewedMatch[1]}.png`
    : (media?.image ? `discovery/${media.image}` : `discovery/${id}.png`);
  const savedImage = hasArtifact(value.job_id, imagePath);
  if (savedImage || !reviewedMatch) {
    const figure = node('figure', undefined, 'event-figure');
    const link = node('a');
    // The service draws a missing image from the preserved recording on first view.
    link.href = savedImage ? mediaUrl(imagePath)
      : `/api/jobs/${value.job_id}/events/${encodeURIComponent(id)}/image`;
    link.target = '_blank'; link.rel = 'noopener noreferrer';
    const image = node('img');
    image.alt = `Spectrogram crop with the measured ridge for ${id}`;
    if (savedImage) { image.loading = 'lazy'; image.src = link.href; }
    else { image.dataset.src = link.href; drawnImages.observe(image); }
    image.addEventListener('error', () => {
      figure.replaceChildren(node('p', 'The spectrogram crop could not be drawn. The measured ridge above is complete.', 'help'));
    });
    link.append(image);
    link.addEventListener('click', click => {
      if (click.ctrlKey || click.metaKey || click.shiftKey || click.altKey) return;
      click.preventDefault();
      openLightbox(link.href, image.alt);
    });
    const caption = node('figcaption', undefined, 'help');
    const plot = media?.plot;
    caption.append(document.createTextNode(plot
      ? `Spectrogram crop${plot.truncated ? ' · centered excerpt' : ''} · ${(plot.end_s - plot.start_s).toFixed(1)} s · ${plot.window_s} s window · ${plot.hop_s} s hop${plot.columns ? ` · ${plot.columns} columns` : ''}. Click image for full resolution.`
      : 'Spectrogram crop with measured ridge. Click image for full resolution. '));
    if (!plot) {
      const open = node('a', 'Open full size');
      open.href = link.href; open.target = '_blank'; open.rel = 'noopener noreferrer';
      caption.append(open);
    }
    figure.append(link, caption);
    card.append(figure);
  }
  const audio = media?.audio || null;
  const rawPath = audio?.raw ? `discovery/${audio.raw}` : `discovery/${id}-audio.wav`;
  if (hasArtifact(value.job_id, rawPath)) {
    const box = node('div', undefined, 'event-audio');
    const bounds = audio
      ? `${formatEventSeconds(audio.start_s)}–${formatEventSeconds(audio.end_s)} s${audio.truncated ? ' · centered excerpt' : ''}`
      : 'event excerpt';
    box.append(node('span', `Raw audio · ${bounds}`, 'help'));
    const raw = document.createElement('audio');
    raw.controls = true; raw.preload = 'none';
    raw.src = mediaUrl(rawPath);
    raw.setAttribute('aria-label', `Raw recording excerpt for ${id}`);
    box.append(raw);
    const bandPath = audio?.band_limited ? `discovery/${audio.band_limited}` : null;
    if (bandPath && hasArtifact(value.job_id, bandPath)) {
      box.append(node('span', 'Band-limited excerpt · illustrative, not used for detection or scoring', 'help'));
      const band = document.createElement('audio');
      band.controls = true; band.preload = 'none';
      band.src = mediaUrl(bandPath);
      band.setAttribute('aria-label', `Band-limited recording excerpt for ${id}`);
      box.append(band);
    }
    card.append(box);
  } else if (!reviewedMatch) {
    const box = node('div', undefined, 'event-audio');
    box.append(node('span', 'Listening excerpts are generated on demand from the preserved recording.', 'help'));
    const button = node('button', 'Generate audio excerpts', 'secondary');
    button.type = 'button';
    button.addEventListener('click', async () => {
      const previous = button.textContent;
      button.disabled = true; button.textContent = 'Generating…';
      try {
        await api(`/api/jobs/${value.job_id}/events/${encodeURIComponent(id)}/audio`, {
          method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}',
        });
        mediaJob = null;
        await refreshEvidence(value.job_id, renderedJob, true);
      } catch (error) {
        showError(`Could not generate audio for ${id}: ${error.message}`);
        button.disabled = false; button.textContent = previous;
      }
    });
    box.append(button);
    card.append(box);
  } else {
    card.append(node('p', 'The reviewed event image and ridge CSV are saved in the job artifacts.', 'help'));
  }
  const csvPath = reviewedMatch ? `reviewed-events/group-${reviewedMatch[1]}.csv`
    : (media?.ridge_csv ? `discovery/${media.ridge_csv}` : `discovery/${id}.csv`);
  if (hasArtifact(value.job_id, csvPath)) {
    const line = node('p', undefined, 'event-link');
    const link = node('a', 'Measured ridge CSV');
    link.href = mediaUrl(csvPath); link.download = '';
    line.append(link); card.append(line);
  }
  const quality = Object.entries(event.quality || {});
  if (quality.length) {
    const details = node('details');
    details.append(node('summary', 'Measured ridge & quality'));
    const list = node('ul');
    for (const [key, number] of quality) {
      list.append(node('li', `${key.replaceAll('_', ' ')}: ${formatQuality(number)}`));
    }
    details.append(list); card.append(details);
  }
  if (media?.errors?.length) {
    const details = node('details');
    details.append(node('summary', 'Media generation notes'));
    const list = node('ul');
    for (const error of media.errors) list.append(node('li', error));
    details.append(list); card.append(details);
  }
  if (!GROUP_REVIEW_MODE) card.append(reviewControl(event, value.job_id));
  return card;
}

let eventsSignature = '';

function renderEvents(value, force = false) {
  if (!value) return;
  const activeCard = focusedEventCard();
  const activeEventId = activeCard?.dataset.eventId;
  const signature = `${value.job_id}|${value.events?.length || 0}|${Object.keys(reviews.labels || {}).sort().map(id => `${id}:${reviews.labels[id].label}:${reviews.labels[id].note || ''}`).join(',')}|${Object.keys(groupReviews.groups || {}).sort().map(id => `${id}:${groupReviews.groups[id].real_curve}:${groupReviews.groups[id].target}`).join(',')}|${JSON.stringify(groupMerges.merges || [])}|${JSON.stringify(manualLines.lines || {})}|${artifactJob}|${artifactPaths.size}|${mediaJob}|${mediaIndex ? Object.keys(mediaIndex.events || {}).length : 0}|${mediaIndex ? Object.keys(mediaIndex.groups || {}).length : 0}|${mediaIndex?.version ?? ''}|${hideFalsePositives}|${hideFlaggedShapes}|${groupSort}`;
  if (!force && signature === eventsSignature) return;
  eventsSignature = signature;
  const container = $('events');
  container.replaceChildren();
  const wrapper = $('measured-evidence');
  if (wrapper) wrapper.hidden = !value.events?.length;
  if (!value.events?.length) {
    const summary = $('measured-summary');
    if (summary) summary.textContent = 'Measured curve evidence';
    return;
  }
  const groups = eventGroups(value);
  const groupEntries = orderedGroups(groups, value.job_id);
  const all = value.events;
  if (groupsInitializedForJob !== value.job_id) {
    groupsInitializedForJob = value.job_id;
    collapsedGroups = all.length > 30 ? new Set(groups.keys()) : new Set();
  }
  const allCollapsed = [...groups.keys()].every(groupId => collapsedGroups.has(groupId));
  const flaggedCount = all.filter(event => ridgeShape(event).warning).length;
  const groupCounts = {good: 0, bad: 0, unreviewed: 0, targets: 0};
  for (const [groupId] of groups) {
    const state = groupReviewFor(groupId, value);
    groupCounts[state.real_curve] += 1;
    if (state.target) groupCounts.targets += 1;
  }
  const summary = $('measured-summary');
  if (summary) summary.textContent = `Measured curve evidence · ${countLabel(groups.size, 'group')} · ${countLabel(all.length, 'ridge')} · ${groupCounts.good} good · ${groupCounts.bad} bad · ${groupCounts.targets} target${groupCounts.targets === 1 ? '' : 's'}`;
  const header = node('div', undefined, 'section-row event-section-head');
  const title = node('div');
  title.append(node('h3', `${countLabel(groups.size, 'group')} · ${countLabel(all.length, 'ridge')} · ${countLabel(flaggedCount, 'shape flag')}`));
  title.append(node('p', `${groupCounts.good} good · ${groupCounts.bad} bad · ${groupCounts.targets} target${groupCounts.targets === 1 ? '' : 's'}.`, 'help'));
  if (allCollapsed && all.length > 30 && groups.size > 1) {
    title.append(node('p', 'Large recording: groups start collapsed. Use Expand all groups.', 'help'));
  }
  header.append(title);
  const actions = node('div', undefined, 'event-actions');
  const sortLabel = node('label', 'Group order ', 'inline-control');
  const sortSelect = node('select', undefined, 'group-sort');
  sortSelect.setAttribute('aria-label', 'Group order');
  for (const [value, text] of Object.entries(GROUP_SORTS)) {
    const option = node('option', text); option.value = value; sortSelect.append(option);
  }
  sortSelect.value = groupSort;
  sortSelect.addEventListener('change', () => {
    groupSort = sortSelect.value;
    try { localStorage.setItem('dopplergeist-group-sort', groupSort); } catch (_) { /* optional */ }
    renderEvents(renderedJob, true);
    renderOverview(renderedJob, true);
  });
  sortLabel.append(sortSelect);
  actions.append(sortLabel);
  const exportLink = node('a', 'Download review summary', 'review-export-link');
  exportLink.href = `/api/jobs/${value.job_id}/review-export`;
  exportLink.download = '';
  exportLink.title = 'Download event metadata, review labels, group evidence and media paths as JSON. Add ?format=csv for CSV.';
  actions.append(exportLink);
  const exportCsv = node('a', 'CSV', 'review-export-link');
  exportCsv.href = `/api/jobs/${value.job_id}/review-export?format=csv`;
  exportCsv.download = '';
  exportCsv.setAttribute('aria-label', 'Download review summary as CSV');
  actions.append(exportCsv);
  const filterLabel = node('label', undefined, 'inline-control');
  const filter = document.createElement('input');
  filter.type = 'checkbox'; filter.checked = hideFalsePositives;
  filter.addEventListener('change', () => {
    hideFalsePositives = filter.checked;
    try { localStorage.setItem('dopplergeist-hide-false', hideFalsePositives ? '1' : '0'); } catch (_) { /* optional */ }
    renderEvents(renderedJob, true);
    renderOverview(renderedJob, true);
  });
  filterLabel.append(filter, document.createTextNode(' Hide bad groups'));
  actions.append(filterLabel);
  const flaggedLabel = node('label', undefined, 'inline-control');
  flaggedLabel.title = 'Gaps or non-monotonic direction are review flags, not proof of a false positive.';
  const flaggedFilter = document.createElement('input');
  flaggedFilter.type = 'checkbox'; flaggedFilter.checked = hideFlaggedShapes;
  flaggedFilter.addEventListener('change', () => {
    hideFlaggedShapes = flaggedFilter.checked;
    try { localStorage.setItem('dopplergeist-hide-flagged', hideFlaggedShapes ? '1' : '0'); } catch (_) { /* optional */ }
    renderEvents(renderedJob, true);
  });
  flaggedLabel.append(flaggedFilter, document.createTextNode(' Hide flagged shapes'));
  actions.append(flaggedLabel);
  const collapseButton = node('button', allCollapsed ? 'Expand all groups' : 'Collapse all groups', 'secondary');
  collapseButton.type = 'button';
  collapseButton.addEventListener('click', () => {
    if (allCollapsed) collapsedGroups.clear();
    else for (const groupId of groups.keys()) collapsedGroups.add(groupId);
    renderEvents(renderedJob, true);
  });
  actions.append(collapseButton);
  header.append(actions); container.append(header);
  if (artifactJob === value.job_id && !hasArtifact(value.job_id, 'discovery/event-media.json')) {
    const reviewedEvents = value.events.some(event => /^review-group-\d+$/.test(event.event_id));
    container.append(node('p', reviewedEvents
      ? 'Reviewed event images and ridge CSVs are saved under reviewed-events/.'
      : 'This job has no per-curve media index; the measured ridge chart and data are still available. Re-run the analysis to add media.', 'help'));
  }
  const renderedCards = new Map();
  for (const [groupId, group] of groupEntries) {
    const groupState = groupReviewFor(groupId, value);
    if (hideFalsePositives && groupState.real_curve === 'bad') continue;
    const section = node('section', undefined, 'event-group');
    const groupHead = node('div', undefined, 'event-group-head');
    const groupTitle = node('div');
    const start = Math.min(...group.map(event => event.start_s));
    const end = Math.max(...group.map(event => event.end_s));
    const low = Math.min(...group.map(event => event.band_hz[0]));
    const high = Math.max(...group.map(event => event.band_hz[1]));
    const heading = node('div', undefined, 'group-heading');
    const swatch = node('span', '', 'overview-group-swatch');
    swatch.style.background = groupColor(groupId, value);
    const headingText = node('h4', `${groupShortLabel(value, groupId)} · ${groupId}`);
    headingText.title = groupId;
    heading.append(swatch, headingText);
    groupTitle.append(heading);
    groupTitle.append(node('span', `${groupStateLabel(groupState.real_curve)}${groupState.target ? ' · target' : ''}`, `badge ${groupState.real_curve}`));
    const groupFlagged = group.filter(event => ridgeShape(event).warning).length;
    groupTitle.append(node('span', `${group.length} ridge${group.length === 1 ? '' : 's'} · ${formatEventSeconds(start)}–${formatEventSeconds(end)} s · ${Math.round(low)}–${Math.round(high)} Hz${groupFlagged ? ` · ${groupFlagged} flagged` : ''}`, 'help'));
    for (const warning of groupEvidenceWarnings(groupQualityFor(groupId, value.job_id))) {
      groupTitle.append(node('span', warning.label, 'badge warning'));
    }
    const collapsed = collapsedGroups.has(groupId);
    const toggle = node('button', collapsed ? '▸' : '▾', 'group-toggle');
    toggle.type = 'button';
    toggle.setAttribute('aria-expanded', String(!collapsed));
    toggle.setAttribute('aria-label', `${collapsed ? 'Expand' : 'Collapse'} group ${groupId}`);
    toggle.title = collapsed ? 'Expand group' : 'Collapse group';
    toggle.addEventListener('click', () => {
      if (collapsed) collapsedGroups.delete(groupId);
      else collapsedGroups.add(groupId);
      renderEvents(renderedJob, true);
    });
    const groupMain = node('div', undefined, 'event-group-main');
    groupMain.append(toggle, groupTitle);
    const tools = node('div', undefined, 'group-tools');
    if (mediaJob === value.job_id && mediaIndex) {
      tools.append(groupEvidenceDetails(groupId, value.job_id));
    }
    if (tools.children.length) groupHead.append(groupMain, tools);
    else groupHead.append(groupMain);
    section.append(groupHead);
    if (!collapsed) {
      const groupMedia = groupMediaFor(groupId, value.job_id);
      const groupImagePath = groupMedia?.image ? `discovery/${groupMedia.image}` : null;
      if (groupImagePath && hasArtifact(value.job_id, groupImagePath)) {
        const version = artifactVersion(value.job_id, groupImagePath)
          ?? (mediaJob === value.job_id ? mediaIndex?.version : null);
        const source = `${artifactUrl(value.job_id, groupImagePath)}${version ? `?v=${encodeURIComponent(version)}` : ''}`;
        const figure = node('figure', undefined, 'group-figure');
        const link = node('a');
        link.href = source; link.target = '_blank'; link.rel = 'noopener noreferrer';
        const image = node('img');
        image.src = source;
        image.alt = `Compounded measured curves for group ${groupId}`;
        image.loading = 'lazy';
        link.append(image);
        link.addEventListener('click', click => {
          if (click.ctrlKey || click.metaKey || click.shiftKey || click.altKey) return;
          click.preventDefault();
          openLightbox(link.href, image.alt);
        });
        figure.append(link, node('figcaption', `Compounded group curves · ${group.length} ridge${group.length === 1 ? '' : 's'}${groupFlagged ? ` · ${groupFlagged} flagged` : ''}${groupMedia?.plot?.scale === 'log' ? ' · log frequency' : ''}. Click image for full resolution.`, 'help'));
        section.append(figure);
      } else {
        const chart = groupChart(group, groupId);
        if (chart) {
          const figure = node('figure', undefined, 'group-figure');
          figure.append(chart, node('figcaption', `Compounded group curves · ${group.length} ridge${group.length === 1 ? '' : 's'} (inline fallback; group image not available).`, 'help'));
          section.append(figure);
        }
      }
      const visible = group.filter(event => {
        if (hideFlaggedShapes && ridgeShape(event).warning) return false;
        return true;
      });
      if (!visible.length) {
        section.append(node('p', 'All curves in this group are hidden by the current filters.', 'help'));
      } else {
        const grid = node('div', undefined, 'event-grid');
        for (const event of visible) {
          const card = eventCard(value, event);
          renderedCards.set(event.event_id, card);
          grid.append(card);
        }
        section.append(grid);
      }
    }
    container.append(section);
  }
  if (activeEventId) {
    const card = renderedCards.get(activeEventId);
    if (card) card.focus({preventScroll: true});
  }
}

async function readGuidance(value) {
  const id = value.job_id;
  try {
    const advice = await api(`/api/jobs/${id}/guidance`);
    if (id !== activeJob || renderedJob !== value || advice.status !== value.status || advice.reason_code !== (value.reason_code || null)) return;
    if (!advice.items?.length) return;
    const panel = $('guidance');
    panel.replaceChildren(node('h3', 'Next steps'));
    panel.append(node('p', 'These suggestions are not ranked. Their benefit has not been measured.', 'help'));
    for (const item of advice.items) {
      const card = node('div', undefined, 'candidate');
      card.append(node('p', item.observation), node('p', item.suggestion));
      const detail = node('details'); detail.append(node('summary', 'Evidence behind this suggestion'));
      const list = node('ul');
      for (const reference of item.evidence || []) {
        const li = node('li');
        const [artifact] = reference.split('#');
        // Only link the two local artifacts emitted by the guidance producer.
        if (artifact === 'result.json' || artifact === 'decision.json') {
          const link = node('a', reference);
          link.href = `/api/jobs/${id}/artifacts/${artifact}`; link.download = '';
          li.append(link);
        } else li.textContent = reference;
        list.append(li);
      }
      detail.append(list); card.append(detail); panel.append(card);
    }
    panel.hidden = false;
    const wrapper = $('guidance-details');
    if (wrapper) wrapper.hidden = false;
  } catch (_) {
    if (id !== activeJob || renderedJob !== value) return;
    $('guidance').replaceChildren(node('p', 'Next steps could not be read. The saved result and artifacts remain available.', 'help'));
    $('guidance').hidden = false;
    $('guidance-details').hidden = false;
  }
}
async function poll(id) {
  clearTimeout(timer);
  try {
    // Curves are the largest part of the answer, so ask for them again only when they changed.
    const known = renderedJob?.job_id === id && renderedJob.events ? renderedJob : null;
    const value = await api(`/api/jobs/${id}${known?.events_version ? `?known_events=${known.events_version}` : ''}`);
    if (known && value.events_version === known.events_version) value.events ??= known.events;
    if (id !== activeJob) return;
    if (connectionLost) showError();
    connectionLost = false;
    render(value);
    if (terminal.has(value.status)) {
      await Promise.all([refreshEvidence(id, value, true), readGuidance(value)]);
    } else {
      if (value.events?.length) void refreshEvidence(id, value);
      timer = setTimeout(() => poll(id), 1000);
    }
  } catch (error) {
    if (id !== activeJob) return;
    connectionLost = true;
    showError(`Could not read this job: ${error.message}. The page tries again every few seconds.`);
    if (renderedJob?.job_id === id && !terminal.has(renderedJob.status)) { $('status').textContent = 'connection lost'; $('stage').textContent = ''; }
    if (!renderedJob || renderedJob.job_id !== id) {
      setJobMode(false);
      $('job').hidden = true;
      $('empty').hidden = false;
    }
    timer = setTimeout(() => poll(id), 5000);
  }
}
function selectJob(id) {
  stopSearchAgain();
  activeJob = id;
  setJobMode(true);
  resetEvidence();
  eventsSignature = '';
  history.replaceState(null, '', `/?job=${encodeURIComponent(id)}`);
  poll(id);
}
for (const type of ['dragover', 'dragleave', 'drop']) {
  $('audio-drop').addEventListener(type, event => {
    event.preventDefault();
    $('audio-drop').classList.toggle('dragging', type === 'dragover');
    if (type !== 'drop' || !event.dataTransfer.files.length) return;
    $('audio').files = event.dataTransfer.files;
    $('audio').dispatchEvent(new Event('change'));
  });
}
const defaultFileLabel = $('file-label').textContent;
$('audio').addEventListener('change', () => {
  $('file-label').textContent = $('audio').files[0]?.name || defaultFileLabel;
});
// Keep the submitted UTC window separate from the local preview.
function localTimeText(start, end) {
  const from = new Date(`${start}Z`), to = new Date(`${end}Z`);
  if (Number.isNaN(from.getTime())) return '';
  const format = new Intl.DateTimeFormat([], {dateStyle: 'medium', timeStyle: 'long'});
  const range = () => typeof format.formatRange === 'function'
    ? format.formatRange(from, to) : `${format.format(from)} – ${format.format(to)}`;
  return `Your local time · ${to > from ? range() : format.format(from)}`;
}
function showLocalTime() { $('local-time').textContent = localTimeText($('start').value, $('end').value); }
for (const id of ['start', 'end']) $(id).addEventListener('input', showLocalTime);
$('upload-form').addEventListener('submit', async event => {
  event.preventDefault(); $('upload-error').textContent = '';
  const file = $('audio').files[0], source = searchAgainJob;
  if (!source && (!file || file.size <= 0 || file.size > maxBytes)) { $('upload-error').textContent = `Choose a nonempty recording up to ${(maxBytes / 1024 / 1024).toFixed(0)} MB.`; return; }
  const start = $('start').value, end = $('end').value;
  if (source && !start && renderedJob?.required_fields?.includes('time_window')) { uploadError('Enter the earliest recording start.', 'start'); return; }
  if (end && !start) { uploadError('Enter the earliest recording start as well.', 'start'); return; }
  // The service refuses this too, but only after the upload. Both allow for a clock that is an hour off.
  if (Date.parse(`${start}Z`) > Date.now() + 3600000) { uploadError('The recording start is in the future. Check the date, and enter the time in UTC.', 'start'); return; }
  if (start && end && end < start) { uploadError('The latest start must be at or after the earliest start.', 'end'); return; }
  let bounds;
  try { bounds = readSearchBounds(); }
  catch (error) { uploadError(error.message, 'bbox-w'); return; }
  const profile = selectedProfile();
  const request = {schema_version: 1, search: {coverage: profile.coverage, bounds_wsen: bounds}};
  if (countrySelectionSupported) request.search.country = profile.country;
  if (start) {
    request.time_window = {start_utc: start + 'Z', end_utc: (end || start) + 'Z', source: 'user'};
    if ($('time-source').value.trim()) request.time_window.source_detail = $('time-source').value.trim();
  }
  if (source) {
    delete request.schema_version;
    // An omitted time would keep the saved one.
    request.time_window ??= null;
    $('submit').disabled = true;
    try {
      const value = await api(`/api/jobs/${source}/search`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(request)});
      selectJob(value.job_id); render(value);
    } catch (error) { uploadError(`Could not start the search: ${error.message}`); }
    finally { $('submit').disabled = false; }
    return;
  }
  // JSON escapes preserve Unicode notes in the ASCII-only HTTP metadata header.
  const requestMetadata = JSON.stringify(request).replace(/[^\x20-\x7e]/g, character => '\\u' + character.charCodeAt(0).toString(16).padStart(4, '0'));
  $('submit').disabled = true;
  try {
    const value = await api('/api/jobs', {method: 'POST', headers: {'Content-Type': 'application/octet-stream', 'X-Dopplergeist-Request': requestMetadata, 'X-Filename': encodeURIComponent(file.name)}, body: file});
    render(value); selectJob(value.job_id);
  } catch (error) { uploadError(`Could not upload the recording: ${error.message}`); }
  finally { $('submit').disabled = false; }
});
$('cancel').addEventListener('click', async () => {
  try { const value = await api(`/api/jobs/${activeJob}/cancel`, {method: 'POST'}); render(value); await refreshEvidence(activeJob, value, true); }
  catch (error) { showError(error.message); }
});
$('resume').addEventListener('click', async () => {
  try { const value = await api(`/api/jobs/${activeJob}/resume`, {method: 'POST'}); render(value); poll(activeJob); }
  catch (error) { showError(error.message); }
});
$('delete').addEventListener('click', async () => {
  if (!window.confirm('Delete this job with its recording, results and reviews? This cannot be undone.')) return;
  const job = activeJob;
  try { await api(`/api/jobs/${job}`, {method: 'DELETE'}); if (activeJob === job) leaveJob(); await renderRecent(); }
  catch (error) { showError(error.message); }
});
api('/api/capabilities').then(value => {
  setCountryProfiles(value.countries, value.default_country);
  maxBytes = value.max_upload_bytes;
  $('limits').textContent = `Up to ${(maxBytes / 1024 / 1024).toFixed(0)} MB per file. Time limit: ${value.max_runtime_s >= 7200 ? `${+(value.max_runtime_s / 3600).toFixed(1)} hours` : `${(value.max_runtime_s / 60).toFixed(0)} minutes`} per analysis.`;
  if (value.provider_configured === false) {
    $('data-setup').textContent = 'This service has no flight data, so it can measure curves but not search. Restart it with --online to download public flight data, or give it an offline configuration. Each day of flights takes about 5 GB of disk space, and its first search can take an hour.';
    $('data-setup').hidden = false;
  } else if (value.online_enabled) {
    $('data-setup').textContent = 'A search downloads public flight and terrain data. Each day of flights takes about 5 GB of disk space, and its first search can take an hour.';
    $('data-setup').hidden = false;
  }
}).catch(error => {
  setCountryProfiles(undefined);
  $('upload-error').textContent = `Could not read service settings: ${error.message}. Only CONUS is available.`;
});
const lightbox = $('lightbox');
if (lightbox) {
  $('lightbox-close').addEventListener('click', () => lightbox.close());
  lightbox.addEventListener('click', click => {
    if (click.target === lightbox) lightbox.close();
  });
}
const focusDialog = $('group-focus');
if (focusDialog) {
  $('group-focus-close').addEventListener('click', () => focusDialog.close());
  $('group-focus-prev').addEventListener('click', () => focusStep(-1));
  $('group-focus-next').addEventListener('click', () => focusStep(1));
  focusDialog.addEventListener('click', click => {
    if (click.target === focusDialog) focusDialog.close();
  });
  focusDialog.addEventListener('close', () => {
    focusGroupId = null; focusGeometry = null;
    if (selectedGroup) drawOverview(renderedJob);
  });
  focusDialog.addEventListener('keydown', key => {
    if (key.altKey || key.ctrlKey || key.metaKey || key.shiftKey || editableTarget(key.target)) return;
    if (key.key === 'ArrowLeft' || key.key === 'k') {
      key.preventDefault();
      focusStep(-1);
    } else if (key.key === 'ArrowRight' || key.key === 'j') {
      key.preventDefault();
      focusStep(1);
    } else if (focusGroupId && ['g', 'b', 't'].includes(key.key)) {
      key.preventDefault();
      const state = groupReviewFor(focusGroupId);
      if (key.key === 't') void saveGroupReview(focusGroupId, 'good', !state.target);
      else void saveGroupReview(focusGroupId, key.key === 'g' ? 'good' : 'bad', key.key === 'g' && state.target);
    }
  });
  $('group-focus-curve').addEventListener('change', event => {
    if (!focusGroupId) return;
    saveGroupReview(focusGroupId, event.target.value,
      event.target.value === 'good' ? $('group-focus-target').checked : false);
  });
  $('group-focus-target').addEventListener('change', event => {
    if (!focusGroupId) return;
    saveGroupReview(focusGroupId, 'good', event.target.checked);
  });
  $('group-focus-unmerge').addEventListener('click', () => {
    if (focusGroupId) void unmergeGroup(focusGroupId);
  });
  $('manual-auto').addEventListener('click', autoManualLine);
  $('manual-reset').addEventListener('click', event => resetManualLine(event.currentTarget));
  $('manual-use').addEventListener('click', event => useManualLine(event.currentTarget));
  for (const id of ['manual-f0', 'manual-speed', 'manual-slant', 'manual-cpa']) {
    $(id).addEventListener('input', updateManualFromSlider);
  }
}
$('new-analysis').addEventListener('click', leaveJob);
$('older-jobs').addEventListener('click', async () => {
  recentLimit = MOST_JOBS;
  await renderRecent();
  // The button is gone now, so continue at the first of the older jobs.
  $('recent').querySelectorAll('a')[RECENT_JOBS]?.focus();
});
$('search-again').addEventListener('click', () => startSearchAgain(activeJob));
$('search-again-cancel').addEventListener('click', () => { stopSearchAgain(); window.scrollTo({top: 0}); });
$('overview-full-band').addEventListener('change', event => {
  overviewFullBand = event.target.checked;
  if (!renderedJob) return;
  renderOverview(renderedJob, true);
  if (selectedGroup) focusGroupInOverview(selectedGroup);
});
let overviewResizeTimer = null;
window.addEventListener('resize', () => {
  clearTimeout(overviewResizeTimer);
  overviewResizeTimer = setTimeout(() => {
    if (!renderedJob) return;
    renderOverview(renderedJob, true);
    if (selectedGroup) focusGroupInOverview(selectedGroup);
  }, 150);
});
renderRecent();
const savedJob = new URLSearchParams(location.search).get('job');
if (savedJob && /^[0-9a-f]{32}$/.test(savedJob)) selectJob(savedJob);

function validateSearchBounds(bounds) {
  if (bounds.length !== 4 || bounds.some(value => !Number.isFinite(value))) {
    throw new Error('Enter all four search coordinates as finite numbers.');
  }
  const [w, s, e, n] = bounds;
  if (w >= e || s >= n) {
    throw new Error('West must be less than east and south less than north. Antimeridian crossing is unsupported.');
  }
  const profile = selectedProfile();
  const [west, south, east, north] = profile.bounds_wsen;
  if (w < west || s < south || e > east || n > north) {
    throw new Error(`Choose an area within ${profile.name}: west ${west}°, south ${south}°, east ${east}°, north ${north}°.`);
  }
  return bounds;
}

function readSearchBounds() {
  const values = BOUND_INPUTS.map(id => $(id).value.trim());
  if (values.some(value => value === '')) throw new Error('Enter all four search coordinates.');
  return validateSearchBounds(values.map(Number));
}

function boundsMessage(message = '') {
  $('bounds-error').textContent = message;
  $('bounds-error').hidden = !message;
}

function initMap() {
  let map, rectangle, preview, drawOrigin, panStart, fitWhenShown = false;
  let selectedBounds = selectedProfile().bounds_wsen.slice();

  function setBounds(bounds, fit = false, updateInputs = true) {
    selectedBounds = validateSearchBounds(bounds.slice());
    if (updateInputs) BOUND_INPUTS.forEach((id, index) => { $(id).value = String(selectedBounds[index]); });
    if (map) {
      const [w, s, e, n] = selectedBounds;
      const corners = [[s, w], [n, e]];
      if (rectangle) rectangle.setBounds(corners);
      else rectangle = L.rectangle(corners, {
        color: '#baf078', weight: 2, fillColor: '#baf078', fillOpacity: 0.18, interactive: false
      }).addTo(map);
      // An animated move would compete with the one from setMaxBounds. A hidden map has
      // no size, so fit it again when it is shown.
      if (fit) map.fitBounds(corners, {padding: [20, 20], animate: false});
      if (fit) fitWhenShown = !map.getSize().x;
    }
    boundsMessage();
  }

  function refreshCountry(reset = true) {
    const profile = selectedProfile();
    const [w, s, e, n] = profile.bounds_wsen;
    BOUND_INPUTS.forEach((id, index) => {
      $(id).min = String(index % 2 === 0 ? w : s);
      $(id).max = String(index % 2 === 0 ? e : n);
    });
    $('country-help').textContent = `Choose the full ${profile.name} area or a smaller rectangle.`
      + (profile.country === 'DE' ? ' Only locations within Germany are searched; nearby aircraft across its borders remain eligible.' : '');
    if (profile.country === 'DE') {
      const source = node('a', '© BKG 2026'); source.href = 'https://www.bkg.bund.de';
      const license = node('a', 'dl-de/by-2-0'); license.href = 'https://www.govdata.de/dl-de/by-2-0';
      for (const link of [source, license]) { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
      $('country-help').append(' Boundary data: ', source, ', ', license, '.');
    }
    if (map) {
      const dx = Math.max(1, (e - w) * 0.1), dy = Math.max(1, (n - s) * 0.15);
      map.setMaxBounds([[Math.max(-90, s - dy), Math.max(-180, w - dx)],
        [Math.min(90, n + dy), Math.min(180, e + dx)]]);
    }
    if (reset) {
      panStart = null;
      clearDrawing();
      setBounds(profile.bounds_wsen, true);
    }
  }
  areaControl = {refreshCountry, setBounds, invalidateSize: () => {
    map?.invalidateSize({animate: false});
    if (fitWhenShown && map?.getSize().x) setBounds(selectedBounds, true, false);
  }};
  $('country').addEventListener('change', () => refreshCountry(true));
  BOUND_INPUTS.forEach(id => {
    // The box follows every keystroke. The map moves only when a value is complete.
    for (const type of ['input', 'change']) $(id).addEventListener(type, () => {
      try { setBounds(readSearchBounds(), type === 'change', false); }
      catch (error) { boundsMessage(error.message); }
    });
  });
  $('reset-bounds').addEventListener('click', () => setBounds(selectedProfile().bounds_wsen, true));
  refreshCountry(true);

  if (typeof L === 'undefined') {
    $('map-container').hidden = true;
    $('map-status').textContent = 'The map could not load. Enter search coordinates below.';
    return;
  }
  map = L.map('map', {maxBoundsViscosity: 1});
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 18, noWrap: true,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
  }).on('tileerror', () => {
    $('map-status').textContent = 'Map tiles are unavailable. Coordinates and the selection rectangle still work.';
  }).addTo(map);
  map.dragging.disable(); // Left-drag draws; right-drag or Shift-drag pans.
  refreshCountry(true);

  const container = map.getContainer();
  container.addEventListener('contextmenu', event => event.preventDefault());
  container.addEventListener('mousedown', event => {
    if (event.button === 2 || (event.button === 0 && event.shiftKey)) {
      panStart = {x: event.clientX, y: event.clientY};
      container.style.cursor = 'grabbing';
      event.preventDefault();
      event.stopPropagation();
    }
  });
  window.addEventListener('mousemove', event => {
    if (!panStart) return;
    map.panBy([panStart.x - event.clientX, panStart.y - event.clientY], {animate: false});
    panStart = {x: event.clientX, y: event.clientY};
  });

  function clearDrawing() {
    if (preview) map.removeLayer(preview);
    preview = null;
    drawOrigin = null;
  }
  window.addEventListener('mouseup', () => {
    panStart = null;
    container.style.cursor = '';
    // Releasing outside the map cancels an unfinished selection.
    clearDrawing();
  });
  window.addEventListener('blur', () => {
    panStart = null;
    container.style.cursor = '';
    clearDrawing();
  });

  map.on('mousedown', event => {
    if (event.originalEvent.button !== 0 || event.originalEvent.shiftKey) return;
    drawOrigin = event.latlng;
    preview = L.rectangle([drawOrigin, drawOrigin], {
      color: '#baf078', weight: 2, dashArray: '4, 4', fillOpacity: 0.25, interactive: false
    }).addTo(map);
  });
  map.on('mousemove', event => {
    if (preview && drawOrigin) preview.setBounds([drawOrigin, event.latlng]);
  });
  map.on('mouseup', event => {
    if (!drawOrigin || !preview) return;
    const origin = drawOrigin;
    clearDrawing();
    if (origin.equals(event.latlng)) return;
    const bounds = [Math.min(origin.lng, event.latlng.lng), Math.min(origin.lat, event.latlng.lat),
      Math.max(origin.lng, event.latlng.lng), Math.max(origin.lat, event.latlng.lat)]
      .map(value => Number(value.toFixed(6)));
    try { setBounds(bounds); }
    catch (error) { boundsMessage('Search area was not changed. ' + error.message); }
  });
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initMap);
else initMap();
