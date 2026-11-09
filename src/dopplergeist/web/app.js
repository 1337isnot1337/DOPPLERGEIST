'use strict';
const $ = id => document.getElementById(id);
const terminal = new Set(['needs_input', 'succeeded', 'inconclusive', 'failed', 'cancelled']);
let activeJob = null, renderedJob = null, timer = null, maxBytes = 100 * 1024 * 1024;
let artifactJob = null, artifactPaths = new Set(), artifactMeta = new Map(), mediaJob = null, mediaIndex = null;
let reviews = {schema_version: 1, labels: {}}, groupReviews = {schema_version: 1, groups: {}}, evidenceKey = '';
let hideFalsePositives = false, hideFlaggedShapes = false, reanalysisPending = false;
let collapsedGroups = new Set(), groupsInitializedForJob = null;
let selectedGroup = null, overviewJob = null, overviewMeta = null;
const GROUP_REVIEW_MODE = true;
let groupSort = 'time', sourceReview = null, keyboardHelpVisible = false;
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
  selectedGroup = null; overviewJob = null; overviewMeta = null;
  evidenceKey = '';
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
  $('coverage').replaceChildren();
  const card = node('div', undefined, 'candidate');
  card.append(node('strong', 'Search & data coverage'));
  if (!coverage) {
    card.append(node('p', 'Search and data coverage are not established.'));
    $('coverage').append(card);
    return;
  }
  const area = coverage.requested_area;
  if (area) {
    const profile = countryProfiles.find(item => (!area.country || item.country === area.country)
      && (!area.coverage || item.coverage === area.coverage));
    const name = profile?.name || ({US: CONUS_PROFILE.name, DE: 'Germany'})[area.country]
      || ({conus: CONUS_PROFILE.name, germany: 'Germany'})[area.coverage] || area.country || area.coverage || 'unspecified';
    const bounds = area.bounds_wsen;
    const full = bounds && profile && bounds.every((value, index) => value === profile.bounds_wsen[index]);
    const label = bounds && !full
      ? `Requested ${name} bounds (west, south, east, north): ${bounds.map(value => typeof value === 'number' ? value.toFixed(6) : value).join(', ')}`
      : `Requested area: ${name}`;
    card.append(node('p', label));
  }
  if (status === 'queued' || status === 'running') {
    card.append(node('p', status === 'queued'
      ? 'Search queued · data coverage will be assessed after processing starts.'
      : 'Search in progress · final data coverage will be reported when processing finishes.'));
  } else {
    card.append(node('p', `Search ${coverage.search_complete ? 'complete' : 'incomplete'} · Data ${coverage.data_status}`));
    for (const limitation of coverage.limitations || []) card.append(node('p', limitation));
    if (coverage.missing_data?.length) card.append(node('p', `Missing: ${coverage.missing_data.join('; ')}`));
  }
  $('coverage').append(card);
}
async function api(path, options) {
  const response = await fetch(path, options);
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || `Request failed (${response.status})`);
  return value;
}
function remember(id) {
  try {
    const recent = JSON.parse(localStorage.getItem('dopplergeist-jobs') || '[]');
    localStorage.setItem('dopplergeist-jobs', JSON.stringify([id, ...recent.filter(x => x !== id)].slice(0, 8)));
    renderRecent();
  } catch (_) { /* Private browser storage may be disabled. */ }
}
function renderRecent() {
  try {
    const ids = JSON.parse(localStorage.getItem('dopplergeist-jobs') || '[]');
    $('recent').replaceChildren();
    for (const id of ids) {
      if (!/^[0-9a-f]{32}$/.test(id)) continue;
      const li = node('li'); const a = node('a', id.slice(0, 12)); a.href = `/?job=${id}`;
      li.append(a); $('recent').append(li);
    }
    $('recent-panel').hidden = !$('recent').children.length;
  } catch (_) { /* Optional recent-job links. */ }
}
function renderArtifacts(id, items, status) {
  artifactJob = id; artifactPaths = new Set(items.map(item => item.path));
  artifactMeta = new Map(items.map(item => [item.path, item]));
  $('resume').hidden = !['cancelled', 'failed', 'inconclusive'].includes(status)
    || !artifactPaths.has('resume.json');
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
    const [reviewValue, artifactValue, groupValue] = await Promise.all([
      api(`/api/jobs/${id}/reviews`),
      api(`/api/jobs/${id}/artifacts`),
      api(`/api/jobs/${id}/group-reviews`).catch(() => ({schema_version: 1, groups: {}})),
    ]);
    if (id !== activeJob) return;
    reviews = reviewValue;
    groupReviews = groupValue;
    renderArtifacts(id, artifactValue.artifacts, value.status);
    await loadMediaIndex(id);
    await loadOverview(id);
    if (id !== activeJob) return;
    renderOverview(value);
    renderEvents(value);
  } catch (error) {
    evidenceKey = '';
    if (id === activeJob) $('connection').textContent = `Could not read curve evidence: ${error.message}`;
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

function formatDuration(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const h = Math.floor(total / 3600), m = Math.floor((total % 3600) / 60), s = total % 60;
  if (h) return `${h} h ${m} min`;
  if (m) return `${m} min ${s} s`;
  return `${s} s`;
}

function stageLabel(value) {
  if (terminal.has(value.status)) return value.stage || '';
  if (value.status === 'queued') return 'Waiting in queue';
  const index = STAGES.findIndex(([name]) => name === value.stage);
  const label = index < 0 ? (value.stage || '').replaceAll('_', ' ')
    : `Step ${index + 1}/${STAGES.length}: ${STAGES[index][1]}`;
  const elapsed = Number.isFinite(value.elapsed_seconds) ? ` � ${formatDuration(value.elapsed_seconds)} elapsed` : '';
  return `${label}${elapsed}`;
}

function render(value) {
  renderedJob = value;
  $('empty').hidden = true; $('job').hidden = false;
  $('job-id').textContent = `JOB ${value.job_id}`;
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
  $('resume').hidden = true;
  const staleAge = Number.isFinite(value.progress_age_seconds)
    ? ` Last progress update was ${formatDuration(value.progress_age_seconds)} ago; the worker may have stopped.` : '';
  $('message').textContent = value.progress_stale
    ? `${value.message || 'The saved percentage is stale and hidden.'}${staleAge}`
    : (value.message || 'Analysis is running. You can return to this job using its saved link.');
  $('required').hidden = !value.required_fields?.length;
  $('required').textContent = value.required_fields?.length ? `Required input: ${value.required_fields.join(', ')}. Add the evidence to a new analysis; this run is preserved.` : '';
  $('guidance').replaceChildren(); $('guidance').hidden = true;
  renderCoverage(value.coverage, value.status);
  $('candidates').replaceChildren();
  if (value.candidates?.length) {
    $('candidates').append(node('h3', value.status === 'succeeded' ? 'Supported location & alternatives' : 'Location hypotheses · result remains inconclusive'));
    let additional = null;
    value.candidates.forEach((candidate, i) => {
      const card = node('div', undefined, 'candidate');
      card.append(node('strong', `${i + 1}. ${candidate.lat.toFixed(6)}, ${candidate.lon.toFixed(6)}`));
      if (candidate.uncertainty) {
        const u = candidate.uncertainty;
        card.append(node('p', `${u.kind === 'calibrated' ? 'Calibrated uncertainty' : 'Sensitivity radius'}: ${u.radius_m.toFixed(0)} m · ${u.method.replaceAll('_', ' ')}`));
        if (u.coverage_probability !== undefined) card.append(node('p', `Calibrated coverage: ${(100 * u.coverage_probability).toFixed(0)}% · ${u.calibration_reference}`));
      } else card.append(node('p', 'Location uncertainty was not established.'));
      card.append(node('p', `Score ${candidate.score.toPrecision(5)} (${candidate.score_kind.replaceAll('_', ' ')}); not a probability.`));
      card.append(node('p', `Flights: ${candidate.flight_ids.join(', ')} · Recording start: ${candidate.recording_start_utc}`));
      const map = node('a', 'View coordinate on OpenStreetMap');
      map.href = `https://www.openstreetmap.org/?mlat=${candidate.lat}&mlon=${candidate.lon}#map=14/${candidate.lat}/${candidate.lon}`;
      map.target = '_blank'; map.rel = 'noopener noreferrer'; card.append(map);
      if (Number.isFinite(candidate.lat) && Number.isFinite(candidate.lon)) {
        card.append(coordinateCopyControl(candidate.lat, candidate.lon));
      }
      if (i < 5) $('candidates').append(card);
      else {
        if (!additional) { additional = node('details'); additional.append(node('summary', `${value.candidates.length - 5} additional hypotheses`)); $('candidates').append(additional); }
        additional.append(card);
      }
    });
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
    assist.textContent = `Reviewed curve groups${source}: ${groups} good group${groups === 1 ? '' : 's'} re-measured and searched, ${targets} target${targets === 1 ? '' : 's'}. This is a user-assisted result.`;
    assist.hidden = false;
  } else {
    assist.textContent = ''; assist.hidden = true;
  }
  $('keyboard-help').hidden = GROUP_REVIEW_MODE;
  void loadSourceReview(value);
  renderEvents(value);
  renderOverview(value);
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
    rows.push(['Flagged ridges', formatQuality(quality.flagged_ridges)]);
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

function groupFlaggedCount(group, quality) {
  if (Number.isFinite(quality?.flagged_ridges)) return quality.flagged_ridges;
  return group.filter(event => ridgeShape(event).warning).length;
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
  '#ffffff', '#7cff9b', '#00ffb3', '#ff5c8a', '#b6ff00', '#00b3ff', '#ffb000'];
const svgElement = tag => document.createElementNS('http://www.w3.org/2000/svg', tag);

function groupIdentityEntries(value) {
  const groups = eventGroups(value);
  return [...groups.entries()]
    .map(([groupId, group], order) => ({groupId, group, order, start: groupStartTime(group)}))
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
  const index = groupIdentityEntries(value).findIndex(entry => entry.groupId === groupId);
  return index < 0 ? 'G?' : `G${index + 1}`;
}

function groupStateLabel(state) {
  return state === 'good' ? 'Good' : state === 'bad' ? 'Bad' : 'Unreviewed';
}

function groupColor(groupId, value = renderedJob) {
  const state = groupReviewFor(groupId, value);
  if (state.real_curve === 'bad') return '#69747a';
  const index = groupIdentityEntries(value).findIndex(entry => entry.groupId === groupId);
  return index < 0 ? GROUP_COLORS[0] : GROUP_COLORS[index % GROUP_COLORS.length];
}

function overviewFreqY(meta, frequency) {
  const [low, high] = meta.frequency_hz;
  const fraction = meta.scale === 'log'
    ? Math.log(Math.max(frequency, low) / low) / Math.log(high / low)
    : (frequency - low) / (high - low);
  return meta.height - Math.min(1, Math.max(0, fraction)) * meta.height;
}

function sizeOverview(meta) {
  const wrap = $('overview-image-wrap');
  if (!wrap || !meta) return 420;
  const displayHeight = Math.min(460, Math.max(300, Math.round(window.innerHeight * 0.5)));
  const width = Math.round(meta.width * displayHeight / meta.height);
  wrap.style.width = `${width}px`;
  wrap.style.height = `${displayHeight}px`;
  wrap.dataset.displayHeight = String(displayHeight);
  const yAxis = $('overview-y-axis');
  if (yAxis) yAxis.style.height = `${displayHeight}px`;
  return displayHeight;
}

function renderOverviewAxes(meta, displayHeight) {
  const yAxis = $('overview-y-axis');
  if (yAxis) {
    yAxis.replaceChildren();
    const [low, high] = meta.frequency_hz;
    const ticks = [40, 100, 200, 500, 1000, 2000, 4000, 8000]
      .filter(frequency => frequency >= low && frequency <= high);
    for (const frequency of ticks) {
      const label = node('span', `${frequency}`);
      label.style.top = `${overviewFreqY(meta, frequency) * displayHeight / meta.height}px`;
      yAxis.append(label);
    }
  }
  const xAxis = $('overview-x-axis');
  if (xAxis) {
    xAxis.replaceChildren();
    const duration = meta.end_s - meta.start_s;
    const step = duration > 1800 ? 600 : 300;
    for (let time = 0; time <= duration + 1e-6; time += step) {
      const minutes = Math.floor(time / 60);
      const seconds = Math.round(time % 60);
      const label = node('span', `${minutes}:${String(seconds).padStart(2, '0')}`);
      label.style.left = `${100 * time / duration}%`;
      xAxis.append(label);
    }
  }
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
  for (const entry of entries) {
    const first = entry.group.find(event => (event.ridge || []).length);
    if (!first) continue;
    const point = first.ridge[0];
    const label = svgElement('text');
    label.setAttribute('x', (point.time_s - meta.start_s) / (meta.end_s - meta.start_s) * meta.width + 4);
    label.setAttribute('y', overviewFreqY(meta, point.frequency_hz) - 5);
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
    return;
  }
  section.hidden = false;
  const scroll = $('overview-scroll');
  const left = scroll?.scrollLeft || 0;
  const image = $('overview-image');
  const meta = overviewJob === value.job_id ? overviewMeta : null;
  if (meta) {
    const displayHeight = sizeOverview(meta);
    renderOverviewAxes(meta, displayHeight);
    const version = artifactVersion(value.job_id, 'discovery/overview.png');
    image.src = `${artifactUrl(value.job_id, 'discovery/overview.png')}${version ? `?v=${encodeURIComponent(version)}` : ''}`;
    image.alt = `Full-recording spectrogram from ${meta.start_s.toFixed(0)} to ${meta.end_s.toFixed(0)} seconds`;
    drawOverview(value);
    $('overview-status').textContent = `0–${(meta.end_s / 60).toFixed(0)} min · ${meta.frequency_hz[0]}–${meta.frequency_hz[1]} Hz (${meta.scale}) · ${groupIdentityEntries(value).length} groups`;
  } else {
    image.removeAttribute('src');
    $('overview-svg').replaceChildren();
    $('overview-status').textContent = hasArtifact(value.job_id, 'discovery/overview.json')
      ? 'Loading full spectrogram…'
      : 'Full spectrogram not generated for this job; the group review and detailed curves below are still available.';
  }
  renderGroupReview(value);
  if (scroll && !force) scroll.scrollLeft = left;
}

function renderGroupReview(value) {
  const container = $('group-review');
  if (!container) return;
  container.replaceChildren();
  const entries = groupIdentityEntries(value);
  if (!entries.length) return;
  const counts = {good: 0, bad: 0, unreviewed: 0, targets: 0};
  for (const entry of entries) {
    const state = groupReviewFor(entry.groupId, value);
    counts[state.real_curve] += 1;
    if (state.target) counts.targets += 1;
  }
  const head = node('div', undefined, 'overview-review-head');
  const title = node('div');
  title.append(node('h3', 'Curve groups'));
  title.append(node('p', `${entries.length} groups · ${counts.good} good · ${counts.bad} bad · ${counts.targets} targets. Good groups are re-measured and searched; targets identify the moments you care about.`, 'overview-review-summary'));
  const action = node('div');
  const analyze = node('button', `Analyze good groups${counts.good ? ` (${counts.good})` : ''}`, 'secondary');
  analyze.id = 'overview-analyze';
  analyze.type = 'button';
  analyze.disabled = counts.good === 0 || reanalysisPending;
  analyze.addEventListener('click', () => startGroupReanalysis(counts.good, analyze));
  action.append(analyze);
  head.append(title, action);
  container.append(head);
  for (const entry of entries) {
    const state = groupReviewFor(entry.groupId, value);
    const row = node('div', undefined, `overview-group-row${state.real_curve === 'bad' ? ' bad' : ''}${entry.groupId === selectedGroup ? ' selected' : ''}`);
    row.dataset.groupId = entry.groupId;
    row.title = entry.groupId;
    row.addEventListener('click', () => {
      selectedGroup = selectedGroup === entry.groupId ? null : entry.groupId;
      renderOverview(renderedJob, true);
    });
    const swatch = node('span', '', 'overview-group-swatch');
    swatch.style.background = groupColor(entry.groupId, value);
    const name = node('div');
    name.append(node('span', groupShortLabel(value, entry.groupId), 'overview-group-name'));
    name.append(node('span', ` · ${groupStateLabel(state.real_curve)}${state.target ? ' · target' : ''}`, 'overview-group-meta'));
    const end = Math.max(...entry.group.map(event => event.end_s));
    const low = Math.min(...entry.group.map(event => event.band_hz[0]));
    const high = Math.max(...entry.group.map(event => event.band_hz[1]));
    const meta = node('div', `${formatEventSeconds(entry.start)}–${formatEventSeconds(end)} s · ${Math.round(low)}–${Math.round(high)} Hz · ${entry.group.length} ridges`, 'overview-group-meta');
    const controls = node('div', '', 'overview-group-controls');
    const select = document.createElement('select');
    select.setAttribute('aria-label', `Real curve for ${groupShortLabel(value, entry.groupId)}`);
    for (const [optionValue, optionLabel] of [['good', 'Good'], ['bad', 'Bad'], ['unreviewed', 'Unreviewed']]) {
      const option = node('option', optionLabel);
      option.value = optionValue;
      select.append(option);
    }
    select.value = state.real_curve;
    const targetLabel = node('label');
    const target = document.createElement('input');
    target.type = 'checkbox';
    target.checked = !!state.target;
    target.disabled = state.real_curve !== 'good';
    targetLabel.append(target, document.createTextNode(' Target'));
    const commit = () => {
      const realCurve = select.value;
      const wanted = target.checked && realCurve === 'good';
      saveGroupReview(entry.groupId, realCurve, wanted);
    };
    select.addEventListener('change', () => {
      target.disabled = select.value !== 'good';
      if (select.value !== 'good') target.checked = false;
      commit();
    });
    target.addEventListener('change', commit);
    select.addEventListener('click', event => event.stopPropagation());
    target.addEventListener('click', event => event.stopPropagation());
    controls.append(select, targetLabel);
    row.append(swatch, name, meta, controls);
    row.hidden = hideFalsePositives && state.real_curve === 'bad';
    container.append(row);
  }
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
  } catch (error) {
    $('connection').textContent = `Could not save group review: ${error.message}`;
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
    $('connection').textContent = `Could not start group analysis: ${error.message}`;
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
  const segments = []; let current = [];
  const plotGap = ridgeGapInfo(event).threshold;
  for (const point of ridge) {
    if (current.length && point.time_s - current[current.length - 1].time_s > plotGap) {
      segments.push(current); current = [];
    }
    current.push(point);
  }
  if (current.length) segments.push(current);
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

function groupChart(events, groupId) {
  const curves = events
    .filter(event => Array.isArray(event.ridge) && event.ridge.length >= 2)
    .map(event => ({event, points: event.ridge}));
  if (!curves.length) return null;
  const width = 900, height = 260, left = 45, right = 12, top = 16, bottom = 28;
  const times = curves.flatMap(({points}) => points.map(point => point.time_s));
  const frequencies = curves.flatMap(({points}) => points.map(point => point.frequency_hz));
  let t0 = Math.min(...times), t1 = Math.max(...times);
  let f0 = Math.min(...frequencies), f1 = Math.max(...frequencies);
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
    $('connection').textContent = `Could not save review labels: ${error.message}`;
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

document.addEventListener('keydown', event => {
  if (GROUP_REVIEW_MODE) return;
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
  if (editableTarget(event.target)) return;
  if ($('lightbox')?.open) return;
  if (!activeJob) return;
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
    $('connection').textContent = `Could not start re-analysis: ${error.message}`;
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
  if (hasArtifact(value.job_id, imagePath)) {
    const figure = node('figure', undefined, 'event-figure');
    const link = node('a');
    link.href = mediaUrl(imagePath);
    link.target = '_blank'; link.rel = 'noopener noreferrer';
    const image = node('img');
    image.src = link.href;
    image.alt = `Spectrogram crop with the measured ridge for ${id}`;
    image.loading = 'lazy';
    link.append(image);
    link.addEventListener('click', click => {
      if (click.ctrlKey || click.metaKey || click.shiftKey || click.altKey) return;
      click.preventDefault();
      openLightbox(link.href, image.alt);
    });
    const caption = node('figcaption', undefined, 'help');
    const plot = media?.plot;
    caption.append(document.createTextNode(plot
      ? `Spectrogram crop · ${(plot.end_s - plot.start_s).toFixed(1)} s · ${plot.window_s} s window · ${plot.hop_s} s hop${plot.columns ? ` · ${plot.columns} columns` : ''}. Click image for full resolution.`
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
        $('connection').textContent = `Could not generate audio for ${id}: ${error.message}`;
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
  const signature = `${value.job_id}|${value.events?.length || 0}|${Object.keys(reviews.labels || {}).sort().map(id => `${id}:${reviews.labels[id].label}:${reviews.labels[id].note || ''}`).join(',')}|${Object.keys(groupReviews.groups || {}).sort().map(id => `${id}:${groupReviews.groups[id].real_curve}:${groupReviews.groups[id].target}`).join(',')}|${artifactJob}|${artifactPaths.size}|${mediaJob}|${mediaIndex ? Object.keys(mediaIndex.events || {}).length : 0}|${mediaIndex ? Object.keys(mediaIndex.groups || {}).length : 0}|${mediaIndex?.version ?? ''}|${hideFalsePositives}|${hideFlaggedShapes}|${groupSort}`;
  if (!force && signature === eventsSignature) return;
  eventsSignature = signature;
  const container = $('events');
  container.replaceChildren();
  if (!value.events?.length) return;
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
  const header = node('div', undefined, 'section-row event-section-head');
  const title = node('div');
  title.append(node('h3', `${groups.size} curve groups · ${all.length} ridge records`));
  title.append(node('p', `${groupCounts.good} good · ${groupCounts.bad} bad · ${groupCounts.targets} targets · ${flaggedCount} shape/gap warnings. Review the groups above; the detailed ridges remain evidence.`, 'help'));
  if (allCollapsed && all.length > 30) {
    title.append(node('p', 'Large recording: groups start collapsed. Expand a group with its chevron, or use Expand all groups.', 'help'));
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
    container.append(node('p', 'This job has no per-curve media index; it was analyzed before images and audio excerpts were generated. The measured ridge chart and data are still available. Re-run the analysis to add media.', 'help'));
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
  } catch (_) {
    if (id !== activeJob || renderedJob !== value) return;
    $('guidance').replaceChildren(node('p', 'Next steps could not be read. The saved result and artifacts remain available.', 'help'));
    $('guidance').hidden = false;
  }
}
async function poll(id) {
  clearTimeout(timer);
  try {
    const value = await api(`/api/jobs/${id}`);
    if (id !== activeJob) return;
    $('connection').textContent = ''; render(value);
    if (terminal.has(value.status)) {
      await Promise.all([refreshEvidence(id, value, true), readGuidance(value)]);
    } else {
      if (value.events?.length) void refreshEvidence(id, value);
      timer = setTimeout(() => poll(id), 1000);
    }
  } catch (error) {
    if (id !== activeJob) return;
    $('connection').textContent = `Could not read this job: ${error.message}. Start the service with the same jobs directory to reconnect.`;
    timer = setTimeout(() => poll(id), 5000);
  }
}
function selectJob(id) {
  activeJob = id;
  resetEvidence();
  eventsSignature = '';
  history.replaceState(null, '', `/?job=${encodeURIComponent(id)}`);
  remember(id); poll(id);
}
const defaultFileLabel = $('file-label').textContent;
$('audio').addEventListener('change', () => {
  $('file-label').textContent = $('audio').files[0]?.name || defaultFileLabel;
});
$('upload-form').addEventListener('submit', async event => {
  event.preventDefault(); $('upload-error').textContent = '';
  const file = $('audio').files[0];
  if (!file || file.size <= 0 || file.size > maxBytes) { $('upload-error').textContent = `Choose a nonempty recording up to ${(maxBytes / 1024 / 1024).toFixed(0)} MB.`; return; }
  const start = $('start').value, end = $('end').value;
  if (end && !start) { $('upload-error').textContent = 'Enter the earliest recording start as well.'; return; }
  if (start && end && end < start) { $('upload-error').textContent = 'The latest start must be at or after the earliest start.'; return; }
  let bounds;
  try { bounds = readSearchBounds(); }
  catch (error) { $('upload-error').textContent = error.message; return; }
  const profile = selectedProfile();
  const request = {schema_version: 1, search: {coverage: profile.coverage, bounds_wsen: bounds}};
  if (countrySelectionSupported) request.search.country = profile.country;
  if (start) {
    request.time_window = {start_utc: start + 'Z', end_utc: (end || start) + 'Z', source: 'user'};
    if ($('time-source').value.trim()) request.time_window.source_detail = $('time-source').value.trim();
  }
  // JSON escapes preserve Unicode notes in the ASCII-only HTTP metadata header.
  const requestMetadata = JSON.stringify(request).replace(/[^\x20-\x7e]/g, character => '\\u' + character.charCodeAt(0).toString(16).padStart(4, '0'));
  $('submit').disabled = true;
  try {
    const value = await api('/api/jobs', {method: 'POST', headers: {'Content-Type': 'application/octet-stream', 'X-Dopplergeist-Request': requestMetadata, 'X-Filename': 'input.' + (file.name.split('.').pop() || 'mp3').replace(/[^a-z0-9]/gi, '')}, body: file});
    render(value); selectJob(value.job_id);
  } catch (error) { $('upload-error').textContent = error.message; }
  finally { $('submit').disabled = false; }
});
$('cancel').addEventListener('click', async () => {
  try { const value = await api(`/api/jobs/${activeJob}/cancel`, {method: 'POST'}); render(value); await refreshEvidence(activeJob, value, true); }
  catch (error) { $('connection').textContent = error.message; }
});
$('resume').addEventListener('click', async () => {
  try { const value = await api(`/api/jobs/${activeJob}/resume`, {method: 'POST'}); render(value); poll(activeJob); }
  catch (error) { $('connection').textContent = error.message; }
});
api('/api/capabilities').then(value => {
  setCountryProfiles(value.countries, value.default_country);
  maxBytes = value.max_upload_bytes;
  $('limits').textContent = `Up to ${(maxBytes / 1024 / 1024).toFixed(0)} MB per file. Analysis budget: ${(value.max_runtime_s / 60).toFixed(0)} minutes per job.`;
  if (value.provider_configured === false) {
    $('data-setup').textContent = 'Historical flight data is not configured. Restart the service with --online to download public data, or provide an offline configuration. Downloads and indexes can require tens of gigabytes or more and hours.';
    $('data-setup').hidden = false;
  } else if (value.online_enabled) {
    $('data-setup').textContent = 'Public flight and terrain data may be downloaded to the local cache. Archives and indexes can require tens of gigabytes or more and hours.';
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
  let map, rectangle, preview, drawOrigin, panStart;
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
      if (fit) map.fitBounds(corners, {padding: [20, 20]});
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
  areaControl = {refreshCountry};
  $('country').addEventListener('change', () => refreshCountry(true));
  BOUND_INPUTS.forEach(id => {
    $(id).addEventListener('input', () => {
      try { setBounds(readSearchBounds(), false, false); }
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
