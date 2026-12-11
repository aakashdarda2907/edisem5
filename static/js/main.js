// ============================================================
// VoxQuery - Main JavaScript
// Includes API Usage Meter and Response Time chart (Task 2),
// CSV export (Sanika), Guarded Write Operations (Angelina, Task 1),
// and ASR Confidence Pre-check (Angelina, Task 3)
// ============================================================

console.log("VoxQuery main.js (confidence pre-check) loaded");

let responseTimeHistory = [];

// ============================================================
// CSRF
// ============================================================

function getCookie(name) {
  const match = document.cookie.match('(^|;)\\s*' + name + '\\s*=\\s*([^;]+)');
  return match ? match.pop() : '';
}

const csrftoken = getCookie('csrftoken');

// ============================================================
// POST HELPER
// ============================================================

async function postJSON(url, data) {
  const res = await fetch(url, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-CSRFToken': csrftoken
    },
    body: JSON.stringify(data),
  });

  const body = await res.json();
  if (!res.ok) throw new Error(body.error || 'Request failed');
  return body;
}

// ============================================================
// TASK 2: RESPONSE TIME CHART
// ============================================================

function updatePerformanceStats() {
  const latestEl = document.getElementById("latestResponseTime");
  const countEl = document.getElementById("queryCount");
  const avgEl = document.getElementById("averageResponseTime");

  if (!latestEl || !countEl || !avgEl) return;

  const count = responseTimeHistory.length;
  const latest = responseTimeHistory[count - 1];

  latestEl.textContent = count ? `${latest.toFixed(2)} ms` : '—';
  countEl.textContent = count;
  const total = responseTimeHistory.reduce((sum, t) => sum + t, 0);
  avgEl.textContent = count ? `${(total / count).toFixed(2)} ms` : '—';
}

function renderResponseTimeChart() {
  const canvas = document.getElementById("responseTimeChart");
  const emptyState = document.getElementById("chartEmpty");

  if (!canvas) return;

  updatePerformanceStats();

  if (responseTimeHistory.length === 0) {
    if (emptyState) emptyState.style.display = 'flex';
    return;
  }

  if (emptyState) emptyState.style.display = 'none';

  const ctx = canvas.getContext('2d');
  const width = canvas.clientWidth || canvas.width;
  const height = canvas.clientHeight || canvas.height;
  canvas.width = width;
  canvas.height = height;

  ctx.clearRect(0, 0, width, height);

  const padding = 24;
  const plotW = width - padding * 2;
  const plotH = height - padding * 2;

  const maxTime = Math.max(...responseTimeHistory, 1);
  const barCount = responseTimeHistory.length;
  const gap = 10;
  const barWidth = (plotW - gap * (barCount - 1)) / barCount;

  ctx.font = '11px "IBM Plex Mono", monospace';
  ctx.textAlign = 'center';

  responseTimeHistory.forEach((time, index) => {
    const barHeight = Math.max((time / maxTime) * plotH, 4);
    const x = padding + index * (barWidth + gap);
    const y = padding + (plotH - barHeight);

    ctx.fillStyle = '#4fa98c';
    ctx.fillRect(x, y, barWidth, barHeight);

    ctx.fillStyle = '#8d95a3';
    ctx.fillText(`${Math.round(time)}`, x + barWidth / 2, y - 6);

    ctx.fillStyle = '#5c6270';
    ctx.fillText(`Q${index + 1}`, x + barWidth / 2, height - padding + 14);
  });
}

// ============================================================
// API USAGE METER
// ============================================================

const usageCount = document.getElementById('usageCount');
const usageProgress = document.getElementById('usageProgress');

const DAILY_QUOTA = 20;

function updateUsageMeter(count) {
  if (!usageCount || !usageProgress) return;

  usageCount.textContent = count;

  const safeCount = Math.max(0, Number(count) || 0);
  const percentage = Math.min(safeCount / DAILY_QUOTA, 1);
  const circumference = 175.93;
  const offset = circumference - (percentage * circumference);

  usageProgress.style.strokeDashoffset = offset;
}

async function loadUsageMeter() {
  try {
    const response = await fetch('/api-usage/');
    if (!response.ok) throw new Error('Could not load API usage.');
    const data = await response.json();
    updateUsageMeter(data.count);
  } catch (error) {
    console.error('Could not load API usage:', error);
  }
}

loadUsageMeter();

// ============================================================
// DOM ELEMENTS
// ============================================================

const micBtn = document.getElementById('micBtn');
const wave = document.getElementById('wave');
const micHint = document.getElementById('micHint');

const statusPill = document.getElementById('statusPill');
const statusText = document.getElementById('statusText');

const fallbackRow = document.getElementById('fallbackRow');
const fallbackInput = document.getElementById('fallbackInput');
const fallbackSend = document.getElementById('fallbackSend');

const blockTranscript = document.getElementById('blockTranscript');
const transcriptText = document.getElementById('transcriptText');
const blockQuery = document.getElementById('blockQuery');
const queryText = document.getElementById('queryText');
const explainText = document.getElementById('explainText');
const confirmRow = document.getElementById('confirmRow');
const reviseRow = document.getElementById('reviseRow');
const reviseInput = document.getElementById('reviseInput');
const blockRevised = document.getElementById('blockRevised');
const revisedQueryText = document.getElementById('revisedQueryText');
const blockError = document.getElementById('blockError');
const errorText = document.getElementById('errorText');
const errorLabel = document.querySelector('#blockError .block-label');   // Task 3: lets the error block say "please repeat"

const confirmQ = document.querySelector('#confirmRow .confirm-q');
const revisedConfirmQ = document.querySelector('#blockRevised .confirm-q');

const btnYes = document.getElementById('btnYes');
const btnNo = document.getElementById('btnNo');
const btnRevise = document.getElementById('btnRevise');
const btnYes2 = document.getElementById('btnYes2');

const steps = [...document.querySelectorAll('.step')];

const emptyResults = document.getElementById('emptyResults');
const resultsArea = document.getElementById('resultsArea');
const downloadCsvBtn = document.getElementById('downloadCsvBtn');

// ============================================================
// TASK 3: ASR CONFIDENCE PRE-CHECK SETTINGS
// ============================================================

// Speech below this confidence (0 to 1) is NOT sent to Gemini; the user is asked to repeat or type.
// Tune this value: higher = stricter (more repeats), lower = more lenient.
const CONFIDENCE_THRESHOLD = 0.60;

// Fallback when the browser gives NO engine score (Microsoft Edge always reports 0):
// how much the recogniser's alternative transcripts agree with each other, from 0 to 1.
const NBEST = 5;
const AGREEMENT_THRESHOLD = 0.50;

const LOW_CONFIDENCE_MESSAGE =
  "I didn't catch that clearly — could you repeat it, or type it instead?";

// ============================================================
// STATE
// ============================================================

let currentTranscript = '';
let currentSQL = '';
let currentColumns = [];
let currentRows = [];
let requestInFlight = false;
let currentAsr = null;      // what the speech engine returned for the current voice request

// ============================================================
// FORMATTING
// ============================================================

function formatHeader(col) {
  return col.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
}

function formatValue(v) {
  if (typeof v === 'number') return v.toLocaleString('en-IN');
  return v;
}

// ============================================================
// STATUS
// ============================================================

function setStatus(state) {
  const map = {
    idle: 'idle',
    listening: 'listening',
    understood: 'understood',
    waiting: 'awaiting confirmation',
    running: 'running query',
    done: 'done',
    error: 'error',
    lowconf: 'low confidence - repeat',
    clarify: 'needs clarification'
  };

  statusText.textContent = map[state] || state;
  statusPill.classList.toggle('live', state !== 'idle');
}

// ============================================================
// TASK 1: WRITE-OPERATION WARNING STYLE
// ============================================================

const WRITE_WARNING = '⚠️ WARNING: This will update data. Confirm?';

// Red border + warning text for INSERT / UPDATE / DELETE, normal look for reads.
function styleBlock(block, questionEl, isWrite, normalText) {
  block.style.border = isWrite ? '2px solid #ef4444' : '';
  block.style.backgroundColor = isWrite ? 'rgba(239, 68, 68, 0.08)' : '';
  if (questionEl) {
    questionEl.textContent = isWrite ? WRITE_WARNING : normalText;
    questionEl.style.color = isWrite ? '#ef4444' : '';
  }
}

// ============================================================
// RESET UI
// ============================================================

function resetForNewQuery() {
  const oldBox = document.getElementById('clarifyBox');
  if (oldBox) oldBox.remove();

  blockTranscript.classList.remove('show');
  blockQuery.classList.remove('show');
  blockRevised.classList.remove('show');
  blockError.classList.remove('show');

  reviseRow.style.display = 'none';
  confirmRow.style.display = 'flex';

  steps.forEach(step => {
    step.classList.remove('done', 'doing');
  });

  emptyResults.style.display = 'block';

  resultsArea.querySelectorAll('table, .results-meta').forEach(el => el.remove());

  btnYes.disabled = false;
  btnNo.disabled = false;

  downloadCsvBtn.style.display = 'none';
  currentColumns = [];
  currentRows = [];

  styleBlock(blockQuery, confirmQ, false, 'Is this what you meant?');
  styleBlock(blockRevised, revisedConfirmQ, false, 'That look right?');
  if (window.VoxVisualizer) window.VoxVisualizer.reset();
}

// ============================================================
// ERROR
// ============================================================

function showError(message, label = 'error') {
  if (errorLabel) errorLabel.textContent = label;
  errorText.textContent = message;
  blockError.classList.add('show');
  setStatus('error');
}

// ============================================================
// TASK 3: TRANSCRIPT + CONFIDENCE BADGE
// ============================================================

// verdict: 'accepted' | 'blocked'.  confidence: 0..1, or null when there is no score.
// source: 'voice' | 'typed'.  Uses textContent only, so typed text can never inject HTML.
function renderTranscript(transcript, confidence, verdict, source, agreement = null) {
  transcriptText.textContent = '';

  const line = document.createElement('div');
  line.textContent = transcript;
  transcriptText.appendChild(line);

  let color = '#9ca3af';
  let label;

  if (confidence === null || confidence === undefined) {
    if (agreement !== null && agreement !== undefined) {
      const apct = Math.round(agreement * 100);
      if (verdict === 'blocked') {
        color = '#ef4444';
        label = `ASR confidence unavailable - N-best agreement ${apct}% (below ${Math.round(AGREEMENT_THRESHOLD * 100)}%)`;
      } else {
        color = '#10b981';
        label = `ASR confidence unavailable - N-best agreement ${apct}%`;
      }
    } else {
      label = source === 'voice'
        ? 'ASR confidence unavailable (this browser reports 0)'
        : 'Typed input - no ASR score';
    }
  } else {
    const pct = Math.round(confidence * 100);
    const need = Math.round(CONFIDENCE_THRESHOLD * 100);
    if (verdict === 'blocked') {
      color = '#ef4444';
      label = `ASR confidence ${pct}% - below ${need}% threshold`;
    } else {
      color = '#10b981';
      label = `ASR confidence ${pct}% - accepted`;
    }
  }

  const badge = document.createElement('div');
  badge.textContent = label;
  badge.style.cssText =
    'display:inline-block;margin-top:6px;font-size:11px;font-weight:600;' +
    'padding:3px 8px;border-radius:4px;' +
    `border:1px solid ${color};color:${color};background:${color}1a;`;
  transcriptText.appendChild(badge);
  if (source === 'voice') addAsrDetails();
}

// ASR details shown on screen: what the engine really returned.
function addAsrDetails() {
  if (!currentAsr) return;
  const box = document.createElement('details');
  box.open = true;
  box.style.cssText = 'margin-top:10px;font-size:12px;color:#8d95a3;';
  const sum = document.createElement('summary');
  sum.textContent = 'ASR details';
  sum.style.cursor = 'pointer';
  box.appendChild(sum);

  const line = (label, value) => {
    const d = document.createElement('div');
    d.textContent = `${label}: ${value}`;
    d.style.marginTop = '2px';
    box.appendChild(d);
  };

  const raw = currentAsr.rawConfidence;
  line('Engine confidence', raw > 0 ? `${Math.round(raw * 100)}%` : 'not provided by this browser (it reports 0)');

  const ag = currentAsr.agreement;
  const n = currentAsr.alternatives.length;
  line('N-best agreement', (ag === null || ag === undefined)
    ? `n/a (browser returned ${n} alternative${n === 1 ? '' : 's'})`
    : `${Math.round(ag * 100)}%`);

  line('Alternatives heard', n);
  currentAsr.alternatives.forEach((a, i) =>
    line(`  ${i + 1}`, `"${a.transcript}"` + (a.confidence > 0 ? ` (${Math.round(a.confidence * 100)}%)` : '')));
  transcriptText.appendChild(box);
}

// A second, smaller line under the transcript (used for the database-check result).
function addNote(text, color) {
  const note = document.createElement('div');
  note.textContent = text;
  note.style.cssText =
    'display:inline-block;margin:6px 0 0 6px;font-size:11px;font-weight:600;' +
    'padding:3px 8px;border-radius:4px;' +
    `border:1px solid ${color};color:${color};background:${color}1a;`;
  const details = transcriptText.querySelector('details');
  if (details) transcriptText.insertBefore(note, details); else transcriptText.appendChild(note);
}

// ============================================================
// HANDLE USER TRANSCRIPT
// ============================================================

async function handleTranscript(transcript, confidence = null, source = 'typed', agreement = null, opts = {}) {
  if (requestInFlight) return;

  requestInFlight = true;
  if (source === 'typed') currentAsr = null;

  document.querySelectorAll('.chip').forEach(chip => {
    chip.disabled = true;
  });

  resetForNewQuery();

  currentTranscript = transcript;
  renderTranscript(transcript, confidence, 'accepted', source, agreement);
  blockTranscript.classList.add('show');

  setStatus('understood');
  micHint.textContent = 'Thinking…';

  try {
    const result = await postJSON('/generate-query/', { transcript, ...opts });

    // Stage 2b: the database check found a name/ID that does not match the data -> ask the user.
    if (result.status === 'needs_clarification') {
      showClarification(result, transcript, confidence, source, agreement);
      return;                                   // Gemini was NOT called
    }

    addNote(opts.skip_grounding ? 'Database check: skipped by you' : 'Database check: names & IDs verified',
            opts.skip_grounding ? '#9ca3af' : '#10b981');

    currentSQL = result.sql;
    queryText.textContent = result.sql;
    explainText.textContent = result.explanation || '';
    styleBlock(blockQuery, confirmQ, result.query_type === 'write', 'Is this what you meant?');

    blockQuery.classList.add('show');
    setStatus('waiting');

    await loadUsageMeter();

  } catch (err) {
    showError(err.message);
  } finally {
    requestInFlight = false;
    micHint.textContent = 'Tap the mic and ask something about the tables on the right.';
    document.querySelectorAll('.chip').forEach(chip => {
      chip.disabled = false;
    });
  }
}

// ============================================================
// TASK 3: LOW-CONFIDENCE PATH (Gemini is NOT called)
// ============================================================

function handleLowConfidence(transcript, score, kind = 'confidence') {
  resetForNewQuery();

  currentTranscript = transcript;
  renderTranscript(transcript, kind === 'confidence' ? score : null, 'blocked', 'voice',
                   kind === 'agreement' ? score : null);
  blockTranscript.classList.add('show');

  showError(LOW_CONFIDENCE_MESSAGE, 'please repeat');
  setStatus('lowconf');

  micHint.textContent = 'Tap the mic to try again, or type your question.';
  fallbackRow.style.display = 'flex';          // let the user type it instead
  fallbackInput.focus();
}

// ============================================================
// STAGE 2b: DATABASE-GROUNDED CLARIFICATION (Gemini is NOT called yet)
// ============================================================

function showClarification(result, transcript, confidence, source, agreement) {
  setStatus('clarify');

  const old = document.getElementById('clarifyBox');
  if (old) old.remove();

  const box = document.createElement('div');
  box.id = 'clarifyBox';
  box.style.cssText =
    'margin-top:12px;padding:12px;border:1px solid #f59e0b;border-radius:8px;' +
    'background:rgba(245,158,11,0.08);';

  const msg = document.createElement('p');
  msg.textContent = result.message;
  msg.style.cssText = 'margin:0 0 10px;color:#fbbf24;font-size:13px;';
  box.appendChild(msg);

  const row = document.createElement('div');
  row.style.cssText = 'display:flex;flex-wrap:wrap;gap:8px;';

  result.options.forEach(opt => {
    const b = document.createElement('button');
    b.className = 'btn yes';
    b.textContent = `Use "${opt.label}"`;
    b.addEventListener('click', () => {
      box.remove();
      handleTranscript(opt.corrected, confidence, source, agreement, {
        grounding_event_id: result.event_id,
        grounding_choice: 'accepted',
        grounding_chosen: opt.label,
      });
    });
    row.appendChild(b);
  });

  if (result.allow_override) {
    const keep = document.createElement('button');
    keep.className = 'btn no';
    keep.textContent = 'Keep what I said';
    keep.addEventListener('click', () => {
      box.remove();
      handleTranscript(transcript, confidence, source, agreement, {
        skip_grounding: true,
        grounding_event_id: result.event_id,
        grounding_choice: 'overridden',
      });
    });
    row.appendChild(keep);
  }

  box.appendChild(row);
  blockTranscript.appendChild(box);

  fallbackRow.style.display = 'flex';          // let the user type a correction instead
}

// ============================================================
// SAMPLE QUESTIONS
// ============================================================

document.querySelectorAll('.chip').forEach(chip => {
  chip.addEventListener('click', () => {
    handleTranscript(chip.dataset.q);
  });
});

// ============================================================
// N-BEST AGREEMENT (fallback uncertainty signal when the engine gives no score)
// ============================================================

// Mean word-overlap (Jaccard) between the top transcript and the other alternatives, 0..1.
// Returns null when the browser supplied only one alternative (nothing to compare).
function computeAgreement(alternatives) {
  if (!alternatives || alternatives.length < 2) return null;
  const words = t => new Set(t.toLowerCase().match(/[a-z0-9']+/g) || []);
  const top = words(alternatives[0]);
  let total = 0;
  for (let i = 1; i < alternatives.length; i++) {
    const other = words(alternatives[i]);
    const inter = [...top].filter(w => other.has(w)).length;
    const union = new Set([...top, ...other]).size || 1;
    total += inter / union;
  }
  return total / (alternatives.length - 1);
}

// ============================================================
// VOICE CAPTURE
// ============================================================

const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;

if (!SpeechRecognition) {
  micBtn.style.display = 'none';
  fallbackRow.style.display = 'flex';
  micHint.textContent = 'Voice capture isn\'t supported in this browser — type your question instead.';
} else {
  const recognition = new SpeechRecognition();
  recognition.lang = new URLSearchParams(location.search).get('lang') || 'en-IN';   // e.g. /?lang=en-US to test
  recognition.interimResults = false;
  recognition.maxAlternatives = NBEST;

  micBtn.addEventListener('click', () => {
    micBtn.classList.add('active');
    wave.classList.add('active');
    micHint.textContent = 'Listening…';
    setStatus('listening');
    recognition.start();
  });

  recognition.onresult = (event) => {
    const alt = event.results[0][0];
    const transcript = alt.transcript;

    // Some browsers return 0 when they cannot score the audio -> treat as "no score", not "0%".
    let confidence = alt.confidence > 0 ? alt.confidence : null;

    // TEST HOOK: open /?conf=0.4 to pretend every utterance scored 40% (handy for demos).
    const forced = parseFloat(new URLSearchParams(location.search).get('conf'));
    if (!Number.isNaN(forced)) confidence = forced;

    // N-best agreement: used only when the engine gives no score (e.g. Edge).
    const nbest = [...event.results[0]].map(a => a.transcript);
    const agreementAll = computeAgreement(nbest);
    const agreement = confidence === null ? agreementAll : null;
    currentAsr = {
      rawConfidence: alt.confidence,
      alternatives: [...event.results[0]].map(a => ({ transcript: a.transcript, confidence: a.confidence })),
      agreement: agreementAll,
    };

    // DEBUG: what the browser really returned (open DevTools > Console to see it).
    console.log('ASR raw', { transcript, rawConfidence: alt.confidence, confidence, alternatives: nbest.length, agreement });

    // Stage 2 gate: below the threshold -> do not call Gemini at all.
    if (confidence !== null && confidence < CONFIDENCE_THRESHOLD) {
      handleLowConfidence(transcript, confidence, 'confidence');
      return;
    }
    if (agreement !== null && agreement < AGREEMENT_THRESHOLD) {
      handleLowConfidence(transcript, agreement, 'agreement');
      return;
    }

    handleTranscript(transcript, confidence, 'voice', agreement);
  };

  recognition.onerror = () => {
    showError('Could not capture voice. Try again or type instead.');
  };

  recognition.onend = () => {
    micBtn.classList.remove('active');
    wave.classList.remove('active');
    if (!blockError.classList.contains('show') || errorLabel.textContent !== 'please repeat') {
      micHint.textContent = 'Tap the mic and ask something about the tables on the right.';
    }
  };
}

// ============================================================
// TEXT FALLBACK
// ============================================================

fallbackSend.addEventListener('click', () => {
  const text = fallbackInput.value.trim();
  if (text) handleTranscript(text);
});

fallbackInput.addEventListener('keydown', event => {
  if (event.key === 'Enter') {
    const text = fallbackInput.value.trim();
    if (text) handleTranscript(text);
  }
});

// ============================================================
// CONFIRM / DENY / REVISE
// ============================================================

btnNo.addEventListener('click', () => {
  confirmRow.style.display = 'none';
  reviseRow.style.display = 'flex';
  reviseInput.value = '';
  reviseInput.focus();
});

btnRevise.addEventListener('click', async () => {
  const correction = reviseInput.value.trim();
  if (!correction) return;

  try {
    const result = await postJSON('/revise-query/', {
      previous_sql: currentSQL,
      correction
    });

    currentSQL = result.sql;
    revisedQueryText.textContent = result.sql;
    styleBlock(blockRevised, revisedConfirmQ, result.query_type === 'write', 'That look right?');

    reviseRow.style.display = 'none';
    blockRevised.classList.add('show');

    await loadUsageMeter();

  } catch (err) {
    showError(err.message);
  }
});

btnYes.addEventListener('click', () => runQuery(''));
btnYes2.addEventListener('click', () => runQuery(reviseInput.value.trim()));

// ============================================================
// RUN DATABASE QUERY
// ============================================================

async function runQuery(correction) {
  btnYes.disabled = true;
  btnNo.disabled = true;

  setStatus('running');

  steps.forEach(step => {
    step.classList.remove('done', 'doing');
  });

  let i = 0;
  const stepTimer = setInterval(() => {
    if (i > 0) {
      steps[i - 1].classList.remove('doing');
      steps[i - 1].classList.add('done');
    }
    if (i < steps.length) {
      steps[i].classList.add('doing');
      i++;
    } else {
      clearInterval(stepTimer);
    }
  }, 350);

  try {
    const result = await postJSON('/run-query/', {
      sql: currentSQL,
      transcript: currentTranscript,
      correction
    });

    setTimeout(() => {
      steps.forEach(step => {
        step.classList.remove('doing');
        step.classList.add('done');
      });

      showResults(result.columns, result.rows, result.response_time_ms, result.query_type, result.visualization);
      setStatus('done');
    }, steps.length * 350 + 100);

  } catch (err) {
    clearInterval(stepTimer);
    showError(err.message);
  }
}

// ============================================================
// SHOW RESULTS
// ============================================================

function showResults(columns, rows, responseTimeMs = null, queryType = 'read', visualization = null) {
  currentColumns = columns;
  currentRows = rows;

  emptyResults.style.display = 'none';

  // ================= TASK 2 =================
  if (responseTimeMs !== null && responseTimeMs !== undefined) {
    const time = Number(responseTimeMs);
    if (!Number.isNaN(time)) {
      responseTimeHistory.push(time);
      if (responseTimeHistory.length > 10) responseTimeHistory.shift();
      renderResponseTimeChart();
    }
  }
  // ===========================================

  const table = document.createElement('table');
  table.className = 'results';

  table.innerHTML = `
    <thead>
      <tr>${columns.map(c => `<th>${formatHeader(c)}</th>`).join('')}</tr>
    </thead>
    <tbody>
      ${rows.map(r => `<tr>${r.map(v => `<td>${formatValue(v)}</td>`).join('')}</tr>`).join('')}
    </tbody>
  `;

  resultsArea.appendChild(table);

  const meta = document.createElement('div');
  meta.className = 'results-meta';

  let responseTimeText = '';
  if (responseTimeMs !== null && responseTimeMs !== undefined) {
    responseTimeText = `<span>Response time: ${Number(responseTimeMs).toFixed(2)} ms</span>`;
  }

  const countText = queryType === 'write'
    ? `<span>${rows[0] ? rows[0][1] : 0} row(s) affected</span>`
    : `<span>${rows.length} rows</span>`;
  meta.innerHTML = `${countText}${responseTimeText}`;
  resultsArea.appendChild(meta);

  downloadCsvBtn.style.display = (rows.length && queryType !== 'write') ? 'inline-block' : 'none';

  if (window.VoxVisualizer) {
    window.VoxVisualizer.render({
      sql: currentSQL,
      columns,
      rows,
      responseTimeMs,
      visualization,
    });
  }
}

// ============================================================
// CSV EXPORT
// ============================================================

function csvEscape(value) {
  const str = value === null || value === undefined ? '' : String(value);
  if (/[",\n]/.test(str)) return `"${str.replace(/"/g, '""')}"`;
  return str;
}

function buildCSV(columns, rows) {
  const lines = [columns.map(csvEscape).join(',')];
  rows.forEach(r => lines.push(r.map(csvEscape).join(',')));
  return lines.join('\r\n');
}

downloadCsvBtn.addEventListener('click', () => {
  if (!currentRows.length) return;
  const csv = buildCSV(currentColumns, currentRows);
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `voxquery-results-${Date.now()}.csv`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
});

// ============================================================
// COPY SQL
// ============================================================

document.getElementById('copyBtn').addEventListener('click', () => {
  navigator.clipboard.writeText(currentSQL);

  const btn = document.getElementById('copyBtn');
  btn.textContent = 'Copied';
  setTimeout(() => {
    btn.textContent = 'Copy';
  }, 1200);
});