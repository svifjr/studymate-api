'use strict';

/* StudyMate interface. One page, no framework: state, fetch, render, repeat. */

const state = {
  config: null,
  lang: 'ar',
  token: localStorage.getItem('sm_token') || '',
  user: null,
  home: null,
  docs: [],
  subjects: [],
  focus: null,
  model: null,
  route: 'home',
  tutor: { messages: [], scope: '', answerLang: '', busy: false },
  quiz: { docId: null, data: null, index: 0, answers: [], chosen: null, done: false, busy: false, attempt: null },
  sheets: [],
  upload: null,
  langMenu: false,
  duration: 25,
  planExpanded: false,
  timerId: null,
  toast: '',
  toastTimer: null,
};

const ERROR_KEYS = {
  unauthorized: 'error_unauthorized',
  invalid_credentials: 'error_credentials',
  email_taken: 'error_email_taken',
  not_a_pdf: 'error_not_pdf',
  file_too_large: 'error_too_large',
  empty_upload: 'error_not_pdf',
  no_ready_documents: 'error_no_documents',
  subject_exists: 'error_subject_exists',
  subject_not_found: 'error_not_found',
  document_not_found: 'error_not_found',
  document_not_ready: 'error_document_not_ready',
  document_has_no_text: 'error_quiz_not_possible',
  quiz_not_possible: 'error_quiz_not_possible',
  too_many_files: 'error_too_many_files',
  ollama_not_running: 'error_model_off',
  model_not_pulled: 'error_model_off',
  network: 'error_network',
};

class ApiError extends Error {
  constructor(code, message, details) {
    super(message || code);
    this.code = code;
    this.details = details;
  }
}

/* ---------- language helpers ---------- */

function t(key, vars) {
  const table = (state.config && state.config.strings[state.lang]) || {};
  const fallback = (state.config && state.config.strings[state.config.default_language]) || {};
  let text = table[key] != null ? table[key] : fallback[key] != null ? fallback[key] : key;
  if (vars) {
    Object.keys(vars).forEach((name) => {
      text = text.split('{' + name + '}').join(String(vars[name]));
    });
  }
  return text;
}

const AR_DIGITS = ['٠', '١', '٢', '٣', '٤', '٥', '٦', '٧', '٨', '٩'];

function n(value) {
  const text = String(value);
  if (state.lang !== 'ar') return text;
  return text.replace(/[0-9]/g, (digit) => AR_DIGITS[Number(digit)]);
}

function esc(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function dir() {
  return state.lang === 'ar' ? 'rtl' : 'ltr';
}

function fmtTime(totalSeconds) {
  const safe = Math.max(0, Math.round(totalSeconds));
  const minutes = Math.floor(safe / 60);
  const seconds = safe % 60;
  return String(minutes).padStart(2, '0') + ':' + String(seconds).padStart(2, '0');
}

function errText(error) {
  const key = ERROR_KEYS[error && error.code];
  return key ? t(key) : (error && error.message) || t('error_generic');
}

function toast(message) {
  state.toast = message;
  renderLayer();
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => {
    state.toast = '';
    renderLayer();
  }, 4200);
}

/* ---------- api ---------- */

async function api(path, options) {
  const opts = options || {};
  const headers = {};
  if (state.token) headers.Authorization = 'Bearer ' + state.token;
  let body;
  if (opts.form) {
    body = opts.form;
  } else if (opts.body !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(opts.body);
  }
  let response;
  try {
    response = await fetch(path, { method: opts.method || 'GET', headers, body });
  } catch (error) {
    throw new ApiError('network', t('error_network'));
  }
  if (response.status === 204) return null;
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    data = null;
  }
  if (!response.ok) {
    const payload = (data && data.error) || {};
    if (response.status === 401 && state.token) {
      signOutLocal();
      if (state.route !== 'welcome') {
        state.route = 'welcome';
        render();
      }
    }
    throw new ApiError(payload.code || 'generic', payload.message, payload.details);
  }
  return data;
}

function offsetMinutes() {
  return -new Date().getTimezoneOffset();
}

/* ---------- boot ---------- */

async function boot() {
  try {
    state.config = await api('/ui/config', {});
  } catch (error) {
    document.getElementById('app').innerHTML =
      '<div class="empty" style="margin:40px auto;max-width:420px"><h3>StudyMate</h3><p>' +
      'Could not reach the app. Start it with <code>uvicorn app.main:app</code> and reload.</p></div>';
    return;
  }
  const saved = localStorage.getItem('sm_lang');
  const browser = (navigator.language || 'en').slice(0, 2);
  const known = state.config.languages.map((item) => item.code);
  state.lang = saved && known.includes(saved) ? saved : known.includes(browser) ? browser : state.config.default_language;
  if (state.token) {
    try {
      state.user = await api('/auth/me');
    } catch (error) {
      state.user = null;
    }
  }
  // Reloading keeps the screen you were on instead of dropping you at home.
  const wanted = (location.hash || '').replace('#/', '');
  const screens = ['home', 'focus', 'tutor', 'quiz'];
  await go(state.user ? (screens.includes(wanted) ? wanted : 'home') : 'welcome');
}

/* ---------- navigation ---------- */

async function go(route) {
  state.route = route;
  state.langMenu = false;
  state.sheets = [];
  if (state.user && location.hash !== '#/' + route) {
    history.replaceState(null, '', '#/' + route);
  }
  if (state.user) {
    if (route === 'home') await loadHome();
    if (route === 'focus') await loadFocus();
    if (route === 'tutor') await loadTutorData();
    if (route === 'quiz') await loadQuizData();
  }
  render();
}

async function loadHome() {
  try {
    const [home, docs] = await Promise.all([api('/study/home?utc_offset_minutes=' + offsetMinutes()), api('/documents')]);
    state.home = home;
    state.subjects = home.subjects;
    state.docs = docs;
  } catch (error) {
    toast(errText(error));
  }
}

async function loadFocus() {
  try {
    state.focus = await api('/focus/today?utc_offset_minutes=' + offsetMinutes());
    const active = state.focus.active;
    if (active && active.remaining_seconds === 0 && !active.paused) {
      await completeSession();
    }
  } catch (error) {
    toast(errText(error));
  }
}

async function loadTutorData() {
  try {
    const docs = await api('/documents');
    state.docs = docs;
  } catch (error) {
    toast(errText(error));
  }
}

async function loadQuizData() {
  try {
    const docs = await api('/documents');
    state.docs = docs;
    if (state.quiz.docId == null) {
      const ready = docs.filter((doc) => doc.status === 'ready');
      state.quiz.docId = ready.length ? ready[0].id : null;
    }
  } catch (error) {
    toast(errText(error));
  }
}

function signOutLocal() {
  state.token = '';
  state.user = null;
  localStorage.removeItem('sm_token');
}

/* ---------- render ---------- */

function render() {
  const app = document.getElementById('app');
  document.documentElement.lang = state.lang;
  document.documentElement.dir = dir();
  document.body.dataset.screen = state.user ? state.route : 'welcome';
  if (!state.user) {
    app.innerHTML = viewWelcome();
  } else {
    app.innerHTML = viewShell(state.route);
  }
  renderLayer();
  afterRender();
}

function renderLayer() {
  const layer = document.getElementById('layer');
  const app = document.getElementById('app');
  if (app) app.inert = state.sheets.length > 0 || state.langMenu;
  let html = '';
  if (state.langMenu) html += viewLangMenu();
  html += '<button class="lang-pill' + (state.user ? ' in-app' : '') + (document.body.dataset.screen === 'focus' || !state.user ? ' on-dark' : '') +
    '" data-act="lang-toggle" aria-label="' + esc(t('language')) + '">' +
    '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8">' +
    '<circle cx="12" cy="12" r="9"></circle>' +
    '<ellipse cx="12" cy="12" rx="4" ry="9"></ellipse>' +
    '<path d="M3.4 9h17.2M3.4 15h17.2"></path></svg>' +
    esc((state.config.languages.find((item) => item.code === state.lang) || {}).native || 'English') +
    '<span class="caret" aria-hidden="true">▾</span></button>';
  state.sheets.forEach((sheet) => {
    html += viewSheet(sheet);
  });
  if (state.toast) html += '<div class="toast">' + esc(state.toast) + '</div>';
  layer.innerHTML = html;
}

function viewLangMenu() {
  const items = state.config.languages
    .map(
      (language) =>
        '<button data-act="lang-set" data-lang="' + language.code + '"' +
        (language.code === state.lang ? ' class="active"' : '') + '>' +
        esc(language.native) + '</button>'
    )
    .join('');
  return '<div class="lang-menu">' + items + '</div>';
}

/* ---------- welcome ---------- */

function welcomeArt() {
  return (
    '<svg viewBox="0 0 334 300" aria-hidden="true">' +
    '<circle cx="167" cy="150" r="140" fill="#4C50E0"></circle>' +
    '<rect x="72" y="98" width="190" height="130" rx="16" fill="#FFFFFF" transform="rotate(-8 167 163)"></rect>' +
    '<rect x="80" y="92" width="190" height="130" rx="16" fill="#FFB020" transform="rotate(5 175 157)"></rect>' +
    '<g stroke="#151833" stroke-width="8" stroke-linecap="round" fill="none" transform="rotate(5 175 157)">' +
    '<path d="M112 130h126M112 156h96M112 182h112"></path></g>' +
    '<circle cx="266" cy="72" r="30" fill="#FFFFFF"></circle>' +
    '<path d="M253 72l9 9 17-18" stroke="#3B3FD8" stroke-width="7" fill="none" stroke-linecap="round" stroke-linejoin="round"></path>' +
    '</svg>'
  );
}

function viewWelcome() {
  return (
    '<div class="welcome">' +
    '<div class="welcome-inner">' +
    '<div class="brand" style="color:#fff">Studymate</div>' +
    '<div class="welcome-split">' +
    '<div class="welcome-copy">' +
    '<h1>' + esc(t('welcome_headline')) + '</h1>' +
    '<p>' + esc(t('welcome_sub')) + '</p>' +
    '<div class="welcome-actions">' +
    '<button class="btn btn-accent" data-act="auth-open" data-mode="signup">' + esc(t('welcome_start')) + '</button>' +
    '<button class="btn btn-ghost-light" data-act="auth-open" data-mode="login">' + esc(t('welcome_have_account')) + '</button>' +
    '</div></div>' +
    '<div class="welcome-art">' + welcomeArt() + '</div>' +
    '</div></div>' +
    '<div class="welcome-foot">' +
    '<span>' + esc(t('footer_note')) + ' · <a href="/docs">' + esc(t('api_docs')) + '</a></span>' +
    '<button class="btn btn-quiet" style="color:#fff" data-act="open-model">' + esc(t('model_open')) + '</button>' +
    '</div></div>'
  );
}

/* ---------- shell ---------- */

const NAV = [
  ['home', 'nav_home', '⌂'],
  ['focus', 'nav_focus', '◔'],
  ['tutor', 'nav_tutor', '✎'],
  ['quiz', 'nav_quiz', '✓'],
];

function viewShell(route) {
  const links = NAV.map(
    ([key, label, icon]) =>
      '<a href="#/' + key + '" class="nav-link' + (route === key ? ' active' : '') + '" data-nav="' + key + '">' +
      '<span class="nav-dot"></span>' + esc(t(label)) + '</a>'
  ).join('');
  const tabs = NAV.map(
    ([key, label, icon]) =>
      '<a href="#/' + key + '" class="' + (route === key ? 'active' : '') + '" data-nav="' + key + '">' +
      '<span class="tab-ico">' + icon + '</span>' + esc(t(label)) + '</a>'
  ).join('');
  const sidebar =
    '<aside class="sidebar"><div class="brand brand-sm">Studymate</div>' + links +
    '<div class="sidebar-foot">' +
    '<div class="sidebar-user">' + esc(t('signed_in_as')) + '<br>' + esc(state.user.email) + '</div>' +
    '<select class="select" id="lang-select" aria-label="' + esc(t('language')) + '">' +
    state.config.languages.map((language) =>
      '<option value="' + language.code + '"' + (language.code === state.lang ? ' selected' : '') + '>' +
      esc(language.native) + '</option>').join('') +
    '</select>' +
    '<button class="btn btn-quiet" data-act="open-model">' + esc(t('model_open')) + '</button>' +
    '<button class="btn btn-quiet" data-act="logout">' + esc(t('sign_out')) + '</button>' +
    '</div></aside>';
  let screen = '';
  if (route === 'home') screen = viewHome();
  else if (route === 'focus') screen = viewFocus();
  else if (route === 'tutor') screen = viewTutor();
  else if (route === 'quiz') screen = viewQuiz();
  return (
    '<div class="shell">' + sidebar +
    '<main class="main">' + screen + '</main>' +
    '<nav class="tabbar">' + tabs + '</nav>' +
    '</div>'
  );
}

/* ---------- home ---------- */

function taskTitle(task) {
  if (task.kind === 'focus') return t('task_focus');
  if (task.kind === 'ask') return t('task_ask', { target: n(task.target), doc: task.document_name || '' });
  if (task.kind === 'quiz') return t('task_quiz', { doc: task.document_name || '' });
  if (task.kind === 'upload') return t('task_upload');
  if (task.kind === 'waiting') return t('task_waiting');
  return '';
}

function viewHome() {
  if (!state.home) return '<div class="home"><p class="greeting">' + esc(t('loading')) + '</p></div>';
  const plan = state.home.plan;
  const percent = plan.total ? Math.round((plan.done / plan.total) * 100) : 0;
  const phone = window.matchMedia('(max-width: 859px)').matches;
  const hidden = phone && !state.planExpanded ? Math.max(0, plan.tasks.length - 3) : 0;
  const visibleTasks = hidden ? plan.tasks.slice(0, 3) : plan.tasks;
  const tasks = visibleTasks
    .map(
      (task) =>
        '<div class="plan-task' + (task.done ? ' done' : '') + '">' +
        '<span class="tick">' + (task.done ? '✓' : '') + '</span>' +
        '<span class="task-title">' + esc(taskTitle(task)) + '</span>' +
        '<span class="task-count">' + (task.done ? esc(t('task_done')) : esc(t('task_progress', { progress: n(task.progress), target: n(task.target) }))) + '</span>' +
        '</div>'
    )
    .join('');
  const subjects = state.subjects
    .map((subject) => {
      const score = subject.accuracy == null
        ? '<div class="subject-score">—<small>' + esc(t('subject_no_quiz')) + '</small></div>'
        : '<div class="subject-score">' + esc(t('subject_accuracy', { n: n(subject.accuracy) })) +
          '<small>' + esc(subject.document_count === 1
            ? t('subject_docs_one')
            : t('subject_docs', { n: n(subject.document_count) })) + '</small></div>';
      return (
        '<button class="subject" data-act="subject-open" data-id="' + subject.id + '">' +
        '<span class="subject-initial tone-' + subject.color + '">' + esc(subject.initial) + '</span>' +
        '<span class="subject-body">' +
        '<span class="subject-name" dir="auto">' + esc(subject.name) + '</span>' +
        '<span class="subject-lesson" dir="auto">' + esc(subject.lesson || t('subject_no_lesson')) + '</span>' +
        '</span>' + score + '</button>'
      );
    })
    .join('');
  const emptyBlock = state.subjects.length
    ? ''
    : '<div class="empty"><h3>' + esc(t('subjects_empty_title')) + '</h3><p>' + esc(t('subjects_empty_body')) + '</p>' +
      '<button class="btn btn-primary" data-act="open-subject">' + esc(t('add_subject')) + '</button></div>';
  const hour = new Date().getHours();
  const greeting = hour < 15 ? t('greet_morning') : t('greet_evening');
  return (
    '<div class="home">' +
    '<div><div class="greeting">' + esc(greeting) + '</div><h1>' + esc(t('home_headline')) + '</h1></div>' +
    '<div class="plan-card">' +
    '<div class="plan-main">' +
    '<div class="plan-label">' + esc(t('plan_title')) + '</div>' +
    '<div class="plan-count">' + esc(t('plan_progress', { done: n(plan.done), total: n(plan.total) })) + '</div>' +
    '<div class="plan-bar"><span style="width:' + percent + '%"></span></div>' +
    '<button class="btn btn-white" data-act="plan-continue">' + esc(t('plan_continue')) + '</button>' +
    '</div>' +
    '<div class="plan-tasks">' + tasks +
    (phone && plan.tasks.length > 3
      ? '<button class="plan-more" data-act="plan-toggle">' +
        esc(state.planExpanded ? t('plan_show_less') : t('plan_show_more', { n: n(plan.tasks.length - 3) })) +
        '</button>'
      : '') +
    '</div>' +
    '</div>' +
    '<div class="section-head"><h2>' + esc(t('subjects_title')) + '</h2>' +
    '<div class="section-actions">' +
    '<button class="btn btn-ghost btn-sm" data-act="open-subject">+ ' + esc(t('add_subject')) + '</button>' +
    '<button class="btn btn-primary btn-sm" data-act="open-library">+ ' + esc(t('add_document')) + '</button>' +
    '</div></div>' +
    emptyBlock +
    '<div class="subject-list">' + subjects + '</div>' +
    '</div>'
  );
}

/* ---------- focus ---------- */

const RING_R = 132;
const RING_C = 2 * Math.PI * RING_R;

function viewFocus() {
  const focus = state.focus;
  const active = focus && focus.active;
  const completed = focus ? focus.completed_today : 0;
  const target = focus ? focus.target : 4;
  const planned = active ? active.planned_seconds : state.duration * 60;
  const remaining = active ? active.remaining_seconds : state.duration * 60;
  const offset = planned ? RING_C * (1 - remaining / planned) : 0;
  const sessionNumber = Math.min(completed + 1, target);
  const label = (active && active.label) || t('focus_idle_sub');
  const ring =
    '<div class="focus-ring" id="ring">' +
    '<svg viewBox="0 0 300 300" aria-hidden="true">' +
    '<circle class="track" cx="150" cy="150" r="' + RING_R + '"></circle>' +
    '<circle class="value" id="ring-value" cx="150" cy="150" r="' + RING_R + '"' +
    ' stroke-dasharray="' + RING_C.toFixed(1) + '" stroke-dashoffset="' + offset.toFixed(1) + '"></circle>' +
    '</svg>' +
    '<div class="ring-center">' +
    '<div class="ring-time ltr" id="ring-time">' + n(fmtTime(remaining)) + '</div>' +
    '<div class="ring-sub">' + esc(t('focus_session_of', { n: n(sessionNumber), total: n(target) })) + '</div>' +
    '</div></div>';

  const note =
    '<div class="focus-note"><span>' + esc(t('focus_break_title')) + '</span>' +
    '<strong>' + esc(t('focus_break_body')) + '</strong></div>';

  let actions;
  if (active) {
    actions =
      '<div class="focus-actions">' +
      '<button class="btn btn-accent" data-act="' + (active.paused ? 'focus-resume' : 'focus-pause') + '">' +
      esc(active.paused ? t('focus_resume') : t('focus_pause')) + '</button>' +
      '<button class="btn btn-ghost-light" data-act="focus-end">' + esc(t('focus_end')) + '</button>' +
      '</div>';
  } else {
    const durations = [25, 45, 50]
      .map(
        (minutes) =>
          '<button class="duration' + (state.duration === minutes ? ' active' : '') + '" data-act="focus-duration" data-min="' + minutes + '">' +
          esc(t('focus_minutes', { n: n(minutes) })) + '</button>'
      )
      .join('');
    actions =
      '<div class="focus-actions">' +
      '<div class="focus-durations">' + durations + '</div>' +
      '<button class="btn btn-accent" data-act="focus-start">' + esc(t('focus_start')) + '</button>' +
      (completed
        ? '<div class="focus-note"><span>' + esc(t('focus_done_title')) + '</span><strong>' +
          esc(t('focus_done_body', { n: n(completed) })) + '</strong></div>'
        : '') +
      '</div>';
  }

  return (
    '<div class="focus">' +
    '<div class="focus-head"><h1>' + esc(t('focus_title')) + '</h1><p>' + esc(label) + '</p></div>' +
    ring + '<div class="focus-side">' + note + actions + '</div>' +
    '<div class="focus-sessions"><strong>' + esc(t('focus_today')) + '</strong>' +
    (focus && focus.sessions.length
      ? focus.sessions
          .map(
            (session) =>
              '<span>' + (session.completed ? '✓ ' : '· ') + n(fmtTime(session.planned_seconds)) + '</span>'
          )
          .join('')
      : '<span>' + esc(t('focus_none_today')) + '</span>') +
    '</div>' +
    '<a href="#/home" data-nav="home">' + esc(t('focus_back_home')) + '</a>' +
    '</div>'
  );
}

function updateRing() {
  const active = state.focus && state.focus.active;
  const ringValue = document.getElementById('ring-value');
  const ringTime = document.getElementById('ring-time');
  if (!active || !ringValue || !ringTime) return;
  const planned = active.planned_seconds || 1;
  const offset = RING_C * (1 - active.remaining_seconds / planned);
  ringValue.setAttribute('stroke-dashoffset', offset.toFixed(1));
  ringTime.textContent = n(fmtTime(active.remaining_seconds));
}

function startTick() {
  if (state.timerId) return;
  state.timerId = setInterval(() => {
    const active = state.focus && state.focus.active;
    if (!active || active.paused) return stopTick();
    active.remaining_seconds = Math.max(0, active.remaining_seconds - 1);
    active.elapsed_seconds += 1;
    updateRing();
    if (active.remaining_seconds === 0) {
      stopTick();
      completeSession();
    }
  }, 1000);
}

function stopTick() {
  if (state.timerId) {
    clearInterval(state.timerId);
    state.timerId = null;
  }
}

async function completeSession() {
  const active = state.focus && state.focus.active;
  if (!active) return;
  try {
    state.focus = await api('/focus/sessions/' + active.id + '/complete?utc_offset_minutes=' + offsetMinutes(), { method: 'POST' });
    toast(t('focus_done_title'));
  } catch (error) {
    toast(errText(error));
  }
  render();
}

/* ---------- tutor ---------- */

function splitFormula(text) {
  const lines = String(text || '').split('\n');
  const index = lines.findIndex((line) => {
    const trimmed = line.trim();
    if (!trimmed || trimmed.length > 70) return false;
    return /[=×÷√±≈]/.test(trimmed) && /[0-9A-Za-z\u0600-\u06FF]/.test(trimmed);
  });
  if (index < 0) return { body: String(text || ''), formula: '' };
  return {
    body: lines.filter((_, position) => position !== index).join('\n').trim(),
    formula: lines[index].trim(),
  };
}

function viewAnswer(message) {
  const data = message.data || {};
  const parts = splitFormula(message.text);
  let html = '<div class="bubble bot"><div dir="auto">' + esc(parts.body) + '</div>';
  if (parts.formula) html += '<div class="formula">' + esc(parts.formula) + '</div>';
  const citations = data.citations || [];
  if (citations.length) {
    html +=
      '<div class="sources"><div class="sources-label">' + esc(t('sources')) + '</div>' +
      citations
        .map(
          (citation) =>
            '<div class="source">' +
            '<b dir="auto">' + esc(citation.document_name) + '</b> · ' + esc(t('page_short', { n: n(citation.page) })) +
            '<div class="source-text" dir="auto">' + esc(citation.snippet) + '</div>' +
            '</div>'
        )
        .join('') +
      '</div>';
  }
  html += '</div>';
  if (data.translation === 'unavailable') {
    html +=
      '<div class="notice warn"><strong>' + esc(t('translation_missing_title')) + '</strong>' +
      '<span>' + esc(t('translation_missing_body')) + '</span>' +
      '<button class="btn btn-accent btn-sm" data-act="open-model">' + esc(t('enable_model')) + '</button></div>';
  } else if (data.translation === 'model') {
    html += '<div class="notice ok">' + esc(t('translation_done')) + '</div>';
  }
  return html;
}

function viewTutor() {
  const ready = state.docs.filter((doc) => doc.status === 'ready');
  const scopeOptions =
    '<option value="">' + esc(t('scope_all')) + '</option>' +
    ready
      .map(
        (doc) =>
          '<option value="' + doc.id + '"' + (String(doc.id) === String(state.tutor.scope) ? ' selected' : '') + '>' +
          esc(doc.filename) + '</option>'
      )
      .join('');
  const languageOptions =
    '<option value="">' + esc(t('same_as_document')) + '</option>' +
    state.config.languages
      .map(
        (language) =>
          '<option value="' + language.code + '"' + (language.code === state.tutor.answerLang ? ' selected' : '') + '>' +
          esc(language.native) + '</option>'
      )
      .join('');
  const head =
    '<div class="tutor-head"><div><h1>' + esc(t('tutor_title')) + '</h1><p>' + esc(t('tutor_sub')) + '</p></div>' +
    '<div class="tutor-controls">' +
    '<select class="select" id="scope" aria-label="' + esc(t('tutor_title')) + '">' + scopeOptions + '</select>' +
    '<select class="select" id="answer-lang" aria-label="' + esc(t('answer_language')) + '">' + languageOptions + '</select>' +
    '</div></div>';

  if (!ready.length) {
    return (
      '<div class="tutor">' + head +
      '<div class="empty"><h3>' + esc(t('tutor_no_docs')) + '</h3>' +
      '<button class="btn btn-primary" data-act="open-library">' + esc(t('add_document')) + '</button></div></div>'
    );
  }

  const thread =
    state.tutor.messages.length === 0
      ? '<div class="empty"><p>' + esc(t('tutor_empty')) + '</p></div>'
      : state.tutor.messages
          .map((message) =>
            message.role === 'user'
              ? '<div class="bubble user" dir="auto">' + esc(message.text) + '</div>'
              : viewAnswer(message)
          )
          .join('');

  const chips = state.tutor.busy
    ? ''
    : '<div class="chips">' +
      '<button class="chip" data-act="chip" data-chip="example">' + esc(t('chip_example')) + '</button>' +
      '<button class="chip" data-act="chip" data-chip="quiz">' + esc(t('chip_quiz')) + '</button></div>';

  const busy = state.tutor.busy
    ? '<div class="bubble bot">' + esc(t('thinking')) + '</div>'
    : '';

  return (
    '<div class="tutor">' + head +
    '<div class="thread" id="thread">' + thread + busy + chips + '</div>' +
    '<form class="composer" id="composer">' +
    '<input id="question" dir="auto" placeholder="' + esc(t('tutor_placeholder')) + '" autocomplete="off" aria-label="' + esc(t('tutor_placeholder')) + '">' +
    '<button class="btn btn-primary" type="submit"' + (state.tutor.busy ? ' disabled' : '') + '>' + esc(t('send')) + '</button>' +
    '</form></div>'
  );
}

async function sendQuestion(text) {
  const question = String(text || '').trim();
  if (question.length < 3) return toast(t('error_question_short'));
  const ready = state.docs.filter((doc) => doc.status === 'ready');
  if (!ready.length) return toast(t('error_no_documents'));
  state.tutor.messages.push({ role: 'user', text: question });
  state.tutor.busy = true;
  render();
  const body = { question };
  if (state.tutor.scope) body.document_ids = [Number(state.tutor.scope)];
  if (state.tutor.answerLang) body.answer_language = state.tutor.answerLang;
  try {
    const data = await api('/ask', { method: 'POST', body });
    state.tutor.messages.push({ role: 'bot', text: data.answer, data });
  } catch (error) {
    state.tutor.messages.push({ role: 'bot', text: errText(error), data: { grounded: false } });
  } finally {
    state.tutor.busy = false;
    render();
  }
}

/* ---------- quiz ---------- */

function viewQuiz() {
  const ready = state.docs.filter((doc) => doc.status === 'ready');
  const quiz = state.quiz;
  if (!ready.length) {
    return (
      '<div class="quiz"><div class="quiz-head"><span>' + esc(t('quiz_title')) + '</span></div>' +
      '<div class="empty"><h3>' + esc(t('quiz_no_docs')) + '</h3>' +
      '<button class="btn btn-primary" data-act="open-library">' + esc(t('add_document')) + '</button></div></div>'
    );
  }

  if (!quiz.data) {
    const picks = ready
      .map(
        (doc) =>
          '<button class="doc-pick' + (String(doc.id) === String(quiz.docId) ? ' active' : '') +
          '" data-act="quiz-pick" data-id="' + doc.id + '" dir="auto">' + esc(doc.filename) + '</button>'
      )
      .join('');
    return (
      '<div class="quiz"><div class="quiz-head"><span>' + esc(t('quiz_title')) + '</span></div>' +
      '<h2 class="quiz-question">' + esc(t('quiz_pick_doc')) + '</h2>' +
      '<div class="quiz-docs">' + picks + '</div>' +
      '<button class="btn btn-primary" data-act="quiz-start"' + (quiz.busy ? ' disabled' : '') + '>' +
      esc(quiz.busy ? t('quiz_generating') : t('quiz_start')) + '</button></div>'
    );
  }

  const total = quiz.data.questions.length;
  if (quiz.done) {
    const attempt = quiz.attempt || { correct_count: 0, question_count: total };
    return (
      '<div class="quiz"><div class="quiz-head"><span>' + esc(t('quiz_title')) + '</span>' +
      '<span class="muted" dir="auto">' + esc(quiz.data.document_name) + '</span></div>' +
      '<div class="quiz-result"><div class="greeting">' + esc(t('quiz_score_title')) + '</div>' +
      '<div class="score ltr">' + esc(t('quiz_score', { correct: n(attempt.correct_count), total: n(attempt.question_count) })) + '</div>' +
      '<button class="btn btn-primary" data-act="quiz-again">' + esc(t('quiz_again')) + '</button></div></div>'
    );
  }

  const question = quiz.data.questions[quiz.index];
  const answered = quiz.chosen != null;
  const options = question.options
    .map((option, position) => {
      let className = 'option';
      if (answered) {
        if (position === question.correct_index) className += ' correct';
        else if (position === quiz.chosen) className += ' wrong';
        else className += ' dim';
      }
      return (
        '<button class="' + className + '" data-act="quiz-answer" data-i="' + position + '" dir="auto"' +
        (answered ? ' disabled' : '') + '>' + esc(option) + '</button>'
      );
    })
    .join('');
  const explain = answered
    ? '<div class="explain"><strong>' +
      esc(quiz.chosen === question.correct_index ? t('quiz_correct') : t('quiz_wrong')) +
      '</strong><span dir="auto">' + esc(question.explanation) + '</span>' +
      '<span class="from">' + esc(t('quiz_from_page', { n: n(question.page) })) + ' · ' + esc(question.document_name) + '</span></div>'
    : '';
  const next = answered
    ? '<button class="btn btn-primary quiz-next" data-act="quiz-next">' +
      esc(quiz.index + 1 >= total ? t('quiz_finish') : t('quiz_next')) + '</button>'
    : '';
  return (
    '<div class="quiz">' +
    '<div class="quiz-head"><span dir="auto">' + esc(quiz.data.document_name) + '</span>' +
    '<span class="muted">' + esc(t('quiz_question_of', { n: n(quiz.index + 1), total: n(total) })) + '</span></div>' +
    '<div class="quiz-bar"><span style="width:' + Math.round(((quiz.index + 1) / total) * 100) + '%"></span></div>' +
    '<h2 class="quiz-question" dir="auto">' + esc(question.question) + '</h2>' +
    '<div class="quiz-options">' + options + '</div>' + explain + next +
    '</div>'
  );
}

async function startQuiz() {
  if (!state.quiz.docId) return;
  state.quiz.busy = true;
  render();
  try {
    const data = await api('/quiz', {
      method: 'POST',
      body: { document_id: Number(state.quiz.docId), question_count: 5 },
    });
    state.quiz.data = data;
    state.quiz.index = 0;
    state.quiz.answers = [];
    state.quiz.chosen = null;
    state.quiz.done = false;
    state.quiz.attempt = null;
  } catch (error) {
    toast(errText(error));
  } finally {
    state.quiz.busy = false;
    render();
  }
}

async function submitQuiz() {
  const quiz = state.quiz;
  try {
    const attempt = await api('/quiz/attempts', {
      method: 'POST',
      body: {
        document_id: Number(quiz.docId),
        seed: quiz.data.seed,
        question_count: quiz.data.questions.length,
        answers: quiz.answers,
      },
    });
    quiz.attempt = attempt;
    quiz.done = true;
  } catch (error) {
    toast(errText(error));
  }
  render();
}

/* ---------- sheets ---------- */

function openSheet(sheet) {
  state.sheets = [sheet];
  renderLayer();
  afterRender();
}

function closeSheets() {
  state.sheets = [];
  renderLayer();
}

function viewSheet(sheet) {
  let body = '';
  let title = '';
  if (sheet.kind === 'auth') {
    title = sheet.mode === 'signup' ? t('auth_signup_title') : t('auth_login_title');
    body =
      '<div class="tabs">' +
      '<button class="' + (sheet.mode === 'signup' ? 'active' : '') + '" data-act="auth-tab" data-mode="signup">' + esc(t('tab_signup')) + '</button>' +
      '<button class="' + (sheet.mode === 'login' ? 'active' : '') + '" data-act="auth-tab" data-mode="login">' + esc(t('tab_login')) + '</button>' +
      '</div>' +
      '<form id="auth-form" class="field" novalidate>' +
      '<div class="field"><label for="auth-email">' + esc(t('email')) + '</label>' +
      '<input class="input ltr" id="auth-email" type="email" autocomplete="email" required></div>' +
      '<div class="field"><label for="auth-password">' + esc(t('password')) + '</label>' +
      '<input class="input ltr" id="auth-password" type="password" autocomplete="current-password" minlength="8" required></div>' +
      '<div class="form-hint">' + esc(t('password_hint')) + '</div>' +
      '<div class="form-error hidden" id="auth-error"></div>' +
      '<button class="btn btn-primary btn-block" type="submit">' +
      esc(sheet.mode === 'signup' ? t('create_account') : t('sign_in')) + '</button>' +
      '</form>';
  } else if (sheet.kind === 'library') {
    title = t('library_title');
    const subjectOptions =
      '<option value="">' + esc(t('subject_none')) + '</option>' +
      state.subjects
        .map(
          (subject) =>
            '<option value="' + subject.id + '"' + (String(subject.id) === String(sheet.subjectId) ? ' selected' : '') + '>' +
            esc(subject.name) + '</option>'
        )
        .join('');
    const rows = state.docs.length
      ? state.docs
          .map(
            (doc) =>
              '<div class="doc-row"><div class="doc-name"><b>' + esc(doc.filename) + '</b>' +
              '<span class="doc-meta">' + esc(t('pages', { n: n(doc.page_count) })) + ' · ' +
              esc(t('chunks', { n: n(doc.chunk_count) })) + '</span></div>' +
              '<span class="status ' + doc.status + '">' + esc(t('status_' + doc.status)) + '</span>' +
              '<button class="btn btn-quiet btn-sm" data-act="delete-doc" data-id="' + doc.id + '">' + esc(t('delete')) + '</button>' +
              '</div>'
          )
          .join('')
      : '<div class="form-hint">' + esc(t('docs_empty')) + '</div>';
    body =
      '<form id="upload-form" class="field">' +
      '<div class="field"><label for="upload-file">' + esc(t('library_upload_title')) + '</label>' +
      '<button type="button" class="btn btn-ghost btn-block" id="upload-label" data-act="pick-file">' + esc(t('choose_file')) + '</button>' +
      '<input class="file-input file-hidden" id="upload-file" type="file" accept="application/pdf,.pdf" multiple></div>' +
      '<div class="form-hint">' + esc(t('upload_batch_hint')) + '</div>' +
      '<div class="field"><label for="upload-subject">' + esc(t('subject_pick')) + '</label>' +
      '<select class="select" id="upload-subject" style="max-width:none">' + subjectOptions + '</select></div>' +
      '<div class="form-error hidden" id="upload-error"></div>' +
      '<button class="btn btn-primary btn-block" type="submit" id="upload-btn">' + esc(t('upload_button')) + '</button>' +
      '</form>' + viewUploadResults() +
      '<div class="section-head"><h2>' + esc(t('docs_title')) + '</h2></div>' + rows;
  } else if (sheet.kind === 'subject') {
    title = t('new_subject_title');
    body =
      '<form id="subject-form" class="field">' +
      '<div class="field"><label for="subject-name">' + esc(t('add_subject')) + '</label>' +
      '<input class="input" id="subject-name" maxlength="60" placeholder="' + esc(t('new_subject_name')) + '" required></div>' +
      '<div class="form-error hidden" id="subject-error"></div>' +
      '<button class="btn btn-primary btn-block" type="submit">' + esc(t('save')) + '</button>' +
      '</form>';
  } else if (sheet.kind === 'model') {
    title = t('model_title');
    const status = state.model;
    const enabled = status && status.mode === 'local_model';
    const stateLine = status
      ? '<div class="model-state"><span class="dot ' + (enabled ? 'on' : 'off') + '"></span>' +
        esc(enabled ? t('model_on', { model: status.model || '' }) : t('model_off')) + '</div>'
      : '<div class="model-state"><span class="dot"></span>' + esc(t('loading')) + '</div>';
    const detail = status
      ? '<div class="form-hint">' + esc(enabled ? (status.reason === 'ready' ? t('model_ready') : status.detail) : t('model_off_body')) + '</div>'
      : '';
    const steps =
      '<ol class="model-steps">' +
      '<li>' + esc(t('model_step_1')) + '</li>' +
      '<li>' + esc(t('model_step_2')) + '</li>' +
      '<li>' + esc(t('model_step_3')) + '</li>' +
      '</ol>';
    body =
      stateLine + detail + (enabled ? '' : steps) +
      '<div class="form-error hidden" id="model-error"></div>' +
      (enabled
        ? '<button class="btn btn-ghost btn-block" data-act="model-disable">' + esc(t('model_disable')) + '</button>'
        : '<button class="btn btn-primary btn-block" data-act="model-enable">' + esc(t('model_enable')) + '</button>');
  }
  return (
    '<div class="backdrop" data-act="sheet-backdrop"><div class="sheet" role="dialog" aria-modal="true">' +
    '<div class="sheet-head"><h2>' + esc(title) + '</h2>' +
    '<button class="sheet-close" data-act="sheet-close" aria-label="' + esc(t('close')) + '">×</button></div>' +
    body + '</div></div>'
  );
}

function viewUploadResults() {
  const upload = state.upload;
  if (!upload || !upload.items.length) return '';
  const ok = upload.items.filter((item) => item.state === 'ready').length;
  const bad = upload.items.filter((item) => item.state === 'failed' || item.state === 'rejected').length;
  const done = upload.items.every((item) => item.state === 'ready' || item.state === 'failed' || item.state === 'rejected');
  const rows = upload.items
    .map((item) => {
      const label =
        item.state === 'rejected'
          ? t('upload_rejected')
          : item.state === 'failed'
            ? t('status_failed')
            : t('status_' + item.state);
      const tone = item.state === 'rejected' || item.state === 'failed' ? 'failed' : item.state;
      return (
        '<div class="doc-row"><div class="doc-name"><b dir="auto">' + esc(item.name) + '</b>' +
        (item.message ? '<span class="doc-meta">' + esc(item.message) + '</span>' : '') +
        '</div><span class="status ' + tone + '">' + esc(label) + '</span></div>'
      );
    })
    .join('');
  const summary = done
    ? (bad ? t('upload_summary', { ok: n(ok), failed: n(bad) }) : t('upload_done_all', { n: n(ok) }))
    : t('uploading');
  return '<div class="section-head"><h2>' + esc(summary) + '</h2></div>' + rows;
}

async function refreshModel() {
  try {
    state.model = await api('/model/status');
  } catch (error) {
    state.model = null;
  }
}

async function setModel(enabled) {
  const box = document.getElementById('model-error');
  try {
    state.model = await api(enabled ? '/model/enable' : '/model/disable', { method: 'POST', body: enabled ? {} : undefined });
  } catch (error) {
    const details = (error && error.details) || {};
    const info = details.status || {};
    let message = errText(error);
    if (error.code === 'ollama_not_running') message = t('model_unreachable', { url: info.base_url || '' });
    if (error.code === 'model_not_pulled') message = t('model_missing', { model: info.model || '' });
    if (box) {
      box.textContent = message;
      box.classList.remove('hidden');
    }
    return;
  }
  renderLayer();
  afterRender();
  if (enabled) toast(t('model_ready'));
}

/* ---------- wiring ---------- */

function afterRender() {
  const composer = document.getElementById('composer');
  if (composer) {
    composer.addEventListener('submit', (event) => {
      event.preventDefault();
      const input = document.getElementById('question');
      const text = input ? input.value : '';
      if (input) input.value = '';
      sendQuestion(text);
    });
  }
  const langSelect = document.getElementById('lang-select');
  if (langSelect) {
    langSelect.addEventListener('change', () => {
      state.lang = langSelect.value;
      localStorage.setItem('sm_lang', state.lang);
      render();
    });
  }
  const scope = document.getElementById('scope');
  if (scope) {
    scope.addEventListener('change', () => {
      state.tutor.scope = scope.value;
    });
  }
  const answerLang = document.getElementById('answer-lang');
  if (answerLang) {
    answerLang.addEventListener('change', () => {
      state.tutor.answerLang = answerLang.value;
    });
  }
  const thread = document.getElementById('thread');
  if (thread) thread.scrollTop = thread.scrollHeight;

  const authForm = document.getElementById('auth-form');
  if (authForm) {
    authForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      const sheet = state.sheets[0] || {};
      const email = document.getElementById('auth-email').value.trim();
      const password = document.getElementById('auth-password').value;
      const box = document.getElementById('auth-error');
      const button = authForm.querySelector('button[type="submit"]');
      box.classList.add('hidden');
      button.disabled = true;
      try {
        if (sheet.mode === 'signup') {
          await api('/auth/register', { method: 'POST', body: { email, password } });
        }
        const token = await api('/auth/login', { method: 'POST', body: { email, password } });
        state.token = token.access_token;
        localStorage.setItem('sm_token', state.token);
        state.user = await api('/auth/me');
        closeSheets();
        await go('home');
      } catch (error) {
        box.textContent = errText(error);
        box.classList.remove('hidden');
        button.disabled = false;
      }
    });
  }

  const subjectForm = document.getElementById('subject-form');
  if (subjectForm) {
    subjectForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      const name = document.getElementById('subject-name').value.trim();
      const box = document.getElementById('subject-error');
      const button = subjectForm.querySelector('button[type="submit"]');
      box.classList.add('hidden');
      button.disabled = true;
      try {
        await api('/subjects', { method: 'POST', body: { name } });
        await loadHome();
        closeSheets();
        render();
      } catch (error) {
        box.textContent = errText(error);
        box.classList.remove('hidden');
        button.disabled = false;
      }
    });
  }

  const fileInput = document.getElementById('upload-file');
  if (fileInput) {
    fileInput.addEventListener('change', () => {
      const count = (fileInput.files || []).length;
      const label = document.getElementById('upload-label');
      if (label && count) label.textContent = t('upload_many', { n: n(count) });
    });
  }
  const uploadForm = document.getElementById('upload-form');
  if (uploadForm) {
    uploadForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      const fileInput = document.getElementById('upload-file');
      const subjectSelect = document.getElementById('upload-subject');
      const box = document.getElementById('upload-error');
      const button = document.getElementById('upload-btn');
      box.classList.add('hidden');
      if (!fileInput.files || !fileInput.files.length) return;
      const picked = Array.from(fileInput.files || []);
      if (!picked.length) return;
      const form = new FormData();
      picked.forEach((file) => form.append('files', file));
      if (subjectSelect.value) form.append('subject_id', subjectSelect.value);
      state.upload = { items: picked.map((file) => ({ name: file.name, state: 'pending', message: '', id: null })) };
      button.disabled = true;
      button.textContent = t('upload_many', { n: n(picked.length) });
      renderLayer();
      afterRender();
      try {
        const result = await api('/documents/batch', { method: 'POST', form });
        const byName = {};
        result.accepted.forEach((entry) => {
          byName[entry.filename] = { id: entry.document.id, state: entry.document.status };
        });
        result.rejected.forEach((entry) => {
          byName[entry.filename] = { id: null, state: 'rejected', code: entry.code };
        });
        state.upload.items = picked.map((file) => {
          const found = byName[file.name] || { state: 'failed', code: 'generic' };
          return {
            name: file.name,
            state: found.state === 'rejected' ? 'rejected' : found.state,
            message: found.code ? t(ERROR_KEYS[found.code] || 'error_generic') : '',
            id: found.id,
          };
        });
        renderLayer();
        afterRender();
        await watchUploads();
        await loadHome();
      } catch (error) {
        box.textContent = errText(error);
        box.classList.remove('hidden');
        button.disabled = false;
        button.textContent = t('upload_button');
      }
      renderLayer();
      afterRender();
    });
  }

  const active = state.focus && state.focus.active;
  if (state.route === 'focus' && active && !active.paused) startTick();
  else stopTick();
}

async function watchUploads() {
  // Each accepted file reports its own progress; a failed one does not stop the rest.
  for (let round = 0; round < 60; round += 1) {
    const pending = state.upload.items.filter((item) => item.id && (item.state === 'pending' || item.state === 'processing'));
    if (!pending.length) break;
    for (const item of pending) {
      try {
        const doc = await api('/documents/' + item.id);
        item.state = doc.status;
        if (doc.status === 'failed') item.message = doc.error || '';
      } catch (error) {
        item.state = 'failed';
      }
    }
    renderLayer();
    afterRender();
    if (state.upload.items.some((item) => item.id && (item.state === 'pending' || item.state === 'processing'))) {
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
  }
}

async function waitForDocument(id) {
  for (let attempt = 0; attempt < 60; attempt += 1) {
    const doc = await api('/documents/' + id);
    if (doc.status === 'ready' || doc.status === 'failed') {
      if (doc.status === 'failed') throw new ApiError('document_failed', t('status_failed'));
      return doc;
    }
    await new Promise((resolve) => setTimeout(resolve, 1200));
  }
  return null;
}

/* ---------- clicks ---------- */

document.addEventListener('click', async (event) => {
  const nav = event.target.closest('[data-nav]');
  if (nav) {
    event.preventDefault();
    if (state.user) await go(nav.dataset.nav);
    return;
  }
  const target = event.target.closest('[data-act]');
  if (!target) {
    if (state.langMenu) {
      state.langMenu = false;
      renderLayer();
    }
    return;
  }
  const act = target.dataset.act;
  if (act === 'lang-toggle') {
    state.langMenu = !state.langMenu;
    renderLayer();
    return;
  }
  if (act === 'lang-set') {
    state.lang = target.dataset.lang;
    localStorage.setItem('sm_lang', state.lang);
    state.langMenu = false;
    render();
    return;
  }
  if (act === 'sheet-backdrop') {
    if (event.target === target) closeSheets();
    return;
  }
  if (act === 'sheet-close') return closeSheets();
  if (act === 'auth-open') return openSheet({ kind: 'auth', mode: target.dataset.mode || 'signup' });
  if (act === 'auth-tab') {
    const sheet = state.sheets[0];
    if (sheet) sheet.mode = target.dataset.mode;
    renderLayer();
    afterRender();
    return;
  }
  if (act === 'pick-file') {
    const input = document.getElementById('upload-file');
    if (input) input.click();
    return;
  }
  if (act === 'open-library') {
    if (!state.docs.length) await loadHome();
    return openSheet({ kind: 'library' });
  }
  if (act === 'open-subject') return openSheet({ kind: 'subject' });
  if (act === 'open-model') {
    openSheet({ kind: 'model' });
    await refreshModel();
    renderLayer();
    afterRender();
    return;
  }
  if (act === 'model-enable') return setModel(true);
  if (act === 'model-disable') return setModel(false);
  if (act === 'logout') {
    signOutLocal();
    return go('welcome');
  }
  if (act === 'plan-continue') {
    const resume = state.home && state.home.resume;
    if (resume && resume.document_id) state.tutor.scope = String(resume.document_id);
    return go(resume ? resume.screen : 'home');
  }
  if (act === 'subject-open') {
    const subject = state.subjects.find((item) => String(item.id) === target.dataset.id);
    if (subject && subject.document_id) {
      state.tutor.scope = String(subject.document_id);
      return go('tutor');
    }
    return openSheet({ kind: 'library', subjectId: target.dataset.id });
  }
  if (act === 'delete-doc') {
    if (!window.confirm(t('delete_confirm'))) return;
    try {
      await api('/documents/' + target.dataset.id, { method: 'DELETE' });
      await loadHome();
      renderLayer();
      afterRender();
    } catch (error) {
      toast(errText(error));
    }
    return;
  }
  if (act === 'plan-toggle') {
    state.planExpanded = !state.planExpanded;
    return render();
  }
  if (act === 'focus-duration') {
    state.duration = Number(target.dataset.min);
    return render();
  }
  if (act === 'focus-start') {
    try {
      state.focus = await api('/focus/sessions?utc_offset_minutes=' + offsetMinutes(), {
        method: 'POST',
        body: { minutes: state.duration },
      });
    } catch (error) {
      toast(errText(error));
    }
    return render();
  }
  if (act === 'focus-pause' || act === 'focus-resume') {
    const active = state.focus && state.focus.active;
    if (!active) return;
    const verb = act === 'focus-pause' ? 'pause' : 'resume';
    try {
      state.focus = await api('/focus/sessions/' + active.id + '/' + verb + '?utc_offset_minutes=' + offsetMinutes(), { method: 'POST' });
    } catch (error) {
      toast(errText(error));
    }
    return render();
  }
  if (act === 'focus-end') return completeSession();
  if (act === 'chip') {
    if (target.dataset.chip === 'quiz') {
      await loadQuizData();
      return go('quiz');
    }
    return sendQuestion(t('chip_example'));
  }
  if (act === 'quiz-pick') {
    state.quiz.docId = Number(target.dataset.id);
    return render();
  }
  if (act === 'quiz-start') return startQuiz();
  if (act === 'quiz-answer') {
    const quiz = state.quiz;
    if (quiz.chosen != null) return;
    const chosen = Number(target.dataset.i);
    const question = quiz.data.questions[quiz.index];
    quiz.chosen = chosen;
    quiz.answers.push({ question_id: question.id, chosen_index: chosen });
    return render();
  }
  if (act === 'quiz-next') {
    const quiz = state.quiz;
    quiz.index += 1;
    quiz.chosen = null;
    if (quiz.index >= quiz.data.questions.length) return submitQuiz();
    return render();
  }
  if (act === 'quiz-again') {
    state.quiz.data = null;
    state.quiz.index = 0;
    state.quiz.chosen = null;
    state.quiz.answers = [];
    state.quiz.done = false;
    state.quiz.attempt = null;
    return render();
  }
});

document.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape') return;
  if (state.sheets.length) {
    closeSheets();
    render();
  } else if (state.langMenu) {
    state.langMenu = false;
    renderLayer();
  }
});

window.addEventListener('hashchange', () => {
  const route = (location.hash || '').replace('#/', '');
  if (['home', 'focus', 'tutor', 'quiz'].includes(route) && state.user) go(route);
});

/* Exposed so a screenshot or a browser test can read what the page knows. */
window.__studymate = state;

boot();
