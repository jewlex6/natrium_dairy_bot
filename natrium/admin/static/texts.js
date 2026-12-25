// Тексты по экранам: счёт изменений, подстановки, телефон или пузырь чата (phone.js). Форма и без скрипта
// сохраняется обычной отправкой; защиту от потери правок и Ctrl+S даёт catalog.js.
(() => {
  const root = document.querySelector('[data-texts]');
  if (!root) return;
  const rail = root.querySelector('[data-rail]');
  const wide = window.matchMedia('(min-width: 1200px)');
  const fitRail = () => { rail.open = wide.matches; };
  wide.addEventListener('change', fitRail);
  fitRail();

  const form = root.querySelector('[data-texts-form]');
  if (!form) return;
  const data = JSON.parse(document.getElementById('texts-data').textContent);
  root.querySelectorAll('[data-js-only]').forEach((node) => { node.hidden = false; });
  root.classList.add('is-js');

  const norm = (text) => text.replace(/\r\n?/g, '\n').trim();
  const fields = Array.from(form.querySelectorAll('[data-field]'), (node) => {
    const inputs = Array.from(node.querySelectorAll('[data-input]'));
    return {
      node, inputs, key: node.dataset.field, last: inputs[0],
      title: node.querySelector('[data-title]').textContent,
      orig: node.querySelector('[data-orig]').value,
      get value() { return inputs.map((input) => input.value).join('|'); },
    };
  });
  const byKey = new Map(fields.map((field) => [field.key, field]));
  const changed = () => fields.filter((field) => norm(field.value) !== norm(field.orig));

  const grow = CSS.supports('field-sizing', 'content') ? () => {} : (input) => {
    if (input.tagName !== 'TEXTAREA') return;
    input.style.height = 'auto';
    input.style.height = `${input.scrollHeight + 2}px`;
  };

  function mark(field) {
    const value = field.node.dataset.default;
    const modified = value !== undefined && norm(field.value) !== norm(value);
    field.node.querySelector('[data-modified]').hidden = !modified;
    const reset = field.node.querySelector('[data-default-button]');
    if (reset) reset.hidden = !modified;
  }

  // ---------------------------------------------------------------- полоса сохранения
  const bar = window.NatriumPhone.saveBar(form, { onReset: () => { fields.forEach(mark); update(); } });

  function describe(count) {
    const last = count % 10;
    const last2 = count % 100;
    const one = last === 1 && last2 !== 11;
    const word = one ? 'текст' : last >= 2 && last <= 4 && !(last2 >= 12 && last2 <= 14) ? 'текста' : 'текстов';
    const effect = data.section === 'trainer' ? 'Тренер увидит новый вариант в следующих сообщениях.'
      : `Ученики увидят ${one && count === 1 ? 'его' : 'их'} сразу: в Mini App — при следующем открытии или обновлении экрана, в чате — в новых сообщениях.`;
    return `Изменено ${count} ${word}. ${effect}`;
  }

  function update() {
    if (!bar.exists) return;
    const count = changed().length;
    bar.update(count > 0 || bar.unsaved, count ? describe(count) : bar.unsaved ? 'Правки не сохранены.' : '');
  }

  // ---------------------------------------------------------------- телефон и чат
  const panel = root.querySelector('[data-preview]');
  const chat = panel.querySelector('[data-chat]');
  const chatName = panel.querySelector('[data-chat-name]');
  let active = fields[0];
  let touched = false;
  let result = null;

  const phone = window.NatriumPhone.create(panel, {
    request: ({ signal }) => fetch(root.dataset.previewUrl, {
      method: 'POST', body: new URLSearchParams(new FormData(form)), credentials: 'same-origin', signal,
    }),
    onResult: (next) => {
      const first = !result;
      result = next;
      if (first && touched) reveal();
      draw();
      if (data.chat) {
        const [key] = Object.keys(next.errors);
        phone.note(key ? `«${byKey.get(key)?.title || key}»: ${next.errors[key]}` : '');
      }
    },
    onTab: () => draw(),
    fieldTitle: (key) => byKey.get(key)?.title || key,
  });

  const view = () => data.views.find((item) => item.id === phone.tab) || data.views[0];

  /** Самый длинный кусок текста без подстановок и тегов: по нему ищем место на экране. */
  function needle(field) {
    return field.value.replace(/<[^>]*>/g, '\n').split(/\{\w+\}|\||\n/)
      .map((piece) => piece.trim()).sort((a, b) => b.length - a.length)[0] || '';
  }

  const includes = (value, text) => (typeof value === 'string' ? value.includes(text)
    : Boolean(value) && typeof value === 'object' && Object.values(value).some((item) => includes(item, text)));

  /** Если текста нет на открытой вкладке, а на другой он есть, открываем её. */
  function reveal() {
    if (data.chat || data.views.length < 2) return;
    const state = /^app\.state\.([a-z]+)/.exec(active.key)?.[1];
    let target = data.views.find((item) => item.state && item.state === state);
    if (/^app\.nav\.(achievements|library|settings)$/.test(active.key)) target = data.views.find((item) => item.nav === 'more');
    const text = needle(active);
    if (!target && text.length >= 4 && result && !includes(result.screens[view().id], text)) {
      target = data.views.find((item) => includes(result.screens[item.id], text));
    }
    if (target && target.id !== view().id) panel.querySelector(`[data-tab="${target.id}"]`)?.click();
  }

  function draw() {
    if (data.chat) {
      chatName.textContent = active?.title || '';
      const source = result?.chat[active?.key];
      chat.classList.toggle('is-button', Boolean(active?.key.includes('.btn.')));
      if (source !== undefined) chat.replaceChildren(...window.NatriumPhone.rich(source));
      return;
    }
    if (!result) return;
    const shown = view();
    phone.show({ screen: result.screens[shown.id], state: shown.state, texts: result.texts, nav: shown.nav });
    phone.outline(touched ? needle(active) : '');
  }

  // ---------------------------------------------------------------- поля
  form.addEventListener('input', (event) => {
    const field = byKey.get(event.target.closest('[data-field]')?.dataset.field);
    if (!field) return;
    // Однострочная подпись: перенос из вставленного текста заменяем пробелом.
    if (field.node.dataset.kind !== 'multiline' && /[\r\n]/.test(event.target.value)) {
      event.target.value = event.target.value.replace(/[\r\n]+/g, ' ');
    }
    grow(event.target);
    mark(field);
    update();
    phone.schedule();
  });
  form.addEventListener('focusin', (event) => {
    if (!event.target.matches('[data-input]')) return;
    const field = byKey.get(event.target.closest('[data-field]').dataset.field);
    field.last = event.target;
    if (field === active && touched) return;
    active = field;
    touched = true;
    reveal();
    draw();
  });
  form.addEventListener('keydown', (event) => {
    // Enter в однострочном поле не должен сохранять весь раздел.
    if (event.key === 'Enter' && event.target.matches('[data-input]')
      && event.target.closest('[data-field]').dataset.kind !== 'multiline') event.preventDefault();
  });
  form.addEventListener('mousedown', (event) => {
    if (event.target.closest('[data-insert]')) event.preventDefault(); // курсор остаётся в поле
  });
  form.addEventListener('click', (event) => {
    const chip = event.target.closest('[data-insert]');
    const reset = event.target.closest('[data-default-button]');
    if (!chip && !reset) return;
    const field = byKey.get(event.target.closest('[data-field]').dataset.field);
    if (chip) {
      const input = field.last;
      input.focus();
      input.setRangeText(chip.dataset.insert, input.selectionStart, input.selectionEnd, 'end');
    } else {
      const forms = field.node.dataset.kind === 'plural'
        ? field.node.dataset.default.split('|') : [field.node.dataset.default];
      field.inputs.forEach((input, index) => { input.value = forms[index] ?? ''; });
      field.inputs[0].focus();
    }
    field.inputs.forEach((input) => input.dispatchEvent(new Event('input', { bubbles: true })));
  });

  // На узком экране кадр появляется только по кнопке «Посмотреть».
  root.querySelectorAll('[data-preview-open]').forEach((node) => node.addEventListener('click', draw));
  window.addEventListener('pageshow', () => { fields.forEach((field) => { field.inputs.forEach(grow); mark(field); }); update(); });

  fields.forEach((field) => { field.inputs.forEach(grow); mark(field); });
  update();
  phone.refresh();

  const wanted = form.querySelector('[aria-invalid="true"]')
    || form.querySelector('.tx-theirs')?.closest('[data-field]').querySelector('[data-input]')
    || byKey.get(decodeURIComponent(window.location.hash).slice(3))?.inputs[0];
  if (wanted) {
    wanted.focus({ preventScroll: true });
    // После кадра: к этому моменту уже видна полоса сохранения, и страница стала выше.
    requestAnimationFrame(() => requestAnimationFrame(() => wanted.scrollIntoView({ block: 'center' })));
  }
})();
