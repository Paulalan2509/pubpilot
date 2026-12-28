// Light / dark / auto, remembered on this device only.
(function () {
  var root = document.documentElement;
  var dark = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  function stored() {
    try { var m = localStorage.getItem('pp-mode'); return m === 'light' || m === 'dark' ? m : 'auto'; }
    catch (e) { return 'auto'; }
  }
  function effective() {
    var m = stored();
    if (m !== 'auto') return m;
    return dark && dark.matches ? 'dark' : 'light';
  }
  function paint() {
    var m = stored();
    root.dataset.eff = effective();
    document.querySelectorAll('[data-mode-set]').forEach(function (b) {
      b.setAttribute('aria-pressed', b.getAttribute('data-mode-set') === m ? 'true' : 'false');
    });
    document.querySelectorAll('[data-mode-toggle]').forEach(function (b) {
      b.setAttribute('aria-label', effective() === 'dark' ? 'Passer en mode clair' : 'Passer en mode sombre');
    });
  }
  function save(m) {
    try { if (m === 'auto') localStorage.removeItem('pp-mode'); else localStorage.setItem('pp-mode', m); } catch (err) {}
    if (m === 'auto') delete root.dataset.mode; else root.dataset.mode = m;
    paint();
  }
  document.addEventListener('click', function (e) {
    var t = e.target.closest && e.target.closest('[data-mode-toggle]');
    if (t) { save(effective() === 'dark' ? 'light' : 'dark'); return; }
    var b = e.target.closest && e.target.closest('[data-mode-set]');
    if (b) save(b.getAttribute('data-mode-set'));
  });
  if (dark && dark.addEventListener) dark.addEventListener('change', paint);
  paint();
})();

// "Plus" sheet on phones: opens the full menu above the bottom tabs.
(function () {
  var sheet = document.getElementById('more-sheet');
  if (!sheet) return;
  var opener = document.querySelector('[data-more-open]');
  function setOpen(open) {
    sheet.hidden = !open;
    document.body.classList.toggle('more-open', open);
    if (opener) opener.setAttribute('aria-expanded', open ? 'true' : 'false');
  }
  document.addEventListener('click', function (e) {
    if (e.target.closest('[data-more-open]')) { setOpen(sheet.hidden); return; }
    if (!sheet.hidden && (e.target.closest('[data-more-close]') || e.target.closest('#more-sheet a'))) setOpen(false);
  });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !sheet.hidden) setOpen(false); });
  window.addEventListener('pageshow', function () { setOpen(false); });
})();
