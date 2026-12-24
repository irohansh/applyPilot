"""JavaScript run inside each frame of the application page.

SCAN finds fillable fields, buttons, and blockers (login, CAPTCHA). It only
reads the page and tags elements with data-ap-* attributes so Python can
address them; it never clicks or types. Field IDs are stable across rescans.
"""

SCAN = r"""
(prefix) => {
  const norm = (s) => (s || '').replace(/[\s ]+/g, ' ').trim();
  const clip = (s, n) => { s = norm(s); return s.length > n ? s.slice(0, n) + '…' : s; };
  const byId = (id) => document.getElementById(id);
  const idsText = (ids) => norm((ids || '').split(/\s+/).map((i) => byId(i)?.innerText || '').join(' '));
  const REQ_MARK = /[*✱]\s*$|\(required\)\s*$/i;
  const SKIP_NAME = /captcha|recaptcha|honeypot|^h-captcha|^g-recaptcha/i;

  const visible = (el) => {
    if (!el.isConnected) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== 'hidden' && cs.display !== 'none' && parseFloat(cs.opacity || '1') > 0.05;
  };
  const ariaHidden = (el) => !!el.closest('[aria-hidden="true"], [inert]');
  const displayed = (el) => {   // for visually-hidden file inputs: not inside display:none
    for (let e = el; e; e = e.parentElement) { if (getComputedStyle(e).display === 'none') return false; }
    return true;
  };

  function containerLabel(el) {
    const c = el.closest('.application-question, .field, .form-field, .form-group, [class*="question"]');
    if (!c) return '';
    for (const l of c.querySelectorAll('.application-label, legend, label, [class*="label"]')) {
      if (l.contains(el)) continue;
      const t = norm(l.innerText);
      if (t) return t;
    }
    return '';
  }
  function groupLabel(el) {
    const g = el.closest('[role="radiogroup"], [role="group"]');
    if (g) {
      const t = idsText(g.getAttribute('aria-labelledby')) || norm(g.getAttribute('aria-label'));
      if (t) return t;
    }
    const fs = el.closest('fieldset');
    if (fs) { const lg = fs.querySelector('legend'); if (lg && norm(lg.innerText)) return norm(lg.innerText); }
    return containerLabel(el);
  }
  function ownLabel(el) {
    const t = idsText(el.getAttribute('aria-labelledby'));
    if (t) return t;
    if (el.id) {
      const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l && norm(l.innerText)) return norm(l.innerText);
    }
    if (norm(el.getAttribute('aria-label'))) return norm(el.getAttribute('aria-label'));
    const wrap = el.closest('label');
    if (wrap && norm(wrap.innerText)) return norm(wrap.innerText);
    return '';
  }
  function optionText(el) {
    if (el.id) {
      const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l && norm(l.innerText)) return norm(l.innerText);
    }
    const wrap = el.closest('label');
    if (wrap && norm(wrap.innerText)) return norm(wrap.innerText);
    return norm(el.getAttribute('aria-label') || el.value);
  }
  function hint(el) {
    return clip(idsText(el.getAttribute('aria-describedby')), 200);
  }
  // A fresh token per page load, so a reloaded or new page never reuses IDs.
  if (!window.__apDoc) window.__apDoc = Math.random().toString(36).slice(2, 8);
  function fid(el) {
    if (!el.dataset.apFid) {
      window.__apSeq = (window.__apSeq || 0) + 1;
      el.dataset.apFid = prefix + window.__apDoc + '_' + window.__apSeq;
    }
    return el.dataset.apFid;
  }
  function isRequired(el, label) {
    return !!(el.required || el.getAttribute('aria-required') === 'true' || REQ_MARK.test(label));
  }
  function cleanLabel(s) { return clip(s.replace(/\s*[*✱]\s*/g, ' ').replace(/\(required\)/ig, ''), 500); }
  function comboValue(el) {
    let c = el;
    for (let i = 0; i < 5 && c; i++) {
      c = c.parentElement;
      const v = c && c.querySelector('[class*="single-value"], [class*="singleValue"], [class*="multi-value__label"], [data-automation-id="selectedItem"]');
      if (v) return norm(v.innerText);
    }
    return '';
  }

  const HEAD = 'h1, h2, h3, h4, [role="heading"], [data-automation-id$="panelSetTitle"], [data-automation-id="pageHeaderText"]';
  function sectionOf(el) {
    let c = el;
    for (let i = 0; i < 8 && c; i++) {
      c = c.parentElement;
      if (!c) break;
      const hs = [...c.querySelectorAll(HEAD)].filter((h) => !h.contains(el) &&
        (h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING));
      if (hs.length) return clip(hs[hs.length - 1].innerText, 80);
    }
    return '';
  }

  const fields = [];
  const groups = new Map();   // radio/checkbox name -> field

  // Workday-style date pickers: MM / DD / YYYY section inputs as one field.
  const PART = { dateSectionMonth: 'MM', dateSectionDay: 'DD', dateSectionYear: 'YYYY' };
  for (const w of document.querySelectorAll('[data-automation-id="dateInputWrapper"]')) {
    const secs = [...w.querySelectorAll('input[data-automation-id^="dateSection"]')];
    if (!secs.length || !visible(w) || ariaHidden(w)) continue;
    secs.forEach((e) => { e.dataset.apSkip = '1'; });
    const first = secs[0];
    let raw = ownLabel(first);
    if (!raw || /^(month|day|year)$/i.test(raw)) raw = containerLabel(w) || groupLabel(first) || raw;
    const parts = secs.map((e) => PART[(e.getAttribute('data-automation-id') || '').replace(/-input$/, '')] || '');
    const vals = secs.map((e) => (e.value || '').trim());
    fields.push({ fid: fid(first), kind: 'date', label: cleanLabel(raw), required: isRequired(first, raw),
                  options: [], value: vals.every((v) => v && !/^(mm|dd|yyyy)$/i.test(v)) ? vals.join('/') : '',
                  name: '', id: first.id || '', autocomplete: '', input_type: 'date', hint: hint(first),
                  max_length: 0, parts });
  }

  // Workday-style drop-downs: a button that opens a listbox.
  for (const b of document.querySelectorAll('button[aria-haspopup="listbox"]')) {
    if (!visible(b) || ariaHidden(b) || b.disabled) continue;
    const cur = norm(b.innerText);
    let raw = '';
    if (b.id) { const l = document.querySelector(`label[for="${CSS.escape(b.id)}"]`); if (l) raw = norm(l.innerText); }
    if (!raw) raw = idsText(b.getAttribute('aria-labelledby'));
    const aria = norm(b.getAttribute('aria-label'));
    if (!raw && aria) raw = aria.replace(cur, '').replace(/\b(select one|required)\b/gi, '').trim();
    if (!raw) raw = containerLabel(b);
    const empty = !cur || /^(select one|select|choose one|choose|please select|-+)$/i.test(cur);
    fields.push({ fid: fid(b), kind: 'dropdown', label: cleanLabel(raw),
                  required: b.getAttribute('aria-required') === 'true' || /\brequired\b/i.test(aria) || REQ_MARK.test(raw),
                  options: [], value: empty ? '' : cur, name: b.name || '', id: b.id || '', autocomplete: '',
                  input_type: 'button', hint: hint(b), max_length: 0 });
  }

  for (const el of document.querySelectorAll('input, select, textarea')) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'password'].includes(type)) continue;
    if (el.disabled || el.dataset.apSkip || SKIP_NAME.test(el.name || '') || SKIP_NAME.test(el.id || '')) continue;
    if (ariaHidden(el)) continue;
    if (type === 'file') { if (!displayed(el)) continue; }
    else if (!visible(el) && !((type === 'radio' || type === 'checkbox') && el.closest('label') && visible(el.closest('label')))) continue;
    if (el.readOnly && el.getAttribute('role') !== 'combobox') continue;

    if (type === 'radio' || type === 'checkbox') {
      const sameName = el.name ? el.form ? [...el.form.querySelectorAll(`input[name="${CSS.escape(el.name)}"]`)]
                                         : [...document.querySelectorAll(`input[name="${CSS.escape(el.name)}"]`)] : [el];
      const isGroup = type === 'radio' || sameName.length > 1;
      if (isGroup) {
        const key = type + ':' + (el.name || fid(el));
        let g = groups.get(key);
        if (!g) {
          const raw = groupLabel(el) || ownLabel(el) || el.name;
          g = { fid: fid(el), kind: type === 'radio' ? 'radio' : 'checkboxes', label: cleanLabel(raw),
                required: false, options: [], value: [], name: el.name || '', id: el.id || '',
                autocomplete: '', input_type: type, hint: hint(el), max_length: 0, _raw: raw };
          groups.set(key, g); fields.push(g);
        }
        el.dataset.apFid = g.fid;
        el.dataset.apOpt = String(g.options.length);
        const opt = optionText(el);
        g.options.push(opt);
        if (el.checked) g.value.push(opt);
        g.required = g.required || isRequired(el, g._raw);
        continue;
      }
      const raw = ownLabel(el) || containerLabel(el) || el.name;
      fields.push({ fid: fid(el), kind: 'checkbox', label: cleanLabel(raw), required: isRequired(el, raw),
                    options: [], value: el.checked ? 'checked' : '', name: el.name || '', id: el.id || '',
                    autocomplete: '', input_type: type, hint: hint(el), max_length: 0 });
      continue;
    }

    let kind, options = [], value = '';
    let raw = ownLabel(el);
    if (type === 'file') {
      const g = el.closest('[role="group"]');
      raw = (g && idsText(g.getAttribute('aria-labelledby'))) || containerLabel(el) || raw;
      if (/^attach$/i.test(norm(raw))) raw = containerLabel(el) || raw;
      kind = 'file';
      value = el.files && el.files.length ? el.files[0].name : '';
    } else if (el.tagName === 'SELECT') {
      kind = el.multiple ? 'multiselect' : 'select';
      options = [...el.options].filter((o) => o.value !== '' && !o.disabled).map((o) => norm(o.text));
      value = [...el.selectedOptions].filter((o) => o.value !== '').map((o) => norm(o.text)).join(', ');
    } else if (el.getAttribute('role') === 'combobox' || el.getAttribute('aria-autocomplete') === 'list'
               || el.getAttribute('data-automation-id') === 'searchBox') {
      kind = 'combobox';
      value = comboValue(el) || el.value || '';
    } else {
      kind = el.tagName === 'TEXTAREA' ? 'textarea' : 'text';
      value = el.value || '';
    }
    if (!raw) raw = containerLabel(el) || norm(el.getAttribute('placeholder')) || el.name || '';
    fields.push({ fid: fid(el), kind, label: cleanLabel(raw), required: isRequired(el, raw), options, value,
                  name: el.name || '', id: el.id || '', autocomplete: el.getAttribute('autocomplete') || '',
                  input_type: type, hint: hint(el), max_length: el.maxLength > 0 ? el.maxLength : 0 });
  }
  for (const g of groups.values()) delete g._raw;
  for (const f of fields) {
    const e = document.querySelector(`[data-ap-fid="${f.fid}"]`);
    f.section = e ? sectionOf(e) : '';
    f.parts = f.parts || [];
  }

  const buttons = [];
  for (const b of document.querySelectorAll('button, input[type="submit"], input[type="button"], a, [role="button"]')) {
    if (!visible(b) || ariaHidden(b) || b.getAttribute('aria-haspopup') === 'listbox') continue;
    const text = clip(b.innerText || b.value || b.getAttribute('aria-label') || '', 80);
    if (!text) continue;
    if (!b.dataset.apBtn) { window.__apBtn = (window.__apBtn || 0) + 1; b.dataset.apBtn = prefix + window.__apDoc + '_b' + window.__apBtn; }
    buttons.push({ bid: b.dataset.apBtn, tag: b.tagName.toLowerCase(), text,
                   type: (b.getAttribute('type') || (b.tagName === 'BUTTON' ? 'submit' : '')).toLowerCase(),
                   in_form: !!b.closest('form'), href: b.tagName === 'A' ? (b.href || '') : '',
                   disabled: !!b.disabled || b.getAttribute('aria-disabled') === 'true' });
  }

  const password = [...document.querySelectorAll('input[type="password"]')].some((e) => visible(e) && !ariaHidden(e));
  const captcha = [...document.querySelectorAll('iframe')].some((f) => {
    const t = (f.title || '') + ' ' + (f.src || '');
    const r = f.getBoundingClientRect();
    return /captcha/i.test(t) && /challenge|bframe/i.test(t) && visible(f) && r.height > 150;
  }) || /verify (that )?you('re| are) (a )?human|are you a robot|checking your browser/i.test(document.body ? document.body.innerText.slice(0, 2000) : '');

  const errors = [];
  for (const e of document.querySelectorAll('[aria-invalid="true"]')) {
    if (visible(e) || e.dataset.apFid) errors.push({ fid: e.dataset.apFid || '', text: '' });
  }
  for (const e of document.querySelectorAll('[role="alert"], .error, .error-message, .field-error, [class*="helper-text--error"], [class*="error-text"], [class*="errorMessage"], [data-automation-id="errorMessage"], [data-automation-id="inputAlert"]')) {
    const t = clip(e.innerText, 160);
    if (!t || !visible(e)) continue;
    const owner = e.closest('.application-question, .field, .form-field, .form-group, fieldset, [class*="question"], [data-automation-id^="formField"]');
    const f = owner && owner.querySelector('[data-ap-fid]');
    errors.push({ fid: f ? f.dataset.apFid : '', text: t });
  }

  return { url: location.href, title: document.title, fields, buttons, password, captcha, errors,
           text: document.body ? clip(document.body.innerText, 4000) : '' };
}
"""

# Options of an open ARIA combobox (react-select etc.): the listbox it controls.
COMBO_OPTIONS = r"""
(el, token) => {
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden'; };
  const ids = (el.getAttribute('aria-controls') || el.getAttribute('aria-owns') || '').split(/\s+/).filter(Boolean);
  let lb = ids.map((i) => document.getElementById(i)).find(Boolean);
  if (!lb) {
    let c = el;
    for (let i = 0; i < 6 && c && !lb; i++) { c = c.parentElement; lb = c && c.querySelector('[role="listbox"]'); }
  }
  if (!lb) {   // portals (Workday): the visible listbox that just opened
    const all = [...document.querySelectorAll('[role="listbox"]')].filter(vis);
    lb = all[all.length - 1];
  }
  if (!lb) return [];
  let opts = [...lb.querySelectorAll('[role="option"]')];
  if (!opts.length) opts = [...lb.querySelectorAll('[data-automation-id="promptOption"]')];
  return opts.map((o, i) => {
    o.dataset.apComboOpt = token + ':' + i;
    return (o.innerText || '').replace(/\s+/g, ' ').trim();
  });
}
"""
