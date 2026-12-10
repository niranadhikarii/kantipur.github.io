(function () {
  var bar = document.getElementById('syncbar');
  if (!bar) return;
  var state = document.getElementById('syncstate');
  var btns = [document.getElementById('refresh'), document.getElementById('refresh-full')];
  function busy(on) { btns.forEach(function (b) { if (b) b.disabled = on; }); }
  function poll() {
    fetch('/api/status', { headers: { 'X-Requested-With': 'bid-tracker' } })
      .then(function (r) { return r.json(); })
      .then(function (s) {
        if (s.running) { state.textContent = 'Sync running… (' + s.pending_pdfs + ' PDFs waiting)'; busy(true); setTimeout(poll, 3000); }
        else { state.textContent = 'Sync finished — reloading…'; location.reload(); }
      })
      .catch(function () { state.textContent = 'Lost contact with the server.'; busy(false); });
  }
  function start(full) {
    busy(true);
    state.textContent = 'Starting…';
    fetch('/api/refresh' + (full ? '?full=1' : ''), { method: 'POST', headers: { 'X-Requested-With': 'bid-tracker' } })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (res.ok || res.j.reason) { poll(); } else { state.textContent = 'Could not start a sync.'; busy(false); }
      })
      .catch(function () { state.textContent = 'Could not reach the server.'; busy(false); });
  }
  btns[0] && btns[0].addEventListener('click', function () { start(false); });
  btns[1] && btns[1].addEventListener('click', function () { if (confirm('Re-scan the whole notice list? This can take a while.')) start(true); });
  if (bar.dataset.running === '1') { busy(true); poll(); }
})();
