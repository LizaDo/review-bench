'use strict';
// Every value from the server is put on the page as text (textContent), never as markup.
const main = document.getElementById('main');
let timer = null, cat = null;

const el = (tag, props = {}, ...kids) => {
  const n = ['svg', 'line', 'circle'].includes(tag) ? document.createElementNS('http://www.w3.org/2000/svg', tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else if (k === 'value') n.value = v;
    else n.setAttribute(k, v === true ? '' : v);
  }
  n.append(...kids.flat(Infinity).filter(k => k !== null && k !== undefined && k !== false));
  return n;
};
const api = async (path, body) => {
  const r = await fetch('/api/' + path, body ? {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {});
  const v = await r.json();
  if (!r.ok) throw new Error(v.error);
  return v;
};
const usd = (x, unknown) => unknown && !x ? 'unknown' : '$' + x.toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2}) + (unknown ? ' + unknown' : '');
const num = x => x.toLocaleString('en-US');
const hours = h => h >= 1 ? h.toFixed(1) + ' h' : Math.max(1, Math.round(h * 60)) + ' min';
const show = (...kids) => main.replaceChildren(...kids.flat(Infinity).filter(Boolean));
const fail = e => el('p', {class: 'note bad', role: 'alert'}, e.message);
const table = (heads, rows) => el('div', {class: 'scroll'}, el('table', {}, el('thead', {}, el('tr', {}, heads.map(h => el('th', {class: h[1]}, h[0])))),
  el('tbody', {}, rows.map(r => el('tr', {}, r.map((c, i) => el('td', {class: heads[i][1]}, c)))))));
const busy = async (button, words, work) => {
  const old = button.textContent, spot = button.closest('.acts');
  main.querySelectorAll('.note.bad').forEach(n => n.remove());
  button.disabled = true; button.textContent = words;
  try { await work(); } catch (e) { spot.after(fail(e)); } finally { button.disabled = false; button.textContent = old; }
};

// 1. The order -----------------------------------------------------------------------------------------

const PROMPT = `You are reviewing a pull request.
Find defects that could cause a regression: wrong behaviour, crashes, broken edge cases.
Ignore style and naming.
Return only JSON: {"findings": [{"file": str, "line": int|null, "category": str, "severity": 1-5, "message": str}]}.
Severity 3 or higher means you would block the merge. Return an empty list if the change looks correct.

PR description:
{description}

Diff:
{diff}`;
const EFFORTS = ['default', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'];
const field = (label, input, hint) => el('label', {class: 'f'}, label, input, hint && el('small', {}, hint));
const radio = (name, value, title, text, checked, onchange) => el('label', {class: 'opt'}, el('input', {type: 'radio', name, value, checked, onchange}), el('span', {}, el('b', {}, title), el('span', {}, text)));
const picked = name => main.querySelector(`input[name=${name}]:checked`).value;

const KEEP = 'review-bench-order';
const remember = () => { try { sessionStorage.setItem(KEEP, JSON.stringify([...main.querySelectorAll('form input, form select, form textarea')].map(i => [i.id || i.name + '=' + i.value, i.type === 'checkbox' || i.type === 'radio' ? i.checked : i.value]))); } catch { /* the form still works */ } };
const recall = () => { try {
  const was = new Map(JSON.parse(sessionStorage.getItem(KEEP) || '[]'));
  main.querySelectorAll('form input, form select, form textarea').forEach(i => { const k = i.id || i.name + '=' + i.value; if (was.has(k)) { if (typeof was.get(k) === 'boolean') i.checked = was.get(k); else i.value = was.get(k); } });
  return was.get('baseline');
} catch { return ''; } };

async function newCheck() {
  cat = await api('catalogue');
  const live = cat.models.filter(m => !m.retired);
  const id = i => document.getElementById(i);
  const boxes = () => [...main.querySelectorAll('.grid tbody input')];
  const refresh = () => {
    const kind = picked('kind');
    for (const k of ['prompt', 'rules', 'product_api']) id('k-' + k).hidden = k !== kind;
    id('combos').hidden = kind !== 'prompt';
    const on = boxes().filter(b => b.checked).length;
    id('count').textContent = on === boxes().length ? `All ${on} combinations are chosen.` : `${on} of ${boxes().length} combinations chosen.`;
    const base = id('baseline'), keep = base.value;
    const own = kind === 'prompt' && on > 1 ? boxes().filter(b => b.checked).map(b => ['combination:' + b.value, 'This prompt with ' + b.value.replace(/:([^:]*)$/, ', $1')]) : [];
    const groups = [['Rule sets', cat.rule_sets.filter(r => !(kind === 'rules' && r === id('builtin').value)).map(r => ['rules:' + r, r])],
      ['Known configurations', cat.configurations.filter(c => !cat.rule_sets.includes(c.name)).map(c => ['config:' + c.id, c.name])], ['Combinations of this check', own]];
    base.replaceChildren(el('option', {value: ''}, 'Choose a baseline'), ...groups.filter(g => g[1].length).map(g => el('optgroup', {label: g[0]}, g[1].map(o => el('option', {value: o[0]}, o[1])))),
      el('option', {value: 'none'}, 'No baseline (the report gives no verdict)'));
    base.value = [...base.options].some(o => o.value === keep) ? keep : '';
  };
  const cell = (m, e) => m.efforts.includes(e) ? el('label', {title: `${m.id}, ${e}`}, el('input', {type: 'checkbox', value: `${m.id}:${e}`, 'aria-label': `${m.id}, ${e}`, onchange: refresh})) : '·';
  const setAll = v => { boxes().forEach(b => { b.checked = v; }); refresh(); };
  const send = button => busy(button, 'Building the dataset and pricing…', async () => {
    const kind = picked('kind');
    const reviewer = {id: id('name').value.trim(), kind};
    if (kind === 'prompt') reviewer.prompt = id('prompt').value;
    if (kind === 'rules') { reviewer.builtin = id('builtin').value; reviewer.id = reviewer.id || reviewer.builtin; }
    if (kind === 'product_api') Object.assign(reviewer, {endpoint: id('endpoint').value.trim(), key_env: id('keyenv').value.trim(), price_per_case_usd: id('percase').value});
    const on = boxes().filter(b => b.checked);
    const order = {reviewer, commit: id('commit').value.trim(), months: Number(id('months').value), mode: picked('mode'), baseline: id('baseline').value,
      budget_usd: id('budget').value, simulate: id('simulate').checked};
    if (kind === 'prompt') order.combinations = on.length === boxes().length ? 'all' : on.map(b => { const i = b.value.lastIndexOf(':'); return {model: b.value.slice(0, i), effort: b.value.slice(i + 1)}; });
    remember();
    location.hash = (await api('plan', order)).id;
  });
  const cols = EFFORTS.filter(e => live.some(m => m.efforts.includes(e)));
  show(el('h1', {}, 'Check a new reviewer'),
    el('p', {class: 'lead'}, 'It reviews past changes as if they were new. You see the price before anything runs.'),
    el('form', {onsubmit: e => { e.preventDefault(); send(id('go')); }},
      el('fieldset', {}, el('legend', {}, 'New reviewer'), el('div', {},
        el('div', {class: 'opts'}, radio('kind', 'prompt', 'Prompt', 'Run by a model you choose', true, refresh), radio('kind', 'rules', 'Rule set', 'Runs here, free', false, refresh), radio('kind', 'product_api', 'Product', 'Behind an API', false, refresh)),
        field('Name', el('input', {id: 'name', maxlength: 60, placeholder: 'review-prompt'}), 'The same name with new content becomes a new version.'),
        el('div', {id: 'k-prompt'}, field('Prompt', el('textarea', {id: 'prompt', value: PROMPT, spellcheck: 'false'}), 'Must contain {diff}. {description} and {context} are optional.')),
        el('div', {id: 'k-rules', hidden: true}, field('Rule set', el('select', {id: 'builtin', onchange: refresh}, cat.rule_sets.map(r => el('option', {value: r}, r))))),
        el('div', {id: 'k-product_api', hidden: true}, el('div', {class: 'row'}, field('Address', el('input', {id: 'endpoint', placeholder: 'https://'})),
          field('Key variable', el('input', {id: 'keyenv', placeholder: 'VENDOR_API_KEY'}), 'The name of the variable on the server, not the key itself.'), field('Price per case, USD', el('input', {id: 'percase', inputmode: 'decimal'})))))),
      el('fieldset', {id: 'combos'}, el('legend', {}, 'Model and effort'), el('div', {},
        el('div', {class: 'acts'}, el('button', {type: 'button', onclick: () => setAll(true)}, 'Choose all combinations'), el('button', {type: 'button', class: 'link', onclick: () => setAll(false)}, 'Clear'), el('span', {id: 'count', class: 'small'})),
        el('div', {class: 'scroll'}, el('table', {class: 'grid'}, el('thead', {}, el('tr', {}, el('th', {}, 'Model'), cols.map(c => el('th', {}, c)), el('th', {}, '$ in / out'))),
          el('tbody', {}, live.map(m => el('tr', {}, el('td', {}, m.id), cols.map(c => el('td', {}, cell(m, c))), el('td', {class: 'small'}, `${m.input_per_mtok} / ${m.output_per_mtok}`)))))),
        el('p', {class: 'hint'}, `Dollars per million tokens, list prices checked on ${cat.checked}.`))),
      el('fieldset', {}, el('legend', {}, 'Past changes'), el('div', {}, el('div', {class: 'row'},
        field('Commit or date', el('input', {id: 'commit', placeholder: 'latest on main'})), field('Period, months', el('input', {id: 'months', type: 'number', min: 1, max: 240, value: 12}), 'Changes from the last 180 days are left out: they may not have failed yet.')))),
      el('fieldset', {}, el('legend', {}, 'Mode'), el('div', {class: 'opts'}, radio('mode', 'fast', 'Fast', 'A sample, one repeat. Gives a quick result.', true), radio('mode', 'full', 'Full', 'All cases and the holdout, three repeats of a prompt or product. Gives a decision report.', false))),
      el('fieldset', {}, el('legend', {}, 'Baseline and budget'), el('div', {}, el('div', {class: 'row'},
        field('Baseline', el('select', {id: 'baseline'}), 'Chosen now, so the result cannot influence it. You can add others after the run.'), field('Budget, USD', el('input', {id: 'budget', inputmode: 'decimal', placeholder: 'no limit'}), 'The run stops when it is spent.')),
        el('label', {class: 'opt'}, el('input', {type: 'checkbox', id: 'simulate'}), el('span', {}, el('b', {}, 'Simulate'), el('span', {}, 'Nothing is sent and nothing is paid. Findings are random, so quality numbers mean nothing.'))))),
      el('div', {class: 'acts'}, el('button', {class: 'main', id: 'go', type: 'submit'}, 'Show the price'))));
  const base = recall();
  refresh();
  if (base && [...id('baseline').options].some(o => o.value === base)) id('baseline').value = base;
}

// 2-3. Price, approval, progress -----------------------------------------------------------------------

const STATE = {planned: 'Waiting for approval', approved: 'Approved, not started', running: 'Running', done: 'Finished', stopped: 'Stopped'};
const facts = (...f) => el('div', {class: 'figs'}, f.filter(Boolean).map(([v, t]) => el('div', {}, el('b', {}, v), el('span', {}, t))));
const list = (title, items, cls = '') => items.length ? el('div', {class: 'note ' + cls}, title, el('ul', {}, items.map(i => el('li', {}, i)))) : null;

async function runPage(id) {
  const v = await api('runs/' + id), d = v.dataset;
  if (location.hash.slice(1) !== id) return;
  const planned = v.status === 'planned';
  const again = () => runPage(id).catch(e => show(fail(e)));
  const act = (label, words, path, body, cls = 'main') => el('button', {class: cls, onclick: e => busy(e.target, words, async () => { await api(`runs/${id}/${path}`, body()); await again(); })}, label);
  const consent = el('input', {type: 'checkbox', id: 'consent'});
  const parts = [el('p', {class: 'small'}, STATE[v.status] + (v.simulate ? ' · simulated' : '')), el('h1', {}, v.name),
    el('p', {class: 'lead'}, `${v.mode === 'fast' ? 'Fast' : 'Full'} mode, against ${v.baseline_name || 'no baseline'}.`)];
  if (planned || v.status === 'approved') {
    parts.push(facts([usd(v.usd, v.usd_unknown), v.simulate ? 'would be the price; a simulation is free' : 'price'], [num(v.calls), 'model calls'], [num(v.tokens), 'tokens'], [hours(v.hours), 'time']));
  } else {
    parts.push(facts([`${num(v.done)} of ${num(v.total)}`, 'reviews done'], [usd(v.spent_usd), v.simulate ? 'simulated cost' : 'spent'], v.budget_usd !== null && [usd(v.budget_usd), 'budget']));
    if (v.status === 'running') parts.push(el('progress', {max: v.total || 1, value: v.done, 'aria-label': 'Progress'}));
  }
  parts.push(el('p', {}, `${num(d.cases)} past changes from ${d.repo} up to ${d.commit} (${d.commit_date}), ${d.months} months: ${d.problem} later caused an incident, ${d.severe} of them severe, and ${d.clean} stayed clean. ${num(d.left_out)} recent ones are left out.`));
  parts.push(list('Before you approve:', planned ? v.warnings : []));
  const result = i => i.metrics.length ? i.metrics.find(m => m.metric === 'lift').text : '';
  parts.push(table([['Configuration'], ['Role'], ['State'], ['Reviews', 'n'], [planned ? 'Price' : 'Estimate', 'n'], ['Lift', 'n']], v.items.map(i => [i.name, i.role, i.reused ? 'stored earlier, reused' : i.state, i.reused ? '' : `${num(i.done)} / ${num(i.total)}`, i.reused ? '$0.00' : usd(i.usd, i.usd_unknown), result(i)])));
  parts.push(list('Left out, because the model does not take them:', v.left_out_combinations.map(x => `${x.model}, ${x.effort}: ${x.reason}`)));
  if (planned) {
    if (v.cheaper.length) parts.push(el('h2', {}, 'Cheaper variants'), table([['Change'], ['Configurations', 'n'], ['Price', 'n'], ['Time', 'n']], v.cheaper.map(c => [c.change, c.total, usd(c.usd), hours(c.hours)])), el('p', {class: 'small'}, 'To take one, go back and change the rules.'));
    parts.push(el('h2', {}, 'Approval'));
    if (v.over_budget) parts.push(el('p', {class: 'note bad'}, `The price is over your budget of ${usd(v.budget_usd)}. Take a cheaper variant or raise the budget.`));
    if (v.needs_consent) parts.push(el('label', {class: 'opt'}, consent, el('span', {}, el('b', {}, 'I allow sending the source code of these changes out'), el('span', {}, 'It goes to ' + v.code_goes_to.join(', ')))));
    parts.push(el('div', {class: 'acts'}, el('button', {class: 'main', disabled: v.over_budget, onclick: e => busy(e.target, 'Starting…', async () => { await api(`runs/${id}/approve`, {send_code_out: consent.checked}); await api(`runs/${id}/start`, {}); await again(); })},
      v.simulate ? 'Run the simulation' : v.usd || v.usd_unknown ? `Approve ${usd(v.usd, v.usd_unknown)} and run` : 'Approve and run'), el('a', {class: 'btn', href: '#new'}, 'Change the rules')));
  }
  if (v.status === 'approved') parts.push(el('div', {class: 'acts'}, act('Run', 'Starting…', 'start', () => ({}))));
  if (!v.active) parts.push(list('Not finished:', v.failures.map(f => `${f.name}: ${f.reason}`), 'bad'));
  if (v.can_resume) parts.push(el('div', {class: 'acts'}, act('Resume', 'Resuming…', 'start', () => ({resume: true}), ''), el('span', {class: 'small'}, 'Finished cases are not paid for again.')));
  if (v.comparable && !v.active) parts.push(await comparePart(v));
  if (v.reports.length) parts.push(el('h2', {}, 'Reports of this run'), el('ul', {}, v.reports.map(r => el('li', {}, el('a', {href: '#' + r.id}, `${r.kind === 'quick_result' ? 'Quick result' : 'Decision report'}, ${r.created.replace('T', ' ')}`)))));
  if (location.hash.slice(1) !== id) return;
  show(parts);
  if (v.active) timer = setTimeout(again, 700);
}

// 4. Choice of rivals ----------------------------------------------------------------------------------

async function comparePart(v) {
  const c = await api(`runs/${v.id}/candidates`);
  const box = el('div', {});
  const line = (x, fixed) => el('div', {class: 'pick'}, el('label', {}, el('input', {type: 'checkbox', value: x.configuration, checked: fixed, disabled: fixed}), el('span', {}, x.name + (x.simulated ? ' (simulated)' : ''))),
    el('span', {class: 't'}, fixed ? 'baseline, chosen before the run' : `lift ${x.metrics[0].text}, result of ${x.result_date}`));
  const base = v.items.find(i => i.configuration === v.baseline);
  box.append(el('h2', {}, 'Compare with'), el('p', {}, 'Stored results on the same past changes and in the same mode. Anything you add now is marked in the report as added after the run.'),
    ...(base ? [line({configuration: v.baseline, name: v.baseline_name}, true)] : []), ...c.ready.map(x => line(x, false)));
  if (!base && !c.ready.length) box.append(el('p', {class: 'note'}, 'Nothing is stored for these changes yet. Run one of the configurations below, or start another check.'));
  const go = el('button', {class: 'main', onclick: e => busy(e.target, 'Comparing…', async () => {
    const chosen = [...box.querySelectorAll('input:checked:not(:disabled)')].map(i => i.value);
    location.hash = (await api(`runs/${v.id}/compare`, {with: chosen})).id;
  })}, 'Compare and make the report');
  box.append(el('div', {class: 'acts'}, go));
  if (c.missing.length) box.append(el('h3', {}, 'No result on these changes yet'), ...c.missing.map(x => el('div', {class: 'pick'}, el('span', {}, x.name), el('span', {class: 'acts'},
    el('button', {onclick: e => busy(e.target, 'Pricing…', async () => { location.hash = (await api(`runs/${v.id}/plan-missing`, {configuration: x.configuration})).id; })}, `Run it for ${usd(x.usd || 0, x.price_unknown)}`)))));
  return box;
}

// 5. The report ----------------------------------------------------------------------------------------

const ROLE = {new: 'new', baseline: 'baseline, chosen before the run', added_after: 'added after the run'};
const metric = (m, k) => m.metrics.find(x => x.metric === k);

function forest(members) {
  // lift of every configuration with its 95% interval, on one scale
  const all = members.map(m => metric(m, 'lift')).filter(x => x.value !== null && x.low !== null);
  const lo = Math.min(0, ...all.map(x => x.low)), hi = Math.max(0, ...all.map(x => x.high)), X = v => 2 + (v - lo) / ((hi - lo) || 1) * 96 + '%';
  return el('div', {role: 'img', 'aria-label': 'Lift over guessing with 95% intervals: ' + members.map(m => `${m.name} ${metric(m, 'lift').text}`).join(', ')}, members.map(m => {
    const x = metric(m, 'lift');
    return el('div', {class: 'fork'}, el('div', {}, m.name, el('div', {class: 'small'}, ROLE[m.role])), el('svg', {}, el('line', {class: 'ln', x1: X(0), x2: X(0), y1: 0, y2: 30, 'stroke-dasharray': '3 3'}),
      x.low !== null && el('line', {class: 'ci', x1: X(x.low), x2: X(x.high), y1: 15, y2: 15}), x.value !== null && el('circle', {class: m.role === 'new' ? 'pt' : 'pt b', cx: X(x.value), cy: 15, r: 6})), el('div', {class: 't'}, x.text));
  }));
}

async function reportPage(id) {
  const r = await api('reports/' + id), d = r.dataset, quick = r.kind === 'quick_result';
  if (location.hash.slice(1) !== id) return;
  const keys = quick ? ['lift', 'detect_severe', 'false_alarm', 'verified_catch', 'usd_per_1000_cases'] : r.members[0].metrics.map(m => m.metric);
  const withDelta = r.members.filter(m => m.deltas.length);
  show(el('p', {class: 'small'}, `${r.title} · ${r.created.replace('T', ' ')}` + (r.simulated ? ' · simulated' : '')), el('h1', {}, r.name), el('p', {class: 'head'}, r.headline),
    el('h2', {}, 'Lift over guessing'), el('p', {class: 'small'}, 'Weighted detection minus the false alarm rate. The dashed line is guessing; the bar is the 95% interval.'), forest(r.members),
    withDelta.map(m => [el('h2', {}, `${m.name} against the baseline`), m.role === 'added_after' && el('p', {class: 'small'}, 'Added after the run: read it as exploratory.'),
      table([['Metric'], ['Change', 'n'], ['95% interval', 'n'], ['Verdict']], m.deltas.filter(x => keys.includes(x.metric)).map(x => [x.label, x.text, x.range, el('span', {class: x.verdict}, x.verdict)])),
      el('p', {}, `In ${d.cases} changes: ${m.changes.started_catching} incidents newly caught, ${m.changes.stopped_catching} no longer caught, ${m.changes.new_false_alarms} new false alarms, ${m.changes.removed_false_alarms} false alarms gone.`)]),
    el('h2', {}, 'All metrics'), table([['Metric'], ...r.members.map(m => [m.name, 'n'])], [...r.members[0].metrics.map((x, i) => [x.label, ...r.members.map(m => [m.metrics[i].text, !quick && m.metrics[i].range && el('div', {class: 'small'}, m.metrics[i].range)])]),
      ...(quick ? [] : [['Lift on the holdout', ...r.members.map(m => m.holdout_lift === null ? '—' : (m.holdout_lift > 0 ? '+' : '') + Math.round(m.holdout_lift * 100) + ' pp')]])]),
    el('h2', {}, 'Limitations'), el('ul', {}, r.limitations.map(x => el('li', {}, x))),
    el('h2', {}, 'Method'), el('p', {}, `${d.repo} at ${d.commit} (${d.commit_date}), ${d.months} months, ${r.mode} mode. ${d.cases} cases: ${d.problem} with an incident, ${d.severe} of them severe, ${d.clean} clean. ${d.left_out} changes younger than ${d.maturation_days} days are left out.`),
    el('p', {}, r.members.map(m => `${m.name}: ${m.repeats} ${m.repeats === 1 ? 'repeat' : 'repeats'}, result of ${m.result_date}`).join('; ') + '.'),
    el('div', {class: 'acts'}, el('a', {class: 'btn', href: '#' + r.run}, 'Back to the run')));
}

async function stored() {
  const v = await api('runs');
  show(el('h1', {}, 'Runs and reports'), el('h2', {}, 'Reports'), v.reports.length ? table([['Report'], ['Finding'], ['Made']], v.reports.map(r => [el('a', {href: '#' + r.id}, r.name), r.headline, r.created.replace('T', ' ')])) : el('p', {}, 'No reports yet. Finish a run and compare it.'),
    el('h2', {}, 'Runs'), v.runs.length ? table([['Run'], ['Mode'], ['State'], ['Price', 'n']], v.runs.map(r => [el('a', {href: '#' + r.id}, r.name), r.mode, STATE[r.status] + (r.simulated ? ', simulated' : ''), usd(r.usd)])) : el('p', {}, 'No runs yet.'));
}

function route() {
  clearTimeout(timer);
  const h = location.hash.slice(1) || 'new';
  document.querySelectorAll('[data-nav]').forEach(a => a.toggleAttribute('aria-current', a.dataset.nav === (h === 'new' ? 'new' : 'stored')));
  const page = h.startsWith('run-') ? runPage(h) : h.startsWith('rep-') ? reportPage(h) : h === 'stored' ? stored() : newCheck();
  page.then(() => window.scrollTo(0, 0)).catch(e => show(fail(e)));
}
addEventListener('hashchange', route);
route();
