const form = document.querySelector('#job-form');
const storyForm = document.querySelector('#story-form');
const planForm = document.querySelector('#plan-form');
const errorBox = document.querySelector('#form-error');
const storyError = document.querySelector('#story-error');
const planError = document.querySelector('#plan-error');
const submitButton = document.querySelector('#submit-button');
const storySubmit = document.querySelector('#story-submit');
const planSubmit = document.querySelector('#plan-submit');
const jobsNode = document.querySelector('#jobs');
const emptyNode = document.querySelector('#empty-state');
const runtimeStatus = document.querySelector('#runtime-status');
const hardwareProfile = document.querySelector('#hardware-profile');
const cloudClipConsent = document.querySelector('#cloud-clip-consent');
const cloudStoryConsent = document.querySelector('#cloud-story-consent');
const cloudPlanConsent = document.querySelector('#cloud-plan-consent');
const themeToggle = document.querySelector('#theme-toggle');

const libraryGrid = document.querySelector('#library-grid');
const libraryEmpty = document.querySelector('#library-empty');
const librarySearch = document.querySelector('#library-search');
const libraryRefresh = document.querySelector('#library-refresh');
const libraryCountBadge = document.querySelector('#library-count-badge');
const libraryStorageInfo = document.querySelector('#library-storage-info');

const recutDialog = document.querySelector('#recut-dialog');
const recutForm = document.querySelector('#recut-form');
const recutClose = document.querySelector('#recut-close');
const recutCancel = document.querySelector('#recut-cancel');
const recutSubmit = document.querySelector('#recut-submit');
const recutError = document.querySelector('#recut-error');

const activeStatuses = new Set(['queued','downloading','transcribing','selecting','rendering','drafting','narrating','composing','planning']);
let jobs = [];
let libraryItems = [];
let activeLibFilter = 'all';
let pollTimer = null;
let config = null;

// --- Telegram Mini App Integration -----------------------------------------
const tg = window.Telegram?.WebApp;
if (tg) {
  try {
    tg.ready();
    tg.expand();
    if (tg.setHeaderColor) tg.setHeaderColor('#090b10');
    if (tg.setBackgroundColor) tg.setBackgroundColor('#090b10');
    if (tg.initDataUnsafe?.user?.first_name) {
      const userGreet = document.querySelector('.local-status span');
      if (userGreet) {
        userGreet.textContent = `Telegram: ${tg.initDataUnsafe.user.first_name}`;
      }
    }
  } catch (err) {
    console.debug('Telegram WebApp init error:', err);
  }
}

function tgHaptic(type = 'medium') {
  try {
    if (tg?.HapticFeedback) {
      if (type === 'success' || type === 'error' || type === 'warning') {
        tg.HapticFeedback.notificationOccurred(type);
      } else {
        tg.HapticFeedback.impactOccurred(type);
      }
    }
  } catch (_) {}
}

// --- Theme handling --------------------------------------------------------

function initTheme() {
  const saved = localStorage.getItem('cliplab-theme');
  const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  const isDark = saved ? saved === 'dark' : prefersDark;
  applyTheme(isDark);
}

function applyTheme(isDark) {
  document.documentElement.setAttribute('data-theme', isDark ? 'dark' : 'light');
  document.body.classList.toggle('dark-mode', isDark);
  if (themeToggle) {
    const icon = themeToggle.querySelector('.theme-icon');
    const text = themeToggle.querySelector('.theme-text');
    if (icon) icon.textContent = isDark ? '☀️' : '🌙';
    if (text) text.textContent = isDark ? 'Светлая тема' : 'Тёмная тема';
  }
}

if (themeToggle) {
  themeToggle.addEventListener('click', () => {
    const isDark = document.documentElement.getAttribute('data-theme') !== 'dark';
    applyTheme(isDark);
    localStorage.setItem('cliplab-theme', isDark ? 'dark' : 'light');
  });
}

// --- Helpers ---------------------------------------------------------------

function esc(value = '') {
  return String(value).replace(/[&<>'"]/g, char => ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', "'":'&#39;', '"':'&quot;' }[char]));
}

function stageLabel(status) {
  return ({
    queued:'в очереди', downloading:'скачивание', transcribing:'локальная расшифровка',
    selecting:'выбор моментов', rendering:'рендер клипов', drafting:'сценарий',
    narrating:'локальная озвучка', composing:'сборка Story Reel', planning:'контент-план',
    completed:'готово', failed:'ошибка',
  })[status] || status;
}

function dateLabel(iso) {
  try { return new Intl.DateTimeFormat('ru-RU',{dateStyle:'medium',timeStyle:'short'}).format(new Date(iso)); }
  catch { return iso || ''; }
}

function fileUrl(job, filename) {
  return `/api/jobs/${encodeURIComponent(job.id)}/files/${encodeURIComponent(filename)}`;
}

function showError(node, message) { if (node) { node.textContent = message; node.hidden = false; } }
function hideError(node) { if (node) { node.hidden = true; node.textContent = ''; } }

function copyButton(text, label) {
  return `<button class="copy-button" type="button" data-copy="${esc(text)}">${esc(label)} ⧉</button>`;
}

function logsMarkup(job) {
  if (!job.logs?.length) return '';
  const lines = job.logs.map(item => `[${new Date(item.at).toLocaleTimeString('ru-RU')}] ${item.message}`).join('\n');
  return `<details class="logs"><summary>Журнал обработки (${job.logs.length})</summary><pre>${esc(lines)}</pre></details>`;
}

// --- Clips & Story Markup --------------------------------------------------

function clipsMarkup(job) {
  if (!job.clips?.length) return '';
  return `<div class="clip-grid">${job.clips.map((clip, index) => {
    const clipNum = index + 1;
    const start = Math.round(clip.start || 0);
    const end = Math.round(clip.end || 0);
    return `
    <article class="clip-card" id="clip-${esc(job.id)}-${clipNum}">
      <video controls playsinline preload="metadata" poster="${clip.thumbnail ? fileUrl(job, clip.thumbnail) : ''}" src="${fileUrl(job, clip.video)}"></video>
      <div class="clip-content">
        <h4>${esc(clip.title || `Момент ${clipNum}`)}</h4>
        <p>${esc(clip.reason || 'Выбранный фрагмент')}</p>
        <div class="meta">${esc(String(clip.duration || '—'))} сек · ${start}–${end} сек</div>
        <div class="downloads">
          <a href="${fileUrl(job, clip.video)}" download>MP4 ↓</a>
          <a class="alt" href="${fileUrl(job, clip.subtitles)}" download>SRT ↓</a>
        </div>
        <div class="clip-btn-row">
          <button class="recut-open-btn" type="button"
            data-recut-job="${esc(job.id)}"
            data-recut-index="${clipNum}"
            data-recut-start="${clip.start || 0}"
            data-recut-end="${clip.end || 0}"
            data-recut-height="${job.render_height || 720}"
            title="Точная подгонка границ и перерендер без скачивания">✂ Подрезать</button>
          <button class="delete-clip-btn" type="button"
            data-delete-clip-job="${esc(job.id)}"
            data-delete-clip-index="${clipNum}"
            title="Удалить только этот клип">✕ удалить</button>
        </div>
      </div>
    </article>`;
  }).join('')}</div>`;
}

function storyMarkup(job) {
  const story = job.story;
  if (!story) return '';
  const tags = (story.hashtags || []).map(tag => `<span>${esc(tag)}</span>`).join('');
  const titles = (story.titles || [story.title]).map((title, index) =>
    `<div class="title-option"><b>${index + 1}</b><span>${esc(title)}</span>${copyButton(title, 'копировать')}</div>`
  ).join('');
  const captions = story.platform_captions || {};
  const platformCards = [
    ['youtube_shorts','YouTube Shorts'],['tiktok','TikTok'],['instagram_reels','Instagram Reels']
  ].map(([key, label]) => captions[key] ?
    `<div class="platform-copy"><strong>${label}</strong><p>${esc(captions[key])}</p>${copyButton(captions[key], 'скопировать подпись')}</div>` : ''
  ).join('');
  const storyLabel = String(story.script_engine || '').includes('шаблон') ? 'LOCAL ORIGINAL STORY' : 'AI-ASSISTED STORY REEL';

  return `<section class="story-result">
    <div class="story-video-wrap">
      <video controls playsinline preload="metadata" poster="${story.thumbnail ? fileUrl(job, story.thumbnail) : ''}" src="${fileUrl(job, story.video)}"></video>
    </div>
    <div class="story-result-copy">
      <div class="story-result-eyebrow">${esc(storyLabel)} · ${esc(String(story.duration || '—'))} СЕК</div>
      <h3>${esc(story.title || 'Новая история')}</h3>
      <p class="story-hook">${esc(story.hook || '')}</p>
      <p class="story-description">${esc(story.description || '')}</p>
      <div class="tag-row">${tags}</div>
      <div class="story-disclosure">${esc(story.disclosure || 'Создано с помощью ИИ.')}</div>
      <div class="downloads story-downloads">
        <a href="${fileUrl(job, story.video)}" download>MP4 ↓</a>
        <a class="alt" href="${fileUrl(job, story.subtitles)}" download>SRT ↓</a>
        <a class="alt" href="${fileUrl(job, story.audio)}" download>WAV ↓</a>
        ${story.thumbnail ? `<a class="alt" href="${fileUrl(job, story.thumbnail)}" download>ОБЛОЖКА ↓</a>` : ''}
        <a class="alt" href="${fileUrl(job, story.content_pack)}" download>ТЕКСТ ↓</a>
        <a class="kit-download" href="/api/jobs/${encodeURIComponent(job.id)}/download-all" download>CREATOR KIT ZIP ↓</a>
      </div>
      <small>Сценарий: ${esc(story.script_engine || 'LLM')} · Голос: ${esc(story.voice_engine || 'локальный')}</small>
    </div>
    <div class="launch-kit">
      <div class="launch-kit-label">LAUNCH KIT · ПРОВЕРЬТЕ ПЕРЕД ПУБЛИКАЦИЕЙ</div>
      <div class="title-options">${titles}</div>
      <div class="platform-copies">${platformCards}</div>
    </div>
  </section>`;
}

function planMarkup(job) {
  const plan = job.plan;
  if (!plan) return '';
  const cards = (plan.schedule || []).map(item =>
    `<article class="plan-day"><header><span>ДЕНЬ ${esc(item.day)}</span><b>${esc(item.format)}</b></header><h4>${esc(item.title)}</h4><p>${esc(item.idea)}</p><div class="plan-hook">${esc(item.hook)}</div><small>CTA: ${esc(item.cta)}</small></article>`
  ).join('');
  const pillars = (plan.content_pillars || []).map(item => `<span>${esc(item)}</span>`).join('');
  return `<section class="plan-result">
    <div class="plan-result-top">
      <div>
        <div class="story-result-eyebrow">CREATOR PLAN · ${esc(plan.plan_days || '')} ДНЕЙ</div>
        <h3>${esc(plan.positioning || 'Контент-план')}</h3>
        <div class="tag-row">${pillars}</div>
      </div>
      <div class="downloads">
        <a class="kit-download" href="${fileUrl(job, plan.file)}" download>ПЛАН MD ↓</a>
        <a class="alt" href="/api/jobs/${encodeURIComponent(job.id)}/download-all" download>ZIP ↓</a>
      </div>
    </div>
    <div class="plan-calendar">${cards}</div>
    <div class="plan-checks">
      <div><strong>Метрики без накруток</strong>${(plan.metrics_focus || []).map(item => `<p>• ${esc(item)}</p>`).join('')}</div>
      <div><strong>Перед публикацией</strong>${(plan.publish_checklist || []).map(item => `<p>• ${esc(item)}</p>`).join('')}</div>
    </div>
  </section>`;
}

function jobMarkup(job) {
  const percent = Math.min(100, Math.max(0, Number(job.progress) || 0));
  const active = activeStatuses.has(job.status);
  const type = job.kind === 'story' ? 'STORY REEL' : job.kind === 'plan' ? 'CREATOR PLAN' : 'ВИДЕО-НАРЕЗКА';
  const result = job.kind === 'story' ? storyMarkup(job) : job.kind === 'plan' ? planMarkup(job) : clipsMarkup(job);
  return `<article class="job ${job.kind === 'story' ? 'story-job' : job.kind === 'plan' ? 'plan-job' : ''}" id="job-${esc(job.id)}">
    <header class="job-header">
      <div>
        <div class="job-title"><i class="status-dot ${esc(job.status)}"></i>${esc(stageLabel(job.status))}</div>
        <div class="job-subtitle">${type} · ${esc(dateLabel(job.created_at))} · ${esc(job.id.slice(0, 8))}</div>
      </div>
      <div class="job-actions">
        ${job.status === 'failed' ? `<button class="retry-job" data-retry="${esc(job.id)}">повторить ↻</button>` : ''}
        ${active ? '' : `<button class="delete-job" data-delete="${esc(job.id)}" title="Удалить все файлы этой задачи">удалить</button>`}
      </div>
    </header>
    ${job.status === 'failed' ? `<div class="job-error">${esc(job.error || 'Задача не была завершена.')}</div>` : ''}
    ${job.status !== 'completed' ? `<div class="progress-wrap"><div class="progress-label"><span>${esc(stageLabel(job.status))}</span><span>${percent}%</span></div><div class="progress-bar"><span style="width:${percent}%"></span></div></div>` : ''}
    ${result}${logsMarkup(job)}
  </article>`;
}

// --- Render & Handlers -----------------------------------------------------

function render() {
  emptyNode.hidden = jobs.length > 0;
  jobsNode.innerHTML = jobs.map(jobMarkup).join('');

  document.querySelectorAll('[data-delete]').forEach(button => button.addEventListener('click', async () => {
    if (!confirm('Удалить готовые файлы этой задачи с сервера?')) return;
    const response = await fetch(`/api/jobs/${encodeURIComponent(button.dataset.delete)}`, { method:'DELETE' });
    if (!response.ok) alert('Не удалось удалить задачу.');
    await refresh();
    await loadLibrary();
  }));

  document.querySelectorAll('[data-retry]').forEach(button => button.addEventListener('click', async () => {
    button.disabled = true; button.textContent = 'запуск…';
    const response = await fetch(`/api/jobs/${encodeURIComponent(button.dataset.retry)}/retry`, { method:'POST' });
    if (!response.ok) { const data = await response.json().catch(() => ({})); alert(apiError(data)); }
    await refresh();
  }));

  document.querySelectorAll('[data-copy]').forEach(button => button.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(button.dataset.copy);
      button.textContent = 'скопировано ✓';
      setTimeout(() => { button.textContent = 'копировать ⧉'; }, 1400);
    } catch {
      alert('Не удалось скопировать автоматически. Выделите текст вручную.');
    }
  }));

  // Hook recut buttons
  document.querySelectorAll('[data-recut-job]').forEach(btn => btn.addEventListener('click', () => {
    openRecutModal(
      btn.dataset.recutJob,
      Number(btn.dataset.recutIndex),
      Number(btn.dataset.recutStart),
      Number(btn.dataset.recutEnd),
      Number(btn.dataset.recutHeight) || 720
    );
  }));

  // Hook individual clip delete
  document.querySelectorAll('[data-delete-clip-job]').forEach(btn => btn.addEventListener('click', async () => {
    if (!confirm(`Удалить клип ${btn.dataset.deleteClipIndex} с диска?`)) return;
    const jid = btn.dataset.deleteClipJob;
    const idx = btn.dataset.deleteClipIndex;
    const res = await fetch(`/api/jobs/${encodeURIComponent(jid)}/clips/${encodeURIComponent(idx)}`, { method:'DELETE' });
    if (!res.ok) alert('Не удалось удалить клип.');
    await refresh();
    await loadLibrary();
  }));
}

async function refresh() {
  try {
    const response = await fetch('/api/jobs', { cache:'no-store' });
    if (!response.ok) throw new Error('Сервер не ответил');
    jobs = await response.json();
    render();
    const active = jobs.some(job => activeStatuses.has(job.status));
    if (active && !pollTimer) pollTimer = setInterval(refresh, 3500);
    if (!active && pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    loadLibrary();
  } catch {
    runtimeStatus.textContent = 'Нет соединения с локальным сервером';
  }
}

function apiError(data) {
  if (typeof data?.detail === 'string') return data.detail;
  if (Array.isArray(data?.detail)) return data.detail.map(item => item.msg).join(' ');
  return 'Не удалось создать задачу.';
}

// --- Library logic ---------------------------------------------------------

async function loadLibrary() {
  try {
    const res = await fetch('/api/library', { cache:'no-store' });
    if (!res.ok) return;
    const data = await res.json();
    libraryItems = data.items || [];

    if (libraryCountBadge) libraryCountBadge.textContent = String(data.total_count || 0);
    if (libraryStorageInfo) libraryStorageInfo.textContent = `${data.total_mb || 0} МБ на диске`;

    const counts = { all: libraryItems.length, story: 0, clip: 0, plan: 0 };
    libraryItems.forEach(item => { if (counts[item.kind] !== undefined) counts[item.kind]++; });
    const countAll = document.querySelector('#filter-count-all');
    const countStory = document.querySelector('#filter-count-story');
    const countClip = document.querySelector('#filter-count-clip');
    const countPlan = document.querySelector('#filter-count-plan');
    if (countAll) countAll.textContent = String(counts.all);
    if (countStory) countStory.textContent = String(counts.story);
    if (countClip) countClip.textContent = String(counts.clip);
    if (countPlan) countPlan.textContent = String(counts.plan);

    renderLibrary();
  } catch {}
}

function renderLibrary() {
  if (!libraryGrid || !libraryEmpty) return;
  const query = (librarySearch ? librarySearch.value : '').trim().toLowerCase();
  const filtered = libraryItems.filter(item => {
    if (activeLibFilter !== 'all' && item.kind !== activeLibFilter) return false;
    if (!query) return true;
    const text = `${item.title || ''} ${item.hook || ''} ${item.description || ''} ${item.reason || ''} ${(item.hashtags || []).join(' ')}`.toLowerCase();
    return text.includes(query);
  });

  libraryEmpty.hidden = filtered.length > 0;
  libraryGrid.innerHTML = filtered.map(item => {
    const badgeLabel = item.kind === 'story' ? '✦ STORY REEL' : item.kind === 'clip' ? '✂ КЛИП' : '▦ ПЛАН';
    const durLabel = item.duration ? `${Math.round(item.duration)} сек` : item.plan_days ? `${item.plan_days} дней` : '';
    const sizeMb = item.file_size ? `${(item.file_size / (1024 * 1024)).toFixed(1)} МБ` : '';
    const jid = item.job_id;

    let mediaMarkup = '';
    if (item.video) {
      const vUrl = `/api/jobs/${encodeURIComponent(jid)}/files/${encodeURIComponent(item.video)}`;
      const pUrl = item.thumbnail ? `/api/jobs/${encodeURIComponent(jid)}/files/${encodeURIComponent(item.thumbnail)}` : '';
      mediaMarkup = `<video controls playsinline preload="metadata" poster="${pUrl}" src="${vUrl}"></video>`;
    } else if (item.thumbnail) {
      const pUrl = `/api/jobs/${encodeURIComponent(jid)}/files/${encodeURIComponent(item.thumbnail)}`;
      mediaMarkup = `<img src="${pUrl}" alt="${esc(item.title)}" loading="lazy" />`;
    } else {
      mediaMarkup = `<div class="lib-media-placeholder">▦ Контент-план</div>`;
    }

    const downloadLinks = [];
    if (item.video) downloadLinks.push(`<a class="lib-btn" href="/api/jobs/${encodeURIComponent(jid)}/files/${encodeURIComponent(item.video)}" download>MP4 ↓</a>`);
    if (item.subtitles) downloadLinks.push(`<a class="lib-btn alt" href="/api/jobs/${encodeURIComponent(jid)}/files/${encodeURIComponent(item.subtitles)}" download>SRT ↓</a>`);
    if (item.audio) downloadLinks.push(`<a class="lib-btn alt" href="/api/jobs/${encodeURIComponent(jid)}/files/${encodeURIComponent(item.audio)}" download>WAV ↓</a>`);
    if (item.file) downloadLinks.push(`<a class="lib-btn" href="/api/jobs/${encodeURIComponent(jid)}/files/${encodeURIComponent(item.file)}" download>MD ↓</a>`);
    downloadLinks.push(`<a class="lib-btn alt" href="/api/jobs/${encodeURIComponent(jid)}/download-all" download title="Скачать ZIP">ZIP ↓</a>`);

    const delButton = item.kind === 'clip' && item.clip_index
      ? `<button class="lib-btn danger" type="button" data-lib-delete-clip="${esc(jid)}" data-lib-clip-index="${item.clip_index}" title="Удалить клип">✕</button>`
      : `<button class="lib-btn danger" type="button" data-lib-delete-job="${esc(jid)}" title="Удалить все файлы">✕</button>`;

    return `
      <article class="lib-card">
        <div class="lib-media">
          <span class="lib-badge ${esc(item.kind)}">${badgeLabel}</span>
          ${durLabel ? `<span class="lib-dur-badge">${durLabel}</span>` : ''}
          ${mediaMarkup}
        </div>
        <div class="lib-body">
          <h4>${esc(item.title || 'Готовый материал')}</h4>
          <p>${esc(item.hook || item.description || item.reason || '')}</p>
          <div class="lib-meta-row">
            <span>${esc(dateLabel(item.created_at))}</span>
            <span>${sizeMb}</span>
          </div>
          <div class="lib-actions">
            ${downloadLinks.join('')}
            ${delButton}
          </div>
        </div>
      </article>
    `;
  }).join('');

  // Hook delete buttons in library
  libraryGrid.querySelectorAll('[data-lib-delete-job]').forEach(btn => btn.addEventListener('click', async () => {
    if (!confirm('Удалить эту задачу и все её файлы с диска?')) return;
    const res = await fetch(`/api/jobs/${encodeURIComponent(btn.dataset.libDeleteJob)}`, { method:'DELETE' });
    if (!res.ok) alert('Не удалось удалить.');
    await refresh();
    await loadLibrary();
  }));

  libraryGrid.querySelectorAll('[data-lib-delete-clip]').forEach(btn => btn.addEventListener('click', async () => {
    if (!confirm(`Удалить клип ${btn.dataset.libClipIndex} с диска?`)) return;
    const res = await fetch(`/api/jobs/${encodeURIComponent(btn.dataset.libDeleteClip)}/clips/${encodeURIComponent(btn.dataset.libClipIndex)}`, { method:'DELETE' });
    if (!res.ok) alert('Не удалось удалить клип.');
    await refresh();
    await loadLibrary();
  }));
}

// Hook filter buttons
document.querySelectorAll('.lib-filter').forEach(btn => btn.addEventListener('click', () => {
  document.querySelectorAll('.lib-filter').forEach(b => b.classList.remove('is-active'));
  btn.classList.add('is-active');
  activeLibFilter = btn.dataset.filter || 'all';
  renderLibrary();
}));

if (librarySearch) {
  librarySearch.addEventListener('input', () => renderLibrary());
}
if (libraryRefresh) {
  libraryRefresh.addEventListener('click', loadLibrary);
}

// --- Recut Modal logic -----------------------------------------------------

function openRecutModal(jobId, clipIndex, start, end, height) {
  if (!recutDialog) return;
  document.querySelector('#recut-job-id').value = jobId;
  document.querySelector('#recut-clip-index').value = clipIndex;
  document.querySelector('#recut-start').value = (Math.max(0, start)).toFixed(1);
  document.querySelector('#recut-end').value = (Math.max(1, end)).toFixed(1);
  document.querySelector('#recut-height').value = String(height || 720);
  document.querySelector('#recut-subtitles').checked = true;
  hideError(recutError);
  if (typeof recutDialog.showModal === 'function') {
    recutDialog.showModal();
  } else {
    recutDialog.setAttribute('open', '');
  }
}

function closeRecutModal() {
  if (!recutDialog) return;
  if (typeof recutDialog.close === 'function') {
    recutDialog.close();
  } else {
    recutDialog.removeAttribute('open');
  }
}

if (recutClose) recutClose.addEventListener('click', closeRecutModal);
if (recutCancel) recutCancel.addEventListener('click', closeRecutModal);

document.querySelectorAll('.stepper-btn').forEach(btn => btn.addEventListener('click', () => {
  const targetId = btn.dataset.target;
  const input = document.querySelector(`#${targetId}`);
  if (!input) return;
  const delta = parseFloat(btn.dataset.step) || 0;
  const cur = parseFloat(input.value) || 0;
  const min = parseFloat(input.min) || 0;
  input.value = Math.max(min, Math.round((cur + delta) * 10) / 10).toFixed(1);
}));

if (recutForm) {
  recutForm.addEventListener('submit', async event => {
    event.preventDefault();
    hideError(recutError);
    const jobId = document.querySelector('#recut-job-id').value;
    const clipIndex = Number(document.querySelector('#recut-clip-index').value);
    const start = parseFloat(document.querySelector('#recut-start').value);
    const end = parseFloat(document.querySelector('#recut-end').value);
    const renderHeight = Number(document.querySelector('#recut-height').value);
    const subtitles = document.querySelector('#recut-subtitles').checked;

    if (end <= start) return showError(recutError, 'Время окончания должно быть больше времени начала.');
    if (end - start < 2.0) return showError(recutError, 'Минимальная длительность клипа — 2 секунды.');

    recutSubmit.disabled = true;
    recutSubmit.querySelector('span').textContent = 'Пересобираю клип…';

    try {
      const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/recut`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          clip_index: clipIndex,
          start,
          end,
          render_height: renderHeight,
          subtitles,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(apiError(data));
      closeRecutModal();
      await refresh();
      await loadLibrary();
    } catch (err) {
      showError(recutError, err.message || 'Ошибка перерендера клипа.');
    } finally {
      recutSubmit.disabled = false;
      recutSubmit.querySelector('span').textContent = 'Пересобрать клип';
    }
  });
}

// --- File Upload & Cookies Integration --------------------------------------
const videoFileInput = document.querySelector('#video-file-input');
const uploadLabel = document.querySelector('#upload-label');
const fileDropArea = document.querySelector('#file-drop-area');
const cookiesBtn = document.querySelector('#cookies-btn');
const cookiesInput = document.querySelector('#cookies-file-input');

if (videoFileInput && uploadLabel) {
  videoFileInput.addEventListener('change', () => {
    if (videoFileInput.files.length > 0) {
      const f = videoFileInput.files[0];
      const mb = (f.size / (1024 * 1024)).toFixed(1);
      uploadLabel.textContent = `Выбран файл: ${f.name} (${mb} МБ)`;
      document.querySelector('#source-url').value = '';
      if (fileDropArea) {
        fileDropArea.style.borderColor = 'var(--cyan)';
        fileDropArea.style.color = 'var(--ink)';
      }
    }
  });
}

if (cookiesBtn && cookiesInput) {
  cookiesBtn.addEventListener('click', () => cookiesInput.click());
  cookiesInput.addEventListener('change', async () => {
    if (!cookiesInput.files || cookiesInput.files.length === 0) return;
    const cFile = cookiesInput.files[0];
    const formData = new FormData();
    formData.append('file', cFile);
    try {
      const resp = await fetch('/api/cookies', { method: 'POST', body: formData });
      const res = await resp.json();
      if (!resp.ok) throw new Error(res.detail || 'Ошибка сохранения cookies');
      alert('🍪 ' + (res.message || 'Файл cookies.txt подключен к yt-dlp!'));
    } catch (err) {
      alert('❌ Ошибка: ' + err.message);
    }
  });
}

// --- Form submissions ------------------------------------------------------

form.addEventListener('submit', async event => {
  event.preventDefault(); hideError(errorBox);
  tgHaptic('medium');
  const minSeconds = Number(document.querySelector('#min-seconds').value);
  const maxSeconds = Number(document.querySelector('#max-seconds').value);
  if (maxSeconds <= minSeconds) return showError(errorBox, 'Максимальная длительность должна быть больше минимальной.');

  const sourceUrl = document.querySelector('#source-url').value.trim();
  const hasFile = videoFileInput && videoFileInput.files && videoFileInput.files.length > 0;

  if (!sourceUrl && !hasFile) {
    return showError(errorBox, 'Укажите ссылку на YouTube или выберите видеофайл.');
  }

  // Handle direct file upload
  if (hasFile) {
    const file = videoFileInput.files[0];
    const formData = new FormData();
    formData.append('file', file);
    formData.append('clip_count', String(document.querySelector('#clip-count').value));
    formData.append('min_seconds', String(minSeconds));
    formData.append('max_seconds', String(maxSeconds));
    formData.append('render_height', String(document.querySelector('#render-height').value));
    formData.append('add_sfx', String(document.querySelector('#add-sfx') ? document.querySelector('#add-sfx').checked : false));
    formData.append('cloud_processing_allowed', String(document.querySelector('#cloud-clip-allowed').checked));

    submitButton.disabled = true;
    submitButton.querySelector('span').textContent = 'Загружаю видеофайл…';
    try {
      const response = await fetch('/api/upload', { method: 'POST', body: formData });
      const data = await response.json();
      if (!response.ok) throw new Error(apiError(data));
      form.reset();
      videoFileInput.value = '';
      if (uploadLabel) uploadLabel.textContent = 'Нажмите для выбора MP4 / MOV или перетащите видео сюда';
      if (fileDropArea) {
        fileDropArea.style.borderColor = 'var(--line)';
        fileDropArea.style.color = 'var(--muted)';
      }
      jobs.unshift(data);
      render();
      document.querySelector('.jobs-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
      await refresh();
      tgHaptic('success');
    } catch (error) {
      tgHaptic('error');
      showError(errorBox, error.message || 'Не удалось загрузить видеофайл.');
    } finally {
      submitButton.disabled = false;
      submitButton.querySelector('span').textContent = 'Найти моменты';
    }
    return;
  }

  // Handle YouTube/Twitch URL
  const payload = {
    source_url: sourceUrl,
    clip_count: Number(document.querySelector('#clip-count').value),
    min_seconds: minSeconds,
    max_seconds: maxSeconds,
    render_height: Number(document.querySelector('#render-height').value),
    add_sfx: document.querySelector('#add-sfx') ? document.querySelector('#add-sfx').checked : false,
    rights_confirmed: document.querySelector('#rights').checked,
    cloud_processing_allowed: document.querySelector('#cloud-clip-allowed').checked,
  };
  submitButton.disabled = true; submitButton.querySelector('span').textContent = 'Добавляю в очередь…';
  try {
    const response = await fetch('/api/jobs', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload) });
    const data = await response.json(); if (!response.ok) throw new Error(apiError(data));
    form.reset(); document.querySelector('#clip-count').value = '3'; document.querySelector('#render-height').value = '720';
    jobs.unshift(data); render(); document.querySelector('.jobs-section').scrollIntoView({ behavior:'smooth', block:'start' }); await refresh();
    tgHaptic('success');
  } catch (error) { tgHaptic('error'); showError(errorBox, error.message || 'Не удалось создать задачу.'); }
  finally { submitButton.disabled = false; submitButton.querySelector('span').textContent = 'Найти моменты'; }
});

storyForm.addEventListener('submit', async event => {
  event.preventDefault(); hideError(storyError);
  tgHaptic('medium');
  const musicSelect = document.querySelector('#story-music');
  const payload = {
    topic: document.querySelector('#story-topic').value.trim(),
    story_kind: document.querySelector('#story-kind').value,
    language: document.querySelector('#story-language').value,
    duration_seconds: Number(document.querySelector('#story-duration').value),
    visual_style: document.querySelector('#story-style').value,
    render_height: Number(document.querySelector('#story-height').value),
    background_music: musicSelect ? musicSelect.value : 'lofi',
    cloud_processing_allowed: document.querySelector('#cloud-story-allowed').checked,
    ai_disclosure_confirmed: document.querySelector('#ai-disclosure').checked,
  };
  storySubmit.disabled = true; storySubmit.querySelector('span').textContent = 'Пишу и собираю…';
  try {
    const response = await fetch('/api/stories', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload) });
    const data = await response.json(); if (!response.ok) throw new Error(apiError(data));
    storyForm.reset(); document.querySelector('#story-duration').value = '45'; document.querySelector('#story-height').value = '720';
    jobs.unshift(data); render(); document.querySelector('.jobs-section').scrollIntoView({ behavior:'smooth', block:'start' }); await refresh();
    tgHaptic('success');
  } catch (error) { tgHaptic('error'); showError(storyError, error.message || 'Не удалось собрать Story Reel.'); }
  finally { storySubmit.disabled = false; storySubmit.querySelector('span').textContent = 'Собрать Story Reel'; }
});

planForm.addEventListener('submit', async event => {
  event.preventDefault(); hideError(planError);
  tgHaptic('medium');
  if (config && !config.plan_ready) return showError(planError, 'Для Creator Plan настройте локальную Ollama или явно подтверждённый cloud endpoint. Story Studio при этом может работать на локальном шаблоне.');
  const platforms = [...document.querySelectorAll('[name="plan-platform"]:checked')].map(input => input.value);
  if (!platforms.length) return showError(planError, 'Выберите хотя бы одну площадку.');
  const payload = {
    niche: document.querySelector('#plan-niche').value.trim(),
    audience: document.querySelector('#plan-audience').value.trim(),
    content_focus: document.querySelector('#plan-focus').value,
    platforms,
    plan_days: Number(document.querySelector('#plan-days').value),
    language: document.querySelector('#plan-language').value,
    cloud_processing_allowed: document.querySelector('#cloud-plan-allowed').checked,
  };
  planSubmit.disabled = true; planSubmit.querySelector('span').textContent = 'Собираю календарь…';
  try {
    const response = await fetch('/api/plans', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload) });
    const data = await response.json(); if (!response.ok) throw new Error(apiError(data));
    planForm.reset(); document.querySelectorAll('[name="plan-platform"]').forEach(input => input.checked = true);
    jobs.unshift(data); render(); document.querySelector('.jobs-section').scrollIntoView({ behavior:'smooth', block:'start' }); await refresh();
    tgHaptic('success');
  } catch (error) { tgHaptic('error'); showError(planError, error.message || 'Не удалось собрать контент-план.'); }
  finally { planSubmit.disabled = false; planSubmit.querySelector('span').textContent = 'Собрать план на неделю'; }
});

document.querySelectorAll('[data-idea]').forEach(button => button.addEventListener('click', () => {
  document.querySelector('#story-topic').value = button.dataset.idea; document.querySelector('#story-topic').focus();
}));

document.querySelectorAll('.tool-tab').forEach(button => button.addEventListener('click', () => {
  document.querySelectorAll('.tool-tab').forEach(tab => tab.classList.toggle('is-active', tab === button));
  document.querySelectorAll('.tool-panel').forEach(panel => panel.hidden = panel.id !== button.dataset.panel);
  if (button.dataset.panel === 'library-panel') {
    loadLibrary();
  }
  document.querySelector(`#${button.dataset.panel}`).scrollIntoView({ behavior:'smooth', block:'start' });
}));

document.querySelector('#refresh').addEventListener('click', () => { refresh(); loadLibrary(); });

// --- Startup ---------------------------------------------------------------

(async () => {
  initTheme();
  try {
    const response = await fetch('/api/config'); config = await response.json();
    const voice = config.piper_voice_configured ? 'Piper настроен' : 'eSpeak local';
    const provider = config.story_engine === 'local_template' ? 'локальный сценарный шаблон' : config.llm_provider === 'cloud' ? 'облачная LLM' : 'локальная LLM';
    runtimeStatus.textContent = `Whisper ${config.whisper_model} · ${provider} · ${voice}`;
    if (config.cloud_consent_required) {
      cloudClipConsent.hidden = false;
      cloudStoryConsent.hidden = false;
      cloudPlanConsent.hidden = false;
    }
    const limits = config.source_limits || {};
    const minutes = limits.minutes ? `${limits.minutes} мин` : 'без лимита времени';
    const megabytes = limits.megabytes ? `${limits.megabytes} МБ` : 'без лимита размера';
    const downloader = config.downloader || {};
    const network = downloader.proxy_configured ? 'proxy настроен' : `yt-dlp: ${downloader.impersonation || 'стандартный режим'}`;
    hardwareProfile.innerHTML = `<strong>CPU-профиль:</strong> Whisper ${esc(config.whisper_model)} · ${esc(config.whisper_cpu_threads)} потоков · FFmpeg ${esc(config.ffmpeg_threads)} потоков · источник: ${esc(minutes)}, ${esc(megabytes)} · ${esc(network)}.`;
  } catch {
    runtimeStatus.textContent = 'Локальный режим';
  }
  refresh();
  loadLibrary();
})();
