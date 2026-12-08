// Small touch helpers for the payment form. No framework needed.
(function () {
  function sync(form) {
    var checked = form.querySelector('input[name=method]:checked');
    var method = checked ? checked.value : 'CASH';
    var cash = method === 'CASH';
    form.querySelectorAll('.only-cash').forEach(function (el) { el.hidden = !cash; });
    form.querySelectorAll('.only-momo').forEach(function (el) { el.hidden = cash; });
    change(form);
  }
  function change(form) {
    var out = form.querySelector('.change');
    if (!out) return;
    var amount = parseFloat((form.elements.amount.value || '').replace(',', '.'));
    var got = parseFloat((form.elements.amount_received.value || '').replace(',', '.'));
    if (!isNaN(amount) && !isNaN(got) && got > amount) {
      var diff = Math.round((got - amount) * 100) / 100;
      out.textContent = 'Monnaie à rendre : ' + diff.toLocaleString('fr-FR') + ' FCFA';
    } else {
      out.textContent = '';
    }
  }
  function all() { document.querySelectorAll('form.pay').forEach(sync); }
  document.addEventListener('change', function (e) {
    var form = e.target.closest && e.target.closest('form.pay');
    if (form) sync(form);
  });
  document.addEventListener('input', function (e) {
    var form = e.target.closest && e.target.closest('form.pay');
    if (form) change(form);
  });
  document.addEventListener('htmx:afterSwap', all);
  document.addEventListener('DOMContentLoaded', all);
})();

// Search box and category chips: hide what does not match, nothing else.
(function () {
  function apply() {
    var box = document.querySelector('input[data-filter]');
    var term = box ? box.value.trim().toLowerCase() : '';
    var sel = box ? box.getAttribute('data-filter') : null;
    var chip = document.querySelector('.cat.on');
    var cat = chip ? chip.getAttribute('data-cat') : '';
    var shown = 0, total = 0;
    if (sel) document.querySelectorAll(sel).forEach(function (el) {
      var hay = (el.getAttribute('data-search') || el.textContent).toLowerCase();
      var ok = (!term || hay.indexOf(term) !== -1) &&
               (!cat || el.getAttribute('data-cat') === cat);
      el.hidden = !ok; total++; if (ok) shown++;
    });
    var none = document.querySelector('.nomatch');
    if (none) none.hidden = shown > 0 || total === 0;
  }
  document.addEventListener('input', function (e) {
    if (e.target.matches && e.target.matches('input[data-filter]')) apply();
  });
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('.cat');
    if (!b) return;
    document.querySelectorAll('.cat').forEach(function (c) { c.classList.toggle('on', c === b); });
    apply();
  });
})();

// Briefly highlight the bill line that just changed (the last line whose
// quantity or total differs from before the swap).
(function () {
  var before = {};
  document.addEventListener('htmx:beforeSwap', function () {
    before = {};
    document.querySelectorAll('#bill .lines li').forEach(function (li) {
      before[li.querySelector('strong').textContent] = li.querySelector('.amount').textContent;
    });
  });
  document.addEventListener('htmx:afterSwap', function () {
    document.querySelectorAll('#bill .lines li').forEach(function (li) {
      var name = li.querySelector('strong').textContent;
      if (before[name] !== li.querySelector('.amount').textContent) li.classList.add('flash');
    });
  });
})();
