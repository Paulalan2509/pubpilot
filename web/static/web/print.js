/* Print pages: pick the paper (80 mm ticket or A4), remember it on this
   device, and open the print dialog. Works without any library. */
(function () {
  var KEY = 'pubpilot-print-format';
  var body = document.body;
  var pageStyle = document.getElementById('page-size');
  var buttons = document.querySelectorAll('[data-set-format]');

  function apply(format) {
    format = format === 'a4' ? 'a4' : 'ticket';
    body.dataset.fmt = format;
    body.className = 'fmt-' + format;
    pageStyle.textContent = format === 'a4'
      ? '@page { size: A4; margin: 14mm; }'
      : '@page { size: 80mm auto; margin: 3mm; }';
    buttons.forEach(function (b) {
      b.setAttribute('aria-pressed', b.dataset.setFormat === format ? 'true' : 'false');
    });
  }

  var saved = null;
  try { saved = localStorage.getItem(KEY); } catch (e) { /* private mode */ }
  apply(body.dataset.explicit === '1' ? body.dataset.fmt : (saved || body.dataset.fmt));

  buttons.forEach(function (b) {
    b.addEventListener('click', function () {
      apply(b.dataset.setFormat);
      try { localStorage.setItem(KEY, b.dataset.setFormat); } catch (e) { /* ignore */ }
    });
  });

  document.querySelectorAll('[data-print]').forEach(function (b) {
    b.addEventListener('click', function () { window.print(); });
  });

  if (body.dataset.auto === '1') {
    window.addEventListener('load', function () { setTimeout(window.print, 350); });
  }
})();
