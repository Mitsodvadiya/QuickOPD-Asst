/* QuickOPD clinical presentation. All extracted strings enter the DOM as text. */
(function (root) {
  'use strict';
  const sections = [
    ['presentation', 'Presentation'], ['symptoms', 'Symptoms'], ['examination', 'Examination'],
    ['assessment', 'Documented assessment'], ['investigations', 'Investigations'],
    ['treatment', 'Treatment and prescriptions'], ['changes', 'Changes'], ['follow_up', 'Follow-up']
  ];
  const statusLabels = {
    queued: 'Queued', processing: 'Reading source PDF', validating: 'Validating evidence',
    needs_review: 'Needs clinical review', approved: 'Clinically reviewed', failed: 'Processing failed',
    stale: 'Source document changed', identity_conflict: 'Identity conflict'
  };
  const array = value => Array.isArray(value) ? value : [];
  const text = value => value == null || value === '' ? 'Not documented' : String(value);
  function el(tag, className, value) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (value !== undefined) node.textContent = text(value);
    return node;
  }
  function add(parent, child) { parent.appendChild(child); return child; }
  function dateLabel(value) {
    if (!value) return 'Date not documented';
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
    return match ? `${match[3]} ${['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][Number(match[2])-1]} ${match[1]}` : text(value);
  }
  function evidence(parent, source, context) {
    if (!source || !source.source_file || !Number.isInteger(source.source_page)) return;
    const a = el('a', 'clinical-evidence', `${source.source_file} · p. ${source.source_page}`);
    a.href = `/api/source/files/${encodeURIComponent(context.fileId || source.source_file)}/pdf?registration=${encodeURIComponent(context.registration)}#page=${source.source_page}`;
    a.target = '_blank'; a.rel = 'noopener noreferrer';
    a.title = source.source_excerpt ? `Source excerpt: ${source.source_excerpt}` : 'Open original PDF page';
    add(parent, a);
    return a;
  }
  function finding(parent, item, context) {
    const row = add(parent, el('div', 'clinical-finding'));
    add(row, el('span', '', item.text));
    if (item.date) add(row, el('small', 'clinical-muted', dateLabel(item.date)));
    evidence(row, item.source, context);
    return row;
  }
  function findingList(parent, items, context) {
    for (const item of array(items)) finding(parent, item, context);
  }
  function card(title) {
    const section = el('section', 'clinical-card');
    add(section, el('h3', '', title));
    return section;
  }
  function primaryDiagnosis(summary) { return array(summary.diagnoses)[0]?.text || null; }
  function latestDate(summary) {
    const dates = array(summary.events).map(e => e.event_date).filter(Boolean).sort();
    return dates.at(-1) || summary.record_period?.end || null;
  }
  function renderIdentity(container, summary, context) {
    const identity = summary.identity || {};
    const header = add(container, el('section', 'clinical-header'));
    const left = add(header, el('div'));
    add(left, el('div', 'clinical-eyebrow', 'PATIENT CLINICAL MEMORY'));
    add(left, el('h2', '', identity.name || `Registration ${context.registration}`));
    const details = [identity.name ? `Reg. ${context.registration}` : null, identity.age, identity.sex]
      .filter(Boolean).join(' · ');
    if (details) add(left, el('p', 'clinical-muted', details));
    const right = add(header, el('div', 'clinical-header-meta'));
    add(right, el('span', 'clinical-state', statusLabels[context.status] || context.status));
    if (identity.status === 'matched_in_document') add(right, el('small', 'clinical-muted', 'Identifier matched in source by extraction; confirm clinically'));
    if (identity.status === 'unverified') add(right, el('small', 'clinical-review', 'Identity not verified in source'));
    if (primaryDiagnosis(summary)) add(header, el('div', 'clinical-headline', `Primary documented diagnosis: ${primaryDiagnosis(summary)}`));
    const period = summary.record_period || {};
    const facts = add(header, el('div', 'clinical-facts'));
    if (latestDate(summary)) add(facts, el('span', '', `Last documented event: ${dateLabel(latestDate(summary))}`));
    const consultations = array(summary.events).filter(event => /consultation|follow-up|opd/i.test(event.event_type || '') && event.event_date)
      .map(event => event.event_date).sort();
    if (consultations.length) add(facts, el('span', '', `Last documented consultation: ${dateLabel(consultations.at(-1))}`));
    if (period.start || period.end) add(facts, el('span', '', `Record period: ${dateLabel(period.start)} – ${dateLabel(period.end)}`));
    if (summary.completeness?.pages_reviewed != null && summary.completeness?.total_pages != null)
      add(facts, el('span', '', `Pages reviewed: ${summary.completeness.pages_reviewed}/${summary.completeness.total_pages}`));
    if (identity.source) evidence(facts, identity.source, context);
  }
  function renderSnapshot(parent, summary, context) {
    const wrap = add(parent, card('Quick clinical snapshot'));
    wrap.classList.add('clinical-overview');
    findingList(wrap, summary.snapshot, context);
    if (array(summary.diagnoses).length) {
      add(wrap, el('h4', '', 'Documented diagnoses'));
      findingList(wrap, summary.diagnoses, context);
    }
    if (array(summary.problems).length) {
      add(wrap, el('h4', '', 'Active and historical problems'));
      findingList(wrap, summary.problems, context);
    }
    if (summary.latest_status) {
      add(wrap, el('h4', '', 'Latest documented status'));
      finding(wrap, summary.latest_status, context);
    }
  }
  function renderParameters(parent, summary, context) {
    const wrap = add(parent, card('Key clinical parameters'));
    const grid = add(wrap, el('div', 'clinical-parameters'));
    for (const p of array(summary.key_parameters)) {
      const item = add(grid, el('div', 'clinical-parameter'));
      add(item, el('small', 'clinical-muted', p.name));
      add(item, el('strong', '', `${p.value}${p.unit ? ' ' + p.unit : ''}`));
      if (p.measured_at) add(item, el('small', 'clinical-muted', dateLabel(p.measured_at)));
      evidence(item, p.source, context);
    }
  }
  function renderAlerts(parent, summary, context) {
    const wrap = add(parent, card('Doctor attention'));
    for (const alert of array(summary.alerts)) {
      const row = add(wrap, el('div', 'clinical-alert'));
      add(row, el('strong', '', alert.kind === 'source_reported' ? 'Source-reported finding' : 'AI review point'));
      add(row, el('span', '', alert.text));
      add(row, el('small', 'clinical-muted', `Review reason: ${alert.reason}${alert.date ? ' · ' + dateLabel(alert.date) : ''}`));
      evidence(row, alert.source, context);
    }
  }
  function eventSummary(event) {
    const lead = [...array(event.presentation), ...array(event.assessment), ...array(event.investigations)][0];
    return lead?.text || event.title || 'Documented clinical event';
  }
  function sortedEvents(events, latestFirst) {
    return array(events).map((event, index) => ({event, index})).sort((a, b) => {
      if (!a.event.event_date && !b.event.event_date) return a.index - b.index;
      if (!a.event.event_date) return 1;
      if (!b.event.event_date) return -1;
      return (latestFirst ? -1 : 1) * a.event.event_date.localeCompare(b.event.event_date) || a.index - b.index;
    }).map(item => item.event);
  }
  function renderTimeline(parent, summary, context) {
    const wrap = add(parent, card('Clinical timeline'));
    wrap.classList.add('clinical-wide');
    const toolbar = add(wrap, el('div', 'clinical-toolbar'));
    add(toolbar, el('span', 'clinical-muted', `${summary.events.length} documented event${summary.events.length === 1 ? '' : 's'}`));
    const order = add(toolbar, el('button', 'clinical-small-button', 'Latest first'));
    order.type = 'button'; order.setAttribute('aria-label', 'Change timeline order');
    const list = add(wrap, el('div', 'clinical-timeline'));
    let latestFirst = true;
    const draw = () => {
      list.replaceChildren();
      let undatedLabel = false;
      sortedEvents(summary.events, latestFirst).forEach((event, index) => {
        if (!event.event_date && !undatedLabel) {
          add(list, el('h4', 'clinical-undated', 'Date not documented or uncertain'));
          undatedLabel = true;
        }
        const details = add(list, el('details', 'clinical-event'));
        details.open = index === 0;
        const head = add(details, el('summary'));
        add(head, el('span', 'clinical-event-date', dateLabel(event.event_date)));
        add(head, el('strong', '', event.event_type || 'Documented event'));
        add(head, el('span', 'clinical-event-summary', eventSummary(event)));
        const body = add(details, el('div', 'clinical-event-body'));
        for (const [key, title] of sections) {
          if (!array(event[key]).length) continue;
          add(body, el('h4', '', title));
          findingList(body, event[key], context);
        }
      });
    };
    order.onclick = () => { latestFirst = !latestFirst; order.textContent = latestFirst ? 'Latest first' : 'Oldest first'; draw(); };
    draw();
  }
  const num = value => {
    const s = String(value ?? '').trim();
    return /^[-+]?(?:\d+(?:\.\d+)?|\.\d+)$/.test(s) ? Number(s) : null;
  };
  function computeTrends(investigations) {
    const groups = new Map();
    for (const item of array(investigations)) {
      const value = num(item.value);
      if (value === null || !Number.isFinite(value) || !item.measured_at) continue;
      const key = `${item.name.trim().toLowerCase()}\u0000${(item.unit || '').trim().toLowerCase()}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push({name: item.name, unit: item.unit || '', date: item.measured_at,
                            value, source: item.source});
    }
    return [...groups.values()].map(points => points.sort((a, b) => a.date.localeCompare(b.date)))
      .filter(points => points.length >= 2 && new Set(points.map(p => p.date)).size >= 2);
  }
  function renderInvestigations(parent, summary, context) {
    const wrap = add(parent, card('Investigations'));
    wrap.classList.add('clinical-wide');
    const categories = new Map();
    for (const item of array(summary.investigations)) {
      const name = item.category || 'Other investigations';
      if (!categories.has(name)) categories.set(name, []);
      categories.get(name).push(item);
    }
    for (const [category, items] of categories) {
      add(wrap, el('h4', '', category));
      const scroll = add(wrap, el('div', 'clinical-table-scroll'));
      const table = add(scroll, el('table', 'clinical-table'));
      const head = add(table, el('thead'));
      const tr = add(head, el('tr'));
      for (const label of ['Test', 'Result', 'Date', 'Reference / interpretation', 'Source']) add(tr, el('th', '', label));
      const body = add(table, el('tbody'));
      for (const item of items) {
        const row = add(body, el('tr'));
        add(row, el('td', '', item.name));
        add(row, el('td', '', `${item.value}${item.unit ? ' ' + item.unit : ''}`));
        add(row, el('td', '', dateLabel(item.measured_at)));
        const interpretation = add(row, el('td'));
        if (item.reference_range) add(interpretation, el('span', '', item.reference_range));
        if (item.interpretation) add(interpretation, el('span',
          /\b(high|low|elevated|abnormal|critical|reduced)\b/i.test(item.interpretation)
            ? 'clinical-interpretation' : 'clinical-muted',
          `Documented interpretation: ${item.interpretation}`));
        const src = add(row, el('td')); evidence(src, item.source, context);
      }
    }
  }
  function svgElement(tag, attributes) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, String(value));
    return node;
  }
  function renderTrends(parent, summary, context) {
    const wrap = add(parent, card('Investigation trends'));
    wrap.classList.add('clinical-wide');
    for (const points of computeTrends(summary.investigations)) {
      const series = add(wrap, el('div', 'clinical-trend'));
      add(series, el('h4', '', `${points[0].name}${points[0].unit ? ' (' + points[0].unit + ')' : ''}`));
      const dates = points.map(p => Date.parse(`${p.date}T00:00:00Z`));
      const values = points.map(p => p.value);
      const minX = Math.min(...dates), maxX = Math.max(...dates);
      const minY = Math.min(...values), maxY = Math.max(...values);
      const svg = add(series, svgElement('svg', {viewBox: '0 0 640 160', role: 'img',
        'aria-label': `${points[0].name} measurements from ${dateLabel(points[0].date)} to ${dateLabel(points.at(-1).date)}`}));
      add(svg, svgElement('line', {x1: 44, y1: 125, x2: 620, y2: 125, class: 'clinical-axis'}));
      add(svg, svgElement('line', {x1: 44, y1: 15, x2: 44, y2: 125, class: 'clinical-axis'}));
      points.forEach((p, i) => {
        const x = 44 + (dates[i] - minX) / (maxX - minX) * 576;
        const y = maxY === minY ? 70 : 115 - (p.value - minY) / (maxY - minY) * 90;
        const dot = add(svg, svgElement('circle', {cx: x, cy: y, r: 5, class: 'clinical-dot'}));
        add(dot, svgElement('title', {})).textContent = `${dateLabel(p.date)}: ${p.value} ${p.unit}`;
      });
      const table = add(series, el('div', 'clinical-trend-values'));
      for (const point of points) {
        const item = add(table, el('span', '', `${dateLabel(point.date)}: ${point.value} ${point.unit}`));
        evidence(item, point.source, context);
      }
    }
  }
  function renderImaging(parent, summary, context) {
    const wrap = add(parent, card('Radiology and imaging'));
    for (const item of array(summary.imaging)) {
      const detail = add(wrap, el('details', 'clinical-detail'));
      add(detail, el('summary', '', `${item.modality} · ${dateLabel(item.date)}`));
      findingList(detail, item.findings, context);
      if (item.impression) finding(detail, item.impression, context);
      evidence(detail, item.source, context);
    }
  }
  function renderSpecialty(parent, summary, context) {
    const wrap = add(parent, card('Endoscopy, histopathology and procedures'));
    for (const item of array(summary.specialty_findings)) {
      const detail = add(wrap, el('details', 'clinical-detail'));
      add(detail, el('summary', '', `${item.title} · ${dateLabel(item.date)}`));
      if (item.anatomical_location) add(detail, el('p', 'clinical-muted', item.anatomical_location));
      findingList(detail, item.findings, context);
      if (item.impression) finding(detail, item.impression, context);
      evidence(detail, item.source, context);
    }
  }
  function renderMedications(parent, summary, context) {
    const wrap = add(parent, card('Medication history'));
    wrap.classList.add('clinical-wide');
    add(wrap, el('p', 'clinical-muted', 'Latest documented prescription does not confirm current use.'));
    const scroll = add(wrap, el('div', 'clinical-table-scroll'));
    const table = add(scroll, el('table', 'clinical-table'));
    const head = add(table, el('thead'));
    const tr = add(head, el('tr'));
    for (const label of ['Medication', 'Strength / dose', 'Frequency / route', 'Date', 'Documented status', 'Source']) add(tr, el('th', '', label));
    const body = add(table, el('tbody'));
    const status = {latest_documented: 'Latest documented prescription', historical: 'Historical prescription',
      discontinued: 'Explicitly discontinued', uncertain: 'Details uncertain'};
    for (const med of summary.medications) {
      const row = add(body, el('tr'));
      add(row, el('td', '', med.name + (med.generic_name ? ` (${med.generic_name})` : '')));
      add(row, el('td', '', [med.strength, med.dose].filter(Boolean).join(' · ') || 'Not documented'));
      add(row, el('td', '', [med.frequency, med.route, med.duration].filter(Boolean).join(' · ') || 'Not documented'));
      add(row, el('td', '', dateLabel(med.prescription_date)));
      add(row, el('td', '', status[med.status] || 'Details uncertain'));
      const src = add(row, el('td')); evidence(src, med.source, context);
    }
  }
  function renderChanges(parent, summary, context) {
    const wrap = add(parent, card('Treatment evolution'));
    for (const item of array(summary.treatment_changes).sort((a,b) => (a.date || '').localeCompare(b.date || ''))) {
      const row = add(wrap, el('div', 'clinical-finding'));
      add(row, el('strong', '', `${dateLabel(item.date)} · ${item.change_type}`));
      add(row, el('span', '', item.description)); evidence(row, item.source, context);
    }
  }
  function renderFollowUp(parent, summary, context) {
    const wrap = add(parent, card('Documented follow-up plan'));
    findingList(wrap, summary.follow_up, context);
  }
  function renderUncertainty(parent, summary, context) {
    const wrap = add(parent, card('Clinical uncertainty and completeness'));
    const completeness = summary.completeness || {};
    add(wrap, el('p', 'clinical-muted', `Extraction completeness: ${completeness.status || 'unknown'}`));
    if (completeness.pages_reviewed != null && completeness.total_pages != null)
      add(wrap, el('p', 'clinical-muted', `Pages reviewed: ${completeness.pages_reviewed} of ${completeness.total_pages}`));
    if (array(completeness.unreadable_pages).length)
      add(wrap, el('p', 'clinical-review', `Unreadable pages: ${completeness.unreadable_pages.join(', ')}`));
    for (const note of array(summary.uncertainties)) {
      const row = add(wrap, el('div', 'clinical-finding', note.text)); evidence(row, note.source, context);
    }
    for (const note of array(completeness.notes)) add(wrap, el('p', 'clinical-muted', note));
  }
  const registry = [
    {id:'snapshot', contract:'snapshot, diagnoses, problems, latest_status', priority:10,
      visible:s => array(s.snapshot).length || array(s.diagnoses).length || array(s.problems).length || s.latest_status, render:renderSnapshot},
    {id:'alerts', contract:'alerts', priority:15, visible:s => array(s.alerts).length, render:renderAlerts},
    {id:'parameters', contract:'key_parameters', priority:20, visible:s => array(s.key_parameters).length, render:renderParameters},
    {id:'timeline', contract:'events', priority:30, visible:s => array(s.events).length, render:renderTimeline},
    {id:'investigations', contract:'investigations', priority:40, visible:s => array(s.investigations).length, render:renderInvestigations},
    {id:'trends', contract:'two comparable dated numerical investigations', priority:45,
      visible:s => computeTrends(s.investigations).length, render:renderTrends},
    {id:'imaging', contract:'imaging', priority:50, visible:s => array(s.imaging).length, render:renderImaging},
    {id:'specialty', contract:'specialty_findings', priority:55,
      visible:s => array(s.specialty_findings).length, render:renderSpecialty},
    {id:'medications', contract:'medications', priority:60, visible:s => array(s.medications).length, render:renderMedications},
    {id:'treatment', contract:'treatment_changes', priority:65,
      visible:s => array(s.treatment_changes).length, render:renderChanges},
    {id:'follow_up', contract:'follow_up', priority:70, visible:s => array(s.follow_up).length, render:renderFollowUp},
    {id:'uncertainty', contract:'uncertainties, completeness', priority:80,
      visible:s => array(s.uncertainties).length || s.completeness?.status === 'partial' ||
        array(s.completeness?.unreadable_pages).length, render:renderUncertainty}
  ].map(component => ({emptyHandling:'hide', sourceReferences:true, ...component}));
  function visibleComponents(summary) {
    return registry.filter(component => Boolean(component.visible(summary))).sort((a,b) => a.priority-b.priority);
  }
  function v1Label(key) { return key.replaceAll('_', ' ').replace(/\b\w/g, char => char.toUpperCase()); }
  const v1Present = value => value !== null && value !== undefined && value !== '' &&
    !(Array.isArray(value) && !value.length);
  function v1Sources(parent, item, context) {
    if (!item || typeof item !== 'object') return;
    const source = item.source && typeof item.source === 'object' ? item.source : item;
    const file = source.source_file || item.source_file || context.filename;
    const pages = [...new Set([...array(source.source_pages), source.source_page].filter(Number.isInteger))];
    if (!pages.length) return;
    const wrap = add(parent, el('span', 'clinical-v1-sources'));
    for (const page of pages) {
      if (file) evidence(wrap, {source_file:file, source_page:page}, context).textContent = `p. ${page}`;
      else add(wrap, el('span', 'clinical-muted', `p. ${page}`));
    }
  }
  function v1Card(parent, title, wide = false) {
    const section = add(parent, card(title));
    if (wide) section.classList.add('clinical-wide');
    return section;
  }
  function v1Detail(parent, value, context, label) {
    if (!v1Present(value)) return;
    if (Array.isArray(value)) {
      if (label) add(parent, el('h4', '', v1Label(label)));
      for (const item of value) v1Detail(parent, item, context);
    } else if (typeof value === 'object') {
      const row = add(parent, el('div', 'clinical-v1-detail'));
      if (label) add(row, el('strong', '', v1Label(label)));
      for (const [key, item] of Object.entries(value)) {
        if (['source','source_file','source_page','source_pages','source_excerpt'].includes(key) || !v1Present(item)) continue;
        v1Detail(row, item, context, key);
      }
      v1Sources(row, value, context);
    } else {
      const line = add(parent, el('div', 'clinical-v1-line'));
      if (label) add(line, el('strong', '', `${v1Label(label)}: `));
      add(line, el('span', '', typeof value === 'boolean' ? (value ? 'Yes' : 'No') : value));
    }
  }
  function v1List(parent, values) {
    const items = array(values).filter(v1Present);
    if (!items.length) return;
    const list = add(parent, el('ul', 'clinical-v1-list'));
    for (const value of items) add(list, el('li', '', typeof value === 'string' ? value : String(value)));
  }
  function v1Table(parent, headers, rows) {
    const scroll = add(parent, el('div', 'clinical-table-scroll'));
    const table = add(scroll, el('table', 'clinical-table clinical-v1-table'));
    const head = add(table, el('thead'));
    const tr = add(head, el('tr'));
    for (const label of headers) add(tr, el('th', '', label));
    const body = add(table, el('tbody'));
    for (const cells of rows) {
      const row = add(body, el('tr'));
      for (const cell of cells) {
        const td = add(row, el('td'));
        if (typeof cell === 'function') cell(td);
        else add(td, el('span', '', cell == null || cell === '' ? 'Not documented' : cell));
      }
    }
  }
  function v1IdentityHold(summary) {
    const verification = summary.patient?.identity_verification || {};
    const extraction = typeof summary.extraction_status === 'object' ? summary.extraction_status : {};
    return summary.identity?.status === 'conflict' || verification.safe_to_assign_to_requested_patient === false ||
      verification.filename_matches_document === false || extraction.identity_verified_for_requested_patient === false;
  }
  function v1Measurement(key, value) {
    const units = [['mg_dl','mg/dL'], ['g_dl','g/dL'], ['mmol_l','mmol/L'],
      ['iu_ml','IU/mL'], ['u_l','U/L'], ['per_ul','/µL'], ['fl','fL']];
    let field = key, unit = '';
    for (const [suffix, display] of units) if (field.endsWith('_' + suffix)) {
      field = field.slice(0, -suffix.length - 1); unit = display; break;
    }
    const acronym = {inr:'INR', ast:'AST', alt:'ALT', alp:'ALP', ggt:'GGT', afp:'AFP',
      wbc:'WBC', mcv:'MCV'};
    const label = field.split('_').map(word => acronym[word] || word[0].toUpperCase() + word.slice(1)).join(' ');
    return [label, `${value}${unit ? ' ' + unit : ''}`];
  }
  /* ---- Adaptive data helpers: any series of {date, value} becomes a chart ---- */
  const toNumber = value => {
    if (typeof value === 'number') return Number.isFinite(value) ? value : null;
    const match = /[-+]?\d[\d,]*\.?\d*/.exec(String(value ?? ''));
    if (!match) return null;
    const n = Number(match[0].replace(/,/g, ''));
    return Number.isFinite(n) ? n : null;
  };
  function collectTrends(summary) {
    const out = [];
    for (const trend of array(summary.investigation_trends)) {
      const points = array(trend.values).map(v => ({date: v.date, value: toNumber(v.value), source: v}))
        .filter(p => p.value !== null);
      if (points.length >= 2) out.push({name: trend.parameter || 'Parameter', unit: trend.unit || '', note: trend.trend, points, context: trend});
    }
    for (const points of computeTrends(summary.investigations))
      out.push({name: points[0].name, unit: points[0].unit, points: points.map(p => ({date: p.date, value: p.value, source: p.source})), context: null});
    for (const t of out) {
      const dated = t.points.every(p => /^\d{4}-\d{2}-\d{2}$/.test(p.date || ''));
      if (dated) t.points.sort((a, b) => a.date.localeCompare(b.date));
      t.dated = dated;
    }
    return out;
  }
  function niceTicks(min, max, count = 4) {
    if (min === max) { const pad = Math.abs(min) * .1 || 1; min -= pad; max += pad; }
    const raw = (max - min) / count, mag = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(v => v >= raw);
    const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step, ticks = [];
    for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Number(v.toFixed(6)));
    return ticks;
  }
  function lineChart(parent, trend) {
    const W = 960, H = 230, L = 70, R = 16, T = 14, B = 34;
    const svg = add(parent, svgElement('svg', {viewBox: `0 0 ${W} ${H}`, class: 'clinical-chart', role: 'img',
      'aria-label': `${trend.name} trend, ${trend.points.length} measurements`}));
    const ticks = niceTicks(Math.min(...trend.points.map(p => p.value)), Math.max(...trend.points.map(p => p.value)));
    const lo = ticks[0], hi = ticks.at(-1);
    const times = trend.dated ? trend.points.map(p => Date.parse(p.date + 'T00:00:00Z')) : trend.points.map((_, i) => i);
    const t0 = Math.min(...times), t1 = Math.max(...times);
    const x = i => L + (t1 === t0 ? (W - L - R) / 2 : (times[i] - t0) / (t1 - t0) * (W - L - R));
    const y = v => T + (hi - v) / (hi - lo || 1) * (H - T - B);
    for (const tick of ticks) {
      add(svg, svgElement('line', {x1: L, x2: W - R, y1: y(tick), y2: y(tick), class: 'clinical-grid'}));
      const label = add(svg, svgElement('text', {x: L - 8, y: y(tick) + 4, 'text-anchor': 'end', class: 'clinical-tick'}));
      label.textContent = `${tick}${trend.unit ? ' ' + trend.unit : ''}`;
    }
    add(svg, svgElement('path', {d: trend.points.map((p, i) => `${i ? 'L' : 'M'}${x(i)} ${y(p.value)}`).join(' '), class: 'clinical-line'}));
    trend.points.forEach((p, i) => {
      const dot = add(svg, svgElement('circle', {cx: x(i), cy: y(p.value), r: 4.5, class: 'clinical-dot'}));
      add(dot, svgElement('title', {})).textContent = `${dateLabel(p.date)}: ${p.value}${trend.unit ? ' ' + trend.unit : ''}`;
      const edge = i === 0 ? 'start' : i === trend.points.length - 1 ? 'end' : 'middle';
      if (trend.points.length <= 6 || i === 0 || i === trend.points.length - 1) {
        const label = add(svg, svgElement('text', {x: x(i), y: H - 10, 'text-anchor': edge, class: 'clinical-tick'}));
        label.textContent = p.date ? dateLabel(p.date).replace(/ \d{4}$/, '') : '#' + (i + 1);
      }
    });
  }
  function renderQuickOverview(container, summary, context) {
    const box = add(container, el('section', 'clinical-quick'));
    add(box, el('div', 'clinical-eyebrow', 'QUICK OVERVIEW'));
    if (v1Present(summary.clinical_snapshot)) add(box, el('p', 'clinical-quick-lead', summary.clinical_snapshot));
    const nameOf = x => typeof x === 'string' ? x : x?.name || x?.text || '';
    const dates = [...array(summary.scope?.followups_included).map(v => v.date),
      ...array(summary.clinical_timeline).map(e => e?.date)].filter(Boolean).sort();
    const meds = array(summary.medications).map(m => typeof m === 'string' ? {name: m} : m || {});
    const latestMeds = meds.filter(m => /latest documented/i.test(m.status || ''));
    const medList = (latestMeds.length ? latestMeds : meds).map(m => [m.name, m.dose].filter(Boolean).join(' ')).filter(Boolean);
    const next = array(summary.follow_up)[0];
    const facts = [
      ['Diagnosis', nameOf(array(summary.diagnoses)[0])],
      ['Last visit', dates.length ? dateLabel(dates.at(-1)) : ''],
      ['Latest prescription', medList.length ? medList.slice(0, 3).join(', ') + (medList.length > 3 ? ` +${medList.length - 3} more` : '') : ''],
      ['Next follow-up', next ? (typeof next === 'string' ? next : next.plan || next.description || next.text || '') : '']
    ].filter(([, v]) => v);
    if (facts.length) {
      const grid = add(box, el('div', 'clinical-quick-facts'));
      for (const [label, value] of facts) {
        const item = add(grid, el('div', 'clinical-quick-fact'));
        add(item, el('small', 'clinical-muted', label));
        add(item, el('strong', '', value));
      }
    }
    const trends = collectTrends(summary);
    if (trends.length) {
      const row = add(box, el('div', 'clinical-quick-trends'));
      for (const t of trends) {
        const first = t.points[0].value, last = t.points.at(-1).value;
        const arrow = last > first ? '↑' : last < first ? '↓' : '→';
        add(row, el('span', 'clinical-chip', `${t.name} ${first} ${arrow} ${last}${t.unit ? ' ' + t.unit : ''}`));
      }
    }
    const rank = {critical: 0, high: 1, moderate: 2, low: 3};
    const alerts = array(summary.doctor_attention).map(a => typeof a === 'string' ? {issue: a} : a || {})
      .sort((a, b) => (rank[a.priority] ?? 4) - (rank[b.priority] ?? 4)).slice(0, 3);
    if (alerts.length) {
      add(box, el('h4', 'clinical-quick-h', 'Needs your attention'));
      for (const alert of alerts) {
        const row = add(box, el('div', 'clinical-quick-alert clinical-prio-' + (alert.priority || 'none')));
        add(row, el('span', 'clinical-prio', alert.priority || 'review'));
        const text = add(row, el('div'));
        add(text, el('strong', '', alert.issue || alert.category || 'Review point'));
        if (alert.action) add(text, el('small', 'clinical-muted', alert.action));
        v1Sources(row, alert, context);
      }
    } else add(box, el('p', 'clinical-muted', 'No attention points were flagged in the extraction.'));
  }
  function renderScope(overview, summary, context) {
    const visits = array(summary.scope?.followups_included);
    if (!visits.length) return;
    const section = v1Card(overview, 'Based on the latest follow-up visits', true);
    section.classList.add('clinical-scope');
    for (const visit of visits) {
      const row = add(section, el('div', 'clinical-scope-visit'));
      add(row, el('strong', '', dateLabel(visit.date)));
      const reports = array(visit.linked_reports);
      add(row, el('span', 'clinical-muted', reports.length
        ? 'Reports: ' + reports.map(r => [r.name, r.date ? dateLabel(r.date) : null].filter(Boolean).join(' · ')).join('; ')
        : 'No linked reports found'));
      v1Sources(row, {source_pages: visit.prescription_pages}, context);
    }
    if (summary.scope?.older_history_excluded) add(section, el('small', 'clinical-muted', 'Older history was intentionally not summarised. Open the PDF for earlier records.'));
  }
  function renderOverviewExtras(overview, summary, context) {
    // Stat tiles
    const events = array(summary.clinical_timeline);
    const files = new Set(), collect = value => {
      if (!value || typeof value !== 'object') return;
      if (value.source_file) files.add(value.source_file);
      for (const child of Object.values(value)) if (child && typeof child === 'object') collect(child);
    };
    collect(summary);
    const reviewPoints = array(summary.doctor_attention).length + array(summary.uncertainties).length;
    const tiles = add(add(overview, el('section', 'clinical-card clinical-wide clinical-tiles-card')), el('div', 'clinical-tiles'));
    for (const [label, value] of [['Clinical records', events.length], ['Documents', files.size || (context.filename ? 1 : 0)], ['Review points', reviewPoints]]) {
      const tile = add(tiles, el('div', 'clinical-tile'));
      add(tile, el('small', 'clinical-muted', label));
      add(tile, el('strong', '', String(value)));
    }
    // Timeline preview (latest first, expandable)
    if (events.length) {
      const section = v1Card(overview, 'Clinical timeline', true);
      const sorted = [...events].map(e => typeof e === 'string' ? {event: e} : e || {})
        .sort((a, b) => (b.date || '').localeCompare(a.date || ''));
      sorted.slice(0, 4).forEach((event, index) => {
        const detail = add(section, el('details', 'clinical-v1-event clinical-preview-event'));
        detail.open = index === 0;
        const head = add(detail, el('summary'));
        add(head, el('time', '', dateLabel(event.date)));
        add(head, el('strong', '', event.event || event.title || 'Documented event'));
        const lead = array(event.findings)[0] || array(event.management)[0];
        if (lead) add(detail, el('p', 'clinical-v1-prose', typeof lead === 'string' ? lead : lead.text));
        v1List(detail, array(event.findings).slice(1));
        v1Sources(detail, event, context);
      });
      if (sorted.length > 4) add(section, el('small', 'clinical-muted', `${sorted.length - 4} earlier events in the Timeline tab`));
    }
    // Trend charts
    const trends = collectTrends(summary);
    if (trends.length) {
      const section = v1Card(overview, 'Investigation trends', true);
      for (const trend of trends) {
        const block = add(section, el('div', 'clinical-trend'));
        add(block, el('h4', '', `${trend.name}${trend.unit ? ' · ' + trend.unit : ''}${trend.note ? ' · ' + trend.note : ''}`));
        lineChart(block, trend);
        const sources = add(block, el('div', 'clinical-trend-values'));
        for (const p of trend.points) v1Sources(sources, p.source, context);
      }
    }
  }
  function renderOverviewMedications(overview, summary, context) {
    const meds = array(summary.medications).map(m => typeof m === 'string' ? {name: m} : m || {});
    const latest = meds.filter(m => /latest documented/i.test(m.status || ''));
    const shown = (latest.length ? latest : meds).slice(0, 6);
    if (!shown.length) return;
    const section = v1Card(overview, 'Latest documented medications', true);
    for (const med of shown) {
      const row = add(section, el('div', 'clinical-v1-item'));
      add(row, el('strong', '', [med.name, med.dose].filter(Boolean).join(' — ') || 'Medication'));
      const meta = [med.frequency, med.route, med.duration].filter(Boolean).join(' · ');
      if (meta) add(row, el('p', 'clinical-muted', meta));
      v1Sources(row, med, context);
    }
    add(section, el('small', 'clinical-muted', 'Confirm dose against the original prescription. A latest prescription does not confirm current use.'));
  }
  function renderV1LatestDetails(parent, status, context) {
    const section = v1Card(parent, 'Latest documented status', true);
    if (status.date) add(section, el('p', 'clinical-muted', dateLabel(status.date)));
    if (array(status.symptoms).length) add(section, el('h4', '', 'Symptoms'));
    v1List(section, status.symptoms);
    if (array(status.documented_negatives).length) add(section, el('h4', '', 'Documented negatives'));
    v1List(section, status.documented_negatives);
    if (status.liver_status && typeof status.liver_status === 'object') {
      add(section, el('h4', '', 'Liver status'));
      for (const [key, value] of Object.entries(status.liver_status)) {
        if (['source_file','source_page','source_pages'].includes(key) || !v1Present(value)) continue;
        v1Detail(section, value, context, key);
      }
      v1Sources(section, status.liver_status, context);
    }
    for (const [title, values] of [['Latest laboratory results', status.latest_laboratory_results],
                                   ['Last available CBC', status.last_available_cbc]]) {
      if (!values || typeof values !== 'object') continue;
      add(section, el('h4', '', `${title}${values.date ? ' · ' + dateLabel(values.date) : ''}`));
      const entries = Object.entries(values).filter(([key, value]) =>
        !['date','source_pages','source_page','source_file'].includes(key) && v1Present(value));
      if (entries.length) v1Table(section, ['Parameter', 'Result'], entries.map(([key, value]) => v1Measurement(key, value)));
      v1Sources(section, values, context);
    }
    if (status.clinical_interpretation)
      add(section, el('p', 'clinical-v1-prose', status.clinical_interpretation));
  }
  function renderV1(container, summary, context) {
    const patient = summary.patient || {};
    const extraction = typeof summary.extraction_status === 'object' ? summary.extraction_status : {};
    const verification = patient.identity_verification || {};
    const held = v1IdentityHold(summary);
    const header = add(container, el('section', 'clinical-header clinical-v1-header'));
    const identity = add(header, el('div'));
    add(identity, el('div', 'clinical-eyebrow', held ? 'UNASSIGNED DOCUMENT PREVIEW' : 'QUICKOPD · CLINICAL MEMORY'));
    add(identity, el('h2', '', patient.name || `Registration ${context.registration}`));
    const demographics = [patient.age ? `${patient.age} years` : null, patient.sex,
      patient.registration_number ? `Reg. ${patient.registration_number}` : null, patient.consultant,
      patient.hospital].filter(Boolean);
    if (demographics.length) add(identity, el('p', 'clinical-muted', demographics.join(' · ')));
    add(header, el('span', 'clinical-state', held ? 'Identity hold' : statusLabels[context.status] || context.status || 'Needs review'));
    if (held) {
      const warning = add(container, el('section', 'clinical-v1-hold'));
      add(warning, el('h3', '', 'Patient identity conflict · Automatic linking blocked'));
      const names = [verification.filename_identity ? `Filename: ${verification.filename_identity}` : null,
        verification.internal_document_identity ? `Document: ${verification.internal_document_identity}` : null].filter(Boolean);
      if (names.length) add(warning, el('p', '', names.join(' · ')));
      else add(warning, el('p', '', summary.identity?.conflict_details || 'The extracted identity conflicts with the requested patient.'));
      if (extraction.multiple_patient_records_detected || verification.unrelated_records_detected)
        add(warning, el('p', '', 'Unrelated patient material was detected in the source PDF.'));
      add(warning, el('strong', '', 'Review this extraction separately. Do not add it to a patient chart or merge it into the database.'));
      v1Sources(warning, verification, context);
    } else add(container, el('p', 'clinical-review', 'Check this extracted history against the original PDF before clinical approval.'));

    if (!held) renderQuickOverview(container, summary, context);
    const tabs = add(container, el('div', 'clinical-v1-tabs'));
    tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', 'Clinical history sections');
    const panels = [];
    function panel(name, title) {
      const button = add(tabs, el('button', 'clinical-v1-tab', title));
      button.type = 'button'; button.setAttribute('role', 'tab');
      button.setAttribute('aria-selected', panels.length ? 'false' : 'true');
      const target = add(container, el('section', 'clinical-v1-panel'));
      target.setAttribute('role', 'tabpanel'); target.setAttribute('aria-label', title);
      target.hidden = panels.length > 0;
      panels.push({button, target});
      button.onclick = () => { for (const tab of panels) {
        const selected = tab.button === button;
        tab.button.setAttribute('aria-selected', String(selected)); tab.target.hidden = !selected;
      }};
      return add(target, el('div', 'clinical-dashboard'));
    }
    const overview = panel('overview', 'Overview');
    renderScope(overview, summary, context);
    renderOverviewExtras(overview, summary, context);
    const status = summary.latest_status || {};
    const currentLabs = status.latest_laboratory_results || {};
    const olderCbc = status.last_available_cbc || {};
    const highlights = [
      ['Albumin', currentLabs.albumin_g_dl, 'g/dL'], ['INR', currentLabs.inr, ''],
      ['Bilirubin', currentLabs.total_bilirubin_mg_dl, 'mg/dL'],
      ['Creatinine', currentLabs.creatinine_mg_dl, 'mg/dL']
    ].filter(([,value]) => v1Present(value));
    if (highlights.length || v1Present(olderCbc.hemoglobin_g_dl) || v1Present(olderCbc.platelets_per_ul)) {
      const section = v1Card(overview, 'Results at a glance', true);
      if (highlights.length) {
        const grid = add(section, el('div', 'clinical-v1-metrics'));
        for (const [name, value, unit] of highlights) {
          const metric = add(grid, el('div', 'clinical-v1-metric'));
          add(metric, el('small', 'clinical-muted', name));
          add(metric, el('strong', '', `${value}${unit ? ' ' + unit : ''}`));
          if (currentLabs.date) add(metric, el('small', 'clinical-muted', dateLabel(currentLabs.date)));
        }
      }
      if (v1Present(olderCbc.hemoglobin_g_dl) || v1Present(olderCbc.platelets_per_ul)) {
        const platelets = olderCbc.platelets_per_ul;
        const values = [v1Present(olderCbc.hemoglobin_g_dl) ? `Hb ${olderCbc.hemoglobin_g_dl} g/dL` : null,
          v1Present(platelets) ? `platelets ${typeof platelets === 'number' ? platelets.toLocaleString() : platelets}/µL` : null].filter(Boolean);
        const missingCounts = !v1Present(currentLabs.hemoglobin_g_dl) &&
          !v1Present(currentLabs.platelet_count_per_ul) && !v1Present(currentLabs.platelets_per_ul);
        add(section, el('p', 'clinical-review', `Last available CBC (${dateLabel(olderCbc.date)}): ${values.join(' · ')}.${missingCounts ? ' Current counts are not documented in this extraction.' : ''}`));
      }
      v1Sources(section, currentLabs, context);
      v1Sources(section, olderCbc, context);
    }
    renderOverviewMedications(overview, summary, context);
    if (array(summary.diagnoses).length) {
      const section = v1Card(overview, 'Documented diagnoses');
      for (const entry of summary.diagnoses) {
        const diagnosis = typeof entry === 'string' ? {name:entry} : entry || {};
        const row = add(section, el('div', 'clinical-v1-item'));
        add(row, el('strong', '', diagnosis.name || diagnosis.text || 'Diagnosis'));
        if (diagnosis.status) add(row, el('p', 'clinical-muted', diagnosis.status));
        if (diagnosis.etiology) add(row, el('p', 'clinical-muted', `Etiology: ${diagnosis.etiology}`));
        if (diagnosis.characteristics) add(row, el('p', 'clinical-muted', diagnosis.characteristics));
        if (diagnosis.interpretation) add(row, el('p', 'clinical-muted', `Interpretation: ${diagnosis.interpretation}`));
        v1List(row, diagnosis.manifestations);
        v1Sources(row, diagnosis, context);
      }
    }
    if (array(summary.doctor_attention).length) {
      const section = v1Card(overview, 'Doctor attention', true);
      const priorities = {critical:0, high:1, moderate:2, low:3};
      const alerts = [...summary.doctor_attention].sort((a,b) => (priorities[a.priority] ?? 4) - (priorities[b.priority] ?? 4));
      for (const entry of alerts) {
        const item = typeof entry === 'string' ? {issue:entry} : entry || {};
        const row = add(section, el('div', 'clinical-v1-attention'));
        add(row, el('strong', '', `${item.category || 'Review point'} · ${item.priority || 'Review'}`));
        if (item.issue) add(row, el('p', '', item.issue));
        if (item.action) add(row, el('p', 'clinical-muted', item.action));
        v1Sources(row, item, context);
      }
    }
    if (array(summary.clinical_timeline).length) {
      const body = panel('timeline', 'Timeline');
      const section = v1Card(body, 'Clinical timeline', true);
      const events = [...summary.clinical_timeline].sort((a,b) => (b.date || '').localeCompare(a.date || ''));
      for (const entry of events) {
        const event = typeof entry === 'string' ? {event:entry} : entry || {};
        const detail = add(section, el('details', 'clinical-v1-event'));
        const head = add(detail, el('summary'));
        add(head, el('time', '', dateLabel(event.date)));
        add(head, el('strong', '', event.event || event.title || 'Documented event'));
        if (event.documentation_type) add(detail, el('p', 'clinical-muted', event.documentation_type));
        if (event.uncertainty) add(detail, el('p', 'clinical-review', event.uncertainty));
        for (const key of ['findings','management']) {
          if (array(event[key]).length) add(detail, el('h4', '', v1Label(key)));
          v1List(detail, event[key]);
        }
        v1Sources(detail, event, context);
      }
    }
    if (array(summary.medications).length) {
      const body = panel('medications', 'Medications');
      const medications = summary.medications.map(m => typeof m === 'string' ? {name:m} : m || {});
      const latest = medications.filter(m => /latest documented/i.test(m.status || ''));
      const earlier = medications.filter(m => !/latest documented/i.test(m.status || ''));
      for (const [title, group] of [['Latest documented prescription', latest], ['Historical or uncertain', earlier]]) {
        if (!group.length) continue;
        const section = v1Card(body, title, true);
        if (latest === group) add(section, el('p', 'clinical-muted', 'Latest prescription does not confirm current use.'));
        v1Table(section, ['Medication', 'Dose', 'Schedule / duration', 'Date / status', 'Source'], group.map(med => [
          td => { add(td, el('strong', '', med.name || 'Name uncertain')); if (med.generic_name) add(td, el('small', 'clinical-muted', med.generic_name)); },
          med.dose || 'Not documented', [med.frequency, med.route, med.duration].filter(Boolean).join(' · '),
          td => { if (med.last_prescribed_date || med.prescribed_date) add(td, el('span', '', dateLabel(med.last_prescribed_date || med.prescribed_date)));
            add(td, el('small', 'clinical-muted', med.status || 'Uncertain')); },
          td => v1Sources(td, med, context)
        ]));
      }
    }
    const hasDetail = Object.keys(status).length || array(summary.clinical_sections).length || array(summary.investigation_trends).length ||
      array(summary.follow_up).length || array(summary.uncertainties).length || Object.keys(extraction).length;
    if (hasDetail) {
      const body = panel('details', 'More details');
      if (Object.keys(status).length) renderV1LatestDetails(body, status, context);
      if (array(summary.clinical_sections).length) {
        const section = v1Card(body, 'Clinical sections', true);
        for (const item of summary.clinical_sections) {
          const detail = add(section, el('details', 'clinical-v1-event'));
          add(detail, el('summary', '', item.title || 'Clinical section'));
          if (item.summary) add(detail, el('p', 'clinical-v1-prose', item.summary));
          v1List(detail, item.key_findings);
          if (item.interpretation) add(detail, el('p', 'clinical-muted', `Interpretation: ${item.interpretation}`));
          v1Sources(detail, item, context);
        }
      }
      if (array(summary.investigation_trends).length) {
        const section = v1Card(body, 'Investigation trends', true);
        for (const trend of summary.investigation_trends) {
          const detail = add(section, el('details', 'clinical-v1-event'));
          add(detail, el('summary', '', `${trend.parameter || 'Parameter'}${trend.trend ? ' · ' + trend.trend : ''}`));
          v1Table(detail, ['Date', 'Value', 'Source'], array(trend.values).map(value => [
            dateLabel(value.date), `${value.value}${trend.unit ? ' ' + trend.unit : ''}`,
            td => v1Sources(td, value, context)
          ]));
        }
      }
      for (const [key, title] of [['follow_up','Follow-up'], ['uncertainties','Uncertainties']]) {
        if (!array(summary[key]).length) continue;
        const section = v1Card(body, title);
        for (const item of summary[key]) {
          const row = add(section, el('div', 'clinical-v1-item'));
          add(row, el('strong', '', item.type || item.category || title));
          add(row, el('p', '', item.plan || item.description || item.text || 'Details not documented'));
          if (item.status) add(row, el('small', 'clinical-muted', item.status));
          v1Sources(row, item, context);
        }
      }
      if (Object.keys(extraction).length) {
        const section = v1Card(body, 'Extraction quality');
        for (const [label, value] of [
          ['Document pages reviewed', extraction.pages_reviewed != null && extraction.total_pdf_pages != null ?
            `${extraction.pages_reviewed} of ${extraction.total_pdf_pages}` : null],
          ['Unrelated pages excluded', array(extraction.excluded_unrelated_pages).join(', ')],
          ['Clinical details fully verified', extraction.clinical_details_fully_verified],
          ['Ready for doctor dashboard', extraction.ready_for_doctor_dashboard],
          ['Ready for database merge', extraction.ready_for_database_merge]
        ]) if (v1Present(value)) v1Detail(section, value, context, label);
        v1List(section, extraction.blocking_reasons);
      }
    }
    const known = new Set(['schema_version','patient','identity','clinical_snapshot','diagnoses','latest_status',
      'clinical_timeline','clinical_sections','doctor_attention','medications','investigation_trends',
      'follow_up','uncertainties','extraction_status']);
    const extra = Object.entries(summary).filter(([key, value]) => !known.has(key) && v1Present(value));
    if (extra.length) {
      const body = panel('additional', 'Additional data');
      for (const [key, value] of extra) v1Detail(v1Card(body, v1Label(key), true), value, context);
    }
    if (!overview.childElementCount) add(overview, el('p', 'clinical-review', 'No clinical sections were available. Review the source PDF.'));
  }
  function render(container, summary, context) {
    container.replaceChildren();
    if (!summary || typeof summary !== 'object') return;
    if (summary.schema_version === 'invalid') {
      add(container, el('p', 'clinical-review', summary.warning || 'This history cannot be displayed safely. Regenerate it.'));
      return;
    }
    if (summary.schema_version === 'legacy-markdown') {
      add(container, el('p', 'clinical-review', summary.warning));
      const detail = add(container, el('details', 'clinical-card clinical-legacy'));
      add(detail, el('summary', '', 'View older text history'));
      add(detail, el('pre', '', summary.legacy_text || 'No text available'));
      return;
    }
    if (!['1.0','2.0','legacy-json'].includes(summary.schema_version)) {
      add(container, el('p', 'clinical-review', 'Unknown clinical history format. Regenerate it.'));
      return;
    }
    if (summary.schema_version === '1.0') { renderV1(container, summary, context); return; }
    if (summary.identity?.status === 'conflict') {
      add(container, el('p', 'clinical-review', 'Patient identity conflict. Do not use this as a consolidated history.'));
      if (summary.identity.conflict_details) add(container, el('p', '', summary.identity.conflict_details));
      return;
    }
    if (summary.warning) add(container, el('p', 'clinical-review', summary.warning));
    renderIdentity(container, summary, context);
    const body = add(container, el('div', 'clinical-dashboard'));
    for (const component of visibleComponents(summary)) {
      try { component.render(body, summary, context); }
      catch (error) { add(body, el('p', 'clinical-review', `${component.id} could not be displayed. Review the source PDF.`)); }
    }
    if (!body.childElementCount) add(body, el('p', 'clinical-review', 'No source-backed clinical sections were available. Review the PDF.'));
  }
  const api = {collectTrends, toNumber, render, visibleComponents, computeTrends, sortedEvents};
  root.ClinicalUI = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
