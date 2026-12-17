/* WB 首頁「清除」按鈕（Portal-Heron 2026-12-06；12-07 移進首頁內容）。放法：頁面加 <div id="bh-purge"></div> 與 <script src="/static/purge-widget.js" defer></script>。
   有 #wb-root（WB 單頁）時，面板掛進首頁 .wb-home .wb-main（Arthur Panel 數量之下），換頁就收起，回首頁再掛回；沒有 #wb-root 時留在原位。
   顯示各節點 _to_delete 的件數與大小，連不上的節點標紅；按一次變成確認，再按一次才刪。 */
(function () {
  var root = document.getElementById('bh-purge'); if (!root) return;
  if (root.dataset.path && location.pathname.replace(/\/$/, '') !== root.dataset.path) { root.remove(); return; }
  var host = document.getElementById('wb-root');
  if (host) {
    root.remove(); root.removeAttribute('style');
    var place = function () { var main = host.querySelector('.wb-home .wb-main'); if (main && root.parentNode !== main) main.appendChild(root); };
    new MutationObserver(place).observe(host, {childList: true, subtree: true}); place();
  }
  var css = document.createElement('style');
  css.textContent = '#bh-purge{border:1px solid var(--line,#2a4a55);border-radius:8px;padding:12px 14px;margin:12px 0;font-size:14px}' +
    '#bh-purge h2{font-size:16px;margin:0 0 8px;display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}#bh-purge h2 small{font-weight:400;opacity:.7;font-size:12.5px}' +
    '#bh-purge table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}#bh-purge td,#bh-purge th{padding:4px 6px;border-bottom:1px solid var(--line,#2a4a55);text-align:left}' +
    '#bh-purge td.n{text-align:right;white-space:nowrap}#bh-purge .bad{color:#ff6b5e}#bh-purge .ok{color:#4fd1b5}#bh-purge .warn{color:#f2b84b}' +
    '#bh-purge .row{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:10px}#bh-purge button{font:inherit;min-height:36px;padding:6px 14px;border-radius:6px;cursor:pointer}' +
    '#bh-purge .go{background:#c0392b;color:#fff;border:1px solid #c0392b;font-weight:700}#bh-purge .go.arm{background:#ff6b5e}#bh-purge button[disabled]{opacity:.45;cursor:not-allowed}' +
    '#bh-purge .wrap{overflow-x:auto}#bh-purge details{margin-top:6px;font-size:12.5px}';
  document.head.appendChild(css);
  var pv = null, arm = 0, armTimer = null, polling = null;
  var csrf = function () { try { return localStorage.getItem('bh-csrf') || ''; } catch (e) { return ''; } };
  var esc = function (s) { return String(s).replace(/[&<>"']/g, function (c) { return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]; }); };
  var size = function (b) { if (b == null) return '—'; var u = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0; while (b >= 1024 && i < 4) { b /= 1024; i++; } return (i ? b.toFixed(1) : b) + ' ' + u[i]; };
  function draw(msg, job) {
    var rows = '', total = pv ? pv.total : null;
    (pv ? pv.nodes : []).forEach(function (n) {
      var st = job && job.nodes[n.name], res = '';
      if (st) res = st.state === 'running' ? '<span class="warn">刪除中…</span>' :
        st.state === 'done' ? '<span class="ok">刪了 ' + st.deleted + ' 件，回收 ' + size(st.freed_bytes) + '</span>' :
        st.state === 'changed' ? '<span class="warn">' + esc(st.error) + '</span>' :
        '<span class="bad">' + (st.deleted ? '刪了 ' + st.deleted + ' 件，' : '') + esc(st.error || ((st.failed || []).length + ' 件刪不掉')) + (job.fallback && job.fallback.looms && job.fallback.looms[n.name] ? '；已寫刪除卡＋blocked loom' : '') + '</span>';
      rows += n.ok
        ? '<tr><td>' + esc(n.name) + '</td><td class="n">' + n.items + ' 件</td><td class="n">' + size(n.bytes) + '</td><td class="n">' + (n.skipped ? '跳過 ' + n.skipped : '') + (n.excluded_count ? '<br>封存內 ' + n.excluded_count + ' 處不算' : '') + '</td><td>' +
          (n.pending ? '<span class="warn">這次先刪已掃完的；另有 ' + n.pending + ' 件沒掃完，下次再刪</span> ' : '') + (n.discovery_partial ? '<span class="warn">還有資料夾沒找完，下次繼續</span> ' : '') + (n.no_dest ? '<span class="warn">' + n.no_dest + ' 件沒記內容去處</span> ' : '') + res + '</td></tr>'
        : '<tr><td>' + esc(n.name) + '</td><td colspan="3" class="bad">連不上</td><td class="bad">' + esc(n.error || '') + ' ' + res + '</td></tr>';
    });
    var dirs = (pv ? pv.nodes : []).filter(function (n) { return n.ok && n.dirs.length; }).map(function (n) {
      return '<b>' + esc(n.name) + '</b><br>' + n.dirs.map(function (d) { return esc(d.path) + '｜' + d.items + ' 件｜' + size(d.bytes) + (d.skipped.length ? '｜跳過 ' + d.skipped.map(function (s) { return esc(s.path.split('/').pop()) + '（' + esc(s.reason) + '）'; }).join('、') : ''); }).join('<br>');
    }).join('<br>');
    var can = pv && pv.at && !pv.stale && total.items > 0 && !polling && !pv.scanning && !(pv.guard && !pv.guard.ok); // p1207-purgeguard
    root.innerHTML = '<h2>清除 _to_delete <small>' + (pv && pv.at ? '各節點盤點於 ' + new Date(pv.at).toLocaleTimeString('zh-TW', {hour12: false}) : '還沒有盤點結果') + (pv && pv.scanning ? '｜重新盤點中（只讀 Goose 與 Minun 的回收庫）' : '') + '</small></h2>' +
      '<div class="wrap"><table><tr><th>節點</th><th>件數</th><th>大小</th><th>跳過</th><th>狀態</th></tr>' + rows + '</table></div>' +
      (dirs ? '<details><summary>每個 _to_delete 的位置</summary>' + dirs + '</details>' : '') +
      '<div class="row"><button class="go' + (arm ? ' arm' : '') + '" id="bhp-go"' + (can ? '' : ' disabled') + '>' +
      (arm ? '確定刪除 ' + total.items + ' 件（' + size(total.bytes) + '）？再按一次' : '清除' + (pv ? '（' + total.items + ' 件，' + size(total.bytes) + '）' : '')) + '</button>' +
      '<button id="bhp-re"' + (polling ? ' disabled' : '') + '>重新盤點</button><span>' + esc(msg || '') + '</span></div>';
  }
  var scanWait = null;
  async function load(fresh) {
    if (!pv) root.innerHTML = '<h2>清除 _to_delete <small>盤點中…（第一次要幾分鐘）</small></h2>';
    try {
      var r = await fetch('/api/purge/preview' + (fresh ? '?fresh=1' : ''), {credentials: 'same-origin', cache: 'no-store'});
      if (r.status === 401 || r.status === 403) { root.remove(); return; }
      var j = await r.json(); if (!r.ok) throw new Error(j.detail || r.status); pv = j;
      draw(j.guard && !j.guard.ok ? '清除已停用：' + j.guard.why : j.scanning ? '' : !j.at || j.stale ? '請按重新盤點。只查 Goose 與 Minun 的回收庫。' : j.total.unreachable.length ? j.total.unreachable.join('、') + ' 連不上，按下去只會刪連得上的；連不上的會自動寫刪除卡' : '');
      clearTimeout(scanWait); if (j.scanning) scanWait = setTimeout(function () { load(false); }, 5000);
    } catch (e) { draw('盤點失敗：' + e.message); }
  }
  async function run() {
    var expect = {}; pv.nodes.forEach(function (n) { if (n.ok) expect[n.name] = n.digest; });
    try {
      var r = await fetch('/api/purge/run', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'x-csrf-token': csrf()}, body: JSON.stringify({expect: expect})});
      var j = await r.json(); if (!r.ok) throw new Error(j.detail || r.status); poll(j.run_id);
    } catch (e) { draw('沒刪：' + e.message); }
  }
  function poll(id) {
    polling = setInterval(async function () {
      try { var r = await fetch('/api/purge/run/' + id, {credentials: 'same-origin', cache: 'no-store'}); var job = await r.json();
        if (job.state === 'finished') { clearInterval(polling); polling = null;
          draw('完成：實際刪了 ' + job.deleted + ' 件，回收 ' + size(job.freed_bytes) + '。', job); setTimeout(function () { load(false); }, 4000); }
        else draw('刪除中…', job);
      } catch (e) { draw('讀不到進度，稍後重試'); }
    }, 2000);
    draw('刪除中…', {nodes: {}});
  }
  root.addEventListener('click', function (e) {
    if (e.target.id === 'bhp-re') { arm = 0; load(true); }
    if (e.target.id === 'bhp-go' && !e.target.disabled) {
      if (!arm) { arm = 1; draw(''); clearTimeout(armTimer); armTimer = setTimeout(function () { arm = 0; draw(''); }, 6000); }
      else { arm = 0; clearTimeout(armTimer); run(); }
    }
  });
  load(false);
})();
