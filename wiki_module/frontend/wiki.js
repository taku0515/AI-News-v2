/* wiki_module: クライアント JS (単一ファイル、依存なし) */
const WIKI_TYPES = ['人物','組織','製品・技術','事件・イベント'];
const WIKI_TYPE_ICONS = {'人物':'👤','組織':'🏢','製品・技術':'⚙️','事件・イベント':'📅'};
let wikiEntities = [], wikiTypeCounts = {}, wikiCurrent = null;
let wikiSearchTimer = null;

// ── helpers ──
function esc(s) { return String(s||'').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m])); }
async function api(url, opts) {
  const o = Object.assign({headers:{'Content-Type':'application/json'}}, opts || {});
  if (o.body && typeof o.body !== 'string') o.body = JSON.stringify(o.body);
  const r = await fetch(url, o);
  if (!r.ok && r.status !== 400) throw new Error('HTTP ' + r.status);
  return r.json();
}
function fmtTimeAgo(iso) {
  if (!iso) return '';
  try {
    const d = new Date(iso); const diff = (Date.now() - d.getTime()) / 1000;
    if (diff < 60) return `${Math.floor(diff)}秒前`;
    if (diff < 3600) return `${Math.floor(diff/60)}分前`;
    if (diff < 86400) return `${Math.floor(diff/3600)}時間前`;
    return `${Math.floor(diff/86400)}日前`;
  } catch (e) { return ''; }
}
function toast(msg) {
  const el = document.createElement('div');
  el.style.cssText = 'position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:var(--w-surface);color:var(--w-text);padding:10px 20px;border-radius:8px;border:1px solid var(--w-border);box-shadow:0 4px 16px rgba(0,0,0,0.2);z-index:200;font-size:13px';
  el.textContent = msg;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 3000);
}

// ── Markdown レンダラー (簡易) ──
function renderMd(md) {
  if (!md) return '';
  let h = md.replace(/\\n/g, '\n').replace(/\\t/g, '  ');
  h = h.replace(/([^\n])\n(#{1,3} )/g, '$1\n\n$2');
  h = h.replace(/(#{1,3} .+)\n([^\n#])/g, '$1\n\n$2');
  h = h.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
  h = h.replace(/^### (.+)$/gm, '<h3>$1</h3>');
  h = h.replace(/^## (.+)$/gm, '<h2>$1</h2>');
  h = h.replace(/^# (.+)$/gm, '<h1>$1</h1>');
  h = h.replace(/\[\[([^\]|\n]+?)(?:\|([^\]\n]+))?\]\]/g, (m, name, disp) => {
    const nm = name.trim();
    const lbl = (disp||nm).trim();
    return `<a class="wiki-link" onclick="searchAndOpen('${esc(nm)}');return false;">${esc(lbl)}</a>`;
  });
  h = h.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  h = h.replace(/^[-*] (.+)$/gm, '<li>$1</li>');
  h = h.replace(/(<li>[\s\S]+?<\/li>)(?=\n(?!<li>)|$)/g, '<ul>$1</ul>');
  h = h.split(/\n\n+/).map(b => {
    const t = b.trim(); if (!t) return '';
    if (/^<(h[1-6]|ul|ol|pre|blockquote)/.test(t)) return t;
    return '<p>' + t.replace(/\n/g, '<br>') + '</p>';
  }).join('\n');
  return h;
}

// ── 一覧読込 ──
async function loadEntities() {
  const d = await api('/wiki/api/entities?limit=200');
  wikiEntities = d.entities || [];
  wikiTypeCounts = d.type_counts || {};
  renderSidebar();
}
async function loadStats() {
  const s = await api('/wiki/api/stats');
  document.getElementById('stat-total').textContent = s.total || 0;
  document.getElementById('stat-links').textContent = s.links || 0;
  const pend = s.unprocessed_documents || 0;
  document.getElementById('stat-pending-pill').style.display = pend > 0 ? '' : 'none';
  document.getElementById('stat-pending').textContent = pend;
  document.getElementById('stat-backfill-pill').style.display = s.backfill && s.backfill.running ? '' : 'none';
}
function reloadEntities() { loadEntities().then(loadStats); }
async function triggerBackfill(btn) {
  btn.disabled = true; btn.innerHTML = '<span class="spin"></span> キュー投入中';
  try {
    await api('/wiki/api/backfill', {method:'POST'});
    toast('バックフィルを開始しました');
    setTimeout(loadStats, 1000);
  } catch (e) { toast('エラー: ' + e.message); }
  finally { btn.disabled = false; btn.innerHTML = '📥 取り込み'; }
}

// ── サイドバー ──
function renderSidebar() {
  const sb = document.getElementById('wiki-sidebar');
  const byType = {};
  WIKI_TYPES.forEach(t => byType[t] = []);
  wikiEntities.forEach(e => { if (byType[e.type]) byType[e.type].push(e); });
  let html = '';
  WIKI_TYPES.forEach(t => {
    const list = byType[t];
    const cnt = wikiTypeCounts[t] || list.length;
    html += `<div class="wiki-type-group">
      <div class="wiki-type-header" onclick="toggleType(this)">
        <span class="wiki-type-caret">▸</span>
        <span>${WIKI_TYPE_ICONS[t]} ${esc(t)}</span>
        <span class="wiki-type-count">${cnt}</span>
      </div>
      <div class="wiki-entity-list">`;
    if (list.length === 0) {
      html += '<div class="wiki-entity-item" style="color:var(--w-text3);font-style:italic">まだなし</div>';
    } else {
      list.slice(0, 80).forEach(e => {
        html += `<div class="wiki-entity-item" data-eid="${esc(e.id)}" onclick="openEntity('${esc(e.id)}')">
          <span>${esc(e.canonical_name)}</span>
          <span class="wmc">${e.mentions_count}</span>
        </div>`;
      });
    }
    html += '</div></div>';
  });
  sb.innerHTML = html;
}
function toggleType(h) { h.parentElement.classList.toggle('open'); }

// ── エンティティページ ──
async function openEntity(eid) {
  document.querySelectorAll('.wiki-entity-item').forEach(el => el.classList.toggle('active', el.dataset.eid === eid));
  document.getElementById('wiki-empty').style.display = 'none';
  const page = document.getElementById('wiki-page');
  page.style.display = 'block';
  page.innerHTML = '<div style="color:var(--w-text3);padding:40px 0;text-align:center">読み込み中...</div>';
  document.getElementById('wiki-right').innerHTML = '';
  try {
    const e = await api('/wiki/api/entity/' + encodeURIComponent(eid));
    if (e.error) { page.innerHTML = `<div style="color:#dc2626">${esc(e.error)}</div>`; return; }
    wikiCurrent = e;
    renderPage(e);
    renderRight(e);
  } catch (err) {
    page.innerHTML = `<div style="color:#dc2626">エラー: ${esc(err.message)}</div>`;
  }
}

function renderPage(e) {
  const aliases = (e.aliases || []).filter(a => a !== e.canonical_name);
  const page = document.getElementById('wiki-page');
  const hasBody = !!e.content_md;
  const hasWeb = !!e.web_context;
  const summaryHtml = e.summary ? renderMd(e.summary) : '<span style="color:var(--w-text3)">要約未生成</span>';
  const bodyMd = e.content_md ? renderMd(e.content_md) : '';
  const qEnc = encodeURIComponent(e.canonical_name);
  let html = `
    <h1 class="wiki-h1">${esc(e.canonical_name)}</h1>
    <div class="wiki-meta-row">
      <span class="wiki-type-badge">${WIKI_TYPE_ICONS[e.type]||''} ${esc(e.type)}</span>
      <span class="wiki-stat">言及 ${e.mentions_count}件</span>
      <span class="wiki-stat">閲覧 ${e.view_count||0}回</span>
      <span class="wiki-stat">重要度 ${Math.round(e.importance||0)}</span>
      ${e.updated_at ? `<span class="wiki-stat">更新 ${fmtTimeAgo(e.updated_at)}</span>` : ''}
      <span class="wiki-feedback-row">
        <button class="wiki-fb-btn up ${e.feedback_score>0?'active':''}" onclick="sendFeedback('${esc(e.id)}','up')">👍</button>
        <button class="wiki-fb-btn down ${e.feedback_score<0?'active':''}" onclick="sendFeedback('${esc(e.id)}','down')">👎</button>
      </span>
    </div>`;
  if (aliases.length) html += `<div style="font-size:12px;color:var(--w-text3);margin-bottom:14px"><b>別名:</b> ${aliases.map(esc).join(' · ')}</div>`;

  // 操作ボタン
  html += `<div class="wiki-action-row">
    <button class="wiki-btn primary" onclick="generatePage('${esc(e.id)}', ${hasBody})">${hasBody?'🔄 再生成':'🪄 Wikiを生成'}</button>`;
  if (window.WIKI_CONFIG.enableWebFetch) {
    html += `<button class="wiki-btn" onclick="fetchWeb('${esc(e.id)}', ${hasWeb})">${hasWeb?'🔄 Web再取得':'🌐 Web情報'}</button>`;
  }
  html += `<a class="wiki-btn" target="_blank" rel="noopener" href="https://www.google.com/search?q=${qEnc}">G</a>
    <a class="wiki-btn" target="_blank" rel="noopener" href="https://ja.wikipedia.org/wiki/${qEnc}">W</a>
  </div>`;

  html += `<div class="wiki-section"><h2>概要</h2><div class="wiki-md">${summaryHtml}</div></div>`;
  if (bodyMd) html += `<div class="wiki-section"><h2>詳細</h2><div class="wiki-md">${bodyMd}</div></div>`;
  if (e.web_context) {
    html += `<div class="wiki-section wiki-webinfo"><h2>🌐 Web情報 (Wikipedia)</h2>`;
    if (e.web_url) html += `<div style="margin-bottom:10px"><a href="${esc(e.web_url)}" target="_blank" rel="noopener">📄 Wikipedia 全文を読む →</a></div>`;
    html += `<div class="wiki-md">${renderMd(e.web_context)}</div></div>`;
  }
  if (e.predictions && window.WIKI_CONFIG.enablePredictions) {
    html += `<div class="wiki-section wiki-predictions"><h2>🔮 今後の予想</h2>
      <div class="wiki-pred-note">※AIによる推測です。実際の展開を保証するものではありません。</div>
      <div class="wiki-md">${renderMd(e.predictions)}</div></div>`;
  }

  // 関連エンティティ
  const relAll = [...(e.related||[]), ...(e.backlinks||[])];
  const seen = new Set();
  const relUniq = relAll.filter(r => { if (seen.has(r.id)) return false; seen.add(r.id); return true; });
  if (relUniq.length) {
    html += `<div class="wiki-section"><h2>関連エンティティ (${relUniq.length})</h2><div>`;
    relUniq.slice(0, 40).forEach(r => {
      html += `<span class="wiki-related-chip" onclick="openEntity('${esc(r.id)}')">${WIKI_TYPE_ICONS[r.type]||''} ${esc(r.canonical_name)} <span style="color:var(--w-text3)">${r.mentions_count}</span></span>`;
    });
    html += '</div></div>';
  }
  page.innerHTML = html;
}

function renderRight(e) {
  const right = document.getElementById('wiki-right');
  if (!e.documents || e.documents.length === 0) {
    right.innerHTML = '<div style="color:var(--w-text3);font-size:12px;padding:20px 0;text-align:center">関連ドキュメントなし</div>';
    return;
  }
  let html = `<div style="font-size:11px;color:var(--w-text3);font-weight:600;letter-spacing:1px;margin-bottom:10px">関連ドキュメント (${e.documents.length})</div>`;
  e.documents.slice(0, 30).forEach(d => {
    html += `<div class="wiki-doc-item">
      <div class="src">${esc(d.file_type)}</div>
      <div class="ttl">${esc(d.title)}</div>
      ${d.source_path ? `<div style="font-size:10px;color:var(--w-text3);margin-top:3px">${esc(d.source_path)}</div>` : ''}
    </div>`;
  });
  right.innerHTML = html;
}

// ── 操作 ──
async function generatePage(eid, isRegen) {
  const btn = event.target;
  const orig = btn.innerHTML;
  btn.disabled = true; btn.innerHTML = '<span class="spin"></span> 生成中 (30〜90秒)';
  try {
    const url = '/wiki/api/entity/' + encodeURIComponent(eid) + '/generate' + (isRegen?'?force=1':'');
    const r = await api(url, {method:'POST'});
    if (r.status !== 'ok') { toast('失敗: ' + (r.message||'unknown')); btn.disabled = false; btn.innerHTML = orig; return; }
    toast(r.cached ? '既存ページを表示' : '✨ 生成完了');
    openEntity(eid);
  } catch (e) { toast('エラー: ' + e.message); btn.disabled = false; btn.innerHTML = orig; }
}

async function fetchWeb(eid, isRefetch) {
  const btn = event.target;
  const orig = btn.innerHTML;
  btn.disabled = true; btn.innerHTML = '<span class="spin"></span> 取得中';
  try {
    const url = '/wiki/api/entity/' + encodeURIComponent(eid) + '/web-fetch' + (isRefetch?'?force=1':'');
    const r = await api(url, {method:'POST'});
    if (r.status === 'not_found') { toast('Wikipedia該当なし'); btn.disabled = false; btn.innerHTML = orig; return; }
    if (r.status !== 'ok') { toast('失敗: ' + (r.message||'unknown')); btn.disabled = false; btn.innerHTML = orig; return; }
    toast('🌐 取得完了');
    openEntity(eid);
  } catch (e) { toast('エラー: ' + e.message); btn.disabled = false; btn.innerHTML = orig; }
}

async function sendFeedback(eid, direction) {
  try {
    await api('/wiki/api/entity/' + encodeURIComponent(eid) + '/feedback', {method:'POST', body:{direction}});
    toast(direction === 'up' ? '👍 高評価' : '👎 低評価');
    openEntity(eid);
  } catch (e) { toast('エラー: ' + e.message); }
}

// ── 検索 ──
const sInput = document.getElementById('wiki-search-input');
const sRes = document.getElementById('wiki-search-results');
sInput.addEventListener('input', () => {
  clearTimeout(wikiSearchTimer);
  const q = sInput.value.trim();
  if (!q) { sRes.classList.remove('open'); return; }
  wikiSearchTimer = setTimeout(async () => {
    const r = await api('/wiki/api/search?q=' + encodeURIComponent(q));
    if (!r.results.length) { sRes.innerHTML = '<div class="wiki-sr-item" style="color:var(--w-text3)">該当なし</div>'; sRes.classList.add('open'); return; }
    sRes.innerHTML = r.results.map(x => `
      <div class="wiki-sr-item" onclick="openEntity('${esc(x.eid)}');closeSearch()">
        <span class="tp">${esc(x.type)}</span>${esc(x.canonical_name)}
      </div>`).join('');
    sRes.classList.add('open');
  }, 250);
});
function closeSearch() { sRes.classList.remove('open'); sInput.value=''; }
document.addEventListener('click', (e) => { if (!e.target.closest('.wiki-search-box')) closeSearch(); });

async function searchAndOpen(name) {
  const r = await api('/wiki/api/search?q=' + encodeURIComponent(name));
  if (r.results && r.results.length) openEntity(r.results[0].eid);
  else toast('Wiki未作成: ' + name);
}

// ── ダイジェスト ──
async function openDigest() {
  document.getElementById('digest-overlay').classList.add('open');
  const body = document.getElementById('digest-body');
  body.innerHTML = '<div style="text-align:center;padding:40px"><div class="spin"></div> 読み込み中...</div>';
  try {
    const d = await api('/wiki/api/digest');
    document.getElementById('digest-date').textContent = d.date || '';
    body.innerHTML = '<div class="wiki-md">' + renderMd(d.content_md || '本日の更新はありません。') + '</div>';
  } catch (e) { body.innerHTML = '<div style="color:#dc2626">エラー: ' + esc(e.message) + '</div>'; }
}
function closeDigest() { document.getElementById('digest-overlay').classList.remove('open'); }
async function regenerateDigest() {
  const body = document.getElementById('digest-body');
  body.innerHTML = '<div style="text-align:center;padding:40px"><div class="spin"></div> 生成中 (30〜60秒)...</div>';
  try {
    await api('/wiki/api/digest/generate?force=1', {method:'POST'});
    openDigest();
  } catch (e) { body.innerHTML = '<div style="color:#dc2626">エラー: ' + esc(e.message) + '</div>'; }
}

// ── 初期化 ──
(async function init() {
  await loadEntities();
  await loadStats();
  setInterval(loadStats, 8000);
})();
