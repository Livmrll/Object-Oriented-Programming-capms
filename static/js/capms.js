/* Front End Behaviour. Tabs, Show/Hide Password, File Pickers, Live Totals, Category Rows, Attendance Shortcuts */
(function () {
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const num = v => { const n = parseFloat(v); return isNaN(n) ? 0 : n; };

  // Log in / Create Account Toggle
  const tabs = $$('.seg [data-tab]');
  function showTab(name) {
    tabs.forEach(t => {
      const on = t.dataset.tab === name;
      t.classList.toggle('active', on);
      t.setAttribute('aria-selected', on);
    });
    $$('[data-panel]').forEach(p => { p.hidden = p.dataset.panel !== name; });
    const card = document.querySelector('[data-login-url]');
    const base = card ? card.dataset.loginUrl : location.pathname;
    history.replaceState(null, '', base + (name === 'register' ? '#register' : ''));
  }
  if (tabs.length) {
    tabs.forEach(t => t.addEventListener('click', () => showTab(t.dataset.tab)));
    $$('[data-switch]').forEach(b => b.addEventListener('click', () => showTab(b.dataset.switch)));
    const card = document.querySelector('[data-start-tab]');
    const start = (card && card.dataset.startTab) || (location.hash === '#register' ? 'register' : 'login');
    showTab(start);
  }

  // Show / Hide Password
  $$('.pw').forEach(w => {
    const input = $('input', w), btn = $('.eye', w);
    if (!input || !btn) return;
    btn.addEventListener('click', () => {
      const show = input.type === 'password';
      input.type = show ? 'text' : 'password';
      btn.classList.toggle('on', show);
      btn.setAttribute('aria-pressed', show);
      btn.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
    });
  });

  // File Pickers Show The Chosen File Name
  $$('[data-file]').forEach(w => {
    const input = $('input[type=file]', w), label = $('.file-label', w);
    if (!input || !label) return;
    input.addEventListener('change', () => {
      if (input.files[0]) { label.textContent = input.files[0].name; w.classList.add('has-file'); }
    });
  });

  // Live Totals For Grading Weights (Term, Component and Category Groups)
  const COLORS = ['#0F172A', '#64748B', '#CBD5E1'];
  function updateGroup(g) {
    const inputs = $$('.sum-input', g);
    const total = Math.round(inputs.reduce((a, i) => a + num(i.value), 0) * 100) / 100;
    const badge = $('[data-badge]', g);
    if (badge) {
      const ok = total === 100;
      badge.textContent = 'Total ' + total + '%';
      badge.classList.toggle('badge-ok', ok);
      badge.classList.toggle('badge-bad', !ok);
    }
    const bar = $('[data-bar]', g);
    if (bar) {
      bar.innerHTML = '';
      inputs.forEach((i, k) => {
        const s = document.createElement('span');
        s.style.flexGrow = Math.max(num(i.value), 0);
        s.style.background = COLORS[k % COLORS.length];
        bar.appendChild(s);
      });
    }
  }
  $$('.sum-group').forEach(g => { g.addEventListener('input', () => updateGroup(g)); updateGroup(g); });

  // "70% of Each Term" Labels Follow the Component Weight Input
  $$('[data-follow]').forEach(s => {
    const src = document.querySelector('[name="' + s.dataset.follow + '"]');
    const f = () => { s.textContent = num(src && src.value) + '% of each term'; };
    if (src) src.addEventListener('input', f);
    f();
  });

  // Add / Remove Category Rows
  $$('[data-add-cat]').forEach(b => b.addEventListener('click', () => {
    const box = b.closest('.cat-box'), rows = $('.cat-rows', box), tpl = document.getElementById('cat-row');
    rows.appendChild(tpl.content.cloneNode(true));
    updateGroup(box);
    $('.cat-name', rows.lastElementChild).focus();
  }));
  document.addEventListener('click', e => {
    const x = e.target.closest('[data-remove-cat]');
    if (!x) return;
    const box = x.closest('.cat-box');
    x.closest('.cat-row').remove();
    updateGroup(box);
  });

  // The Server Reads Categories as "Name: Weight" Lines, so Rebuild That Text on Save
  $$('form.weights-form').forEach(f => f.addEventListener('submit', () => {
    $$('.cat-box', f).forEach(box => {
      const lines = $$('.cat-row', box).map(r => {
        const n = $('.cat-name', r).value.replace(/:/g, '-').trim();
        const w = $('.sum-input', r).value.trim();
        return n ? n + ': ' + (w === '' ? '0' : w) : '';
      }).filter(Boolean);
      $('textarea', box).value = lines.join('\n');
    });
  }));

  // Attendance: Mark Everyone as Present
  $$('[data-mark-all]').forEach(b => b.addEventListener('click', () => {
    $$('.codes input[value="P"]').forEach(r => { r.checked = true; });
  }));

  // Results: apply a remark as soon as it is chosen.
  // With the remark on NONE the box shows the computed result (PASSED, FAILED, INC, ...),
  // but the list of choices always reads NONE / INC / FDA.
  $$('select[data-autosubmit]').forEach(s => {
    const first = s.options[0], shown = s.dataset.shown;
    const open = () => { if (shown) first.text = 'NONE'; };
    const close = () => { if (shown) first.text = shown; };
    s.addEventListener('focus', open);
    s.addEventListener('mousedown', open);
    s.addEventListener('blur', close);
    s.addEventListener('change', () => s.form.submit());
  });
})();
