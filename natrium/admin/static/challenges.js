// Мини-челленджи уровней: два места у уровня, перечень правок, телефон с экраном ученика и сообщением бота (phone.js).
// Форма и без скрипта отправляется обычным образом; защиту от потери правок и Ctrl+S даёт catalog.js.
(() => {
  const root = document.querySelector('[data-challenges]');
  if (!root) return;
  const rail = root.querySelector('[data-rail]');
  const wide = window.matchMedia('(min-width: 1200px)');
  const fitRail = () => { rail.open = wide.matches; };
  wide.addEventListener('change', fitRail);
  fitRail();
  root.querySelectorAll('[data-js-only]').forEach((node) => { node.hidden = false; });
  root.classList.add('is-js');

  const form = root.querySelector('[data-challenges-form]');
  const norm = (text) => text.replace(/\r\n?/g, '\n').trim();
  const places = Array.from(root.querySelectorAll('[data-place]'), (node) => {
    const part = (name) => node.querySelector(`[data-${name}]`);
    return {
      node, key: node.dataset.place, level: node.dataset.level, week: node.dataset.week, position: node.dataset.position,
      on: part('on'), text: part('text'), points: part('points'),
      orig: part('on') && { on: part('orig-on').value === '1', text: part('orig-text').value, points: part('orig-points').value },
    };
  });
  if (!places.length) return;
  const byKey = new Map(places.map((place) => [place.key, place]));
  const isOn = (place) => (place.on ? place.on.value === '1' : !place.node.classList.contains('is-gap'));
  const name = (place) => `Уровень ${place.position}, ${place.week}-я неделя`;

  const grow = CSS.supports('field-sizing', 'content') ? () => {} : (input) => {
    input.style.height = 'auto';
    input.style.height = `${input.scrollHeight + 2}px`;
  };

  /** Что изменено в месте по сравнению с тем, что было на странице; пусто — ничего. */
  function changes(place) {
    if (!place.on) return '';
    const on = isOn(place);
    if (on !== place.orig.on) return on ? 'добавлен челлендж' : 'челлендж убран';
    if (!on) return '';
    return [
      norm(place.text.value) !== norm(place.orig.text) && 'текст',
      place.points.value.trim() !== place.orig.points && 'очки',
    ].filter(Boolean).join(', ');
  }

  // ---------------------------------------------------------------- вид места
  function paint(place) {
    const on = isOn(place);
    if (place.on) {
      place.node.classList.toggle('is-gap', !on);
      place.node.querySelector('[data-filled]').hidden = !on;
      place.node.querySelector('[data-gap]').hidden = on;
      grow(place.text);
    }
    const { defaultText, defaultPoints } = place.node.dataset;
    if (place.on && defaultText !== undefined) {
      const modified = !on || norm(place.text.value) !== norm(defaultText) || place.points.value.trim() !== defaultPoints;
      place.node.querySelector('[data-modified]').hidden = !modified;
      place.node.querySelector('[data-default-button]').hidden = !modified;
    }
    const mine = places.filter((other) => other.level === place.level);
    const dots = root.querySelector(`[data-rail-level="${place.level}"] [data-dots]`);
    Array.from(dots.children).forEach((dot, index) => dot.classList.toggle('is-on', isOn(mine[index])));
    dots.setAttribute('aria-label', mine.map((other) => `${other.week}-я неделя: ${isOn(other) ? 'челлендж' : 'пропуск'}`).join(', '));
  }

  // ---------------------------------------------------------------- полоса сохранения
  const bar = form && window.NatriumPhone.saveBar(form, {
    onReset: () => {
      // Сброс формы не возвращает скрытые поля, изменённые скриптом.
      places.forEach((place) => { place.on.value = place.orig.on ? '1' : '0'; paint(place); });
      form.dispatchEvent(new Event('change'));
      update();
      phone.schedule();
    },
  });

  function update() {
    if (!bar?.exists) return;
    const list = places.map((place) => [place, changes(place)]).filter(([, what]) => what)
      .map(([place, what]) => `${name(place)}: ${what}`);
    const shown = list.slice(0, 4).join('; ') + (list.length > 4 ? `; и ещё ${list.length - 4}` : '');
    bar.update(list.length > 0 || bar.unsaved, list.length ? `${shown}.` : bar.unsaved ? 'Правки не сохранены.' : '');
  }

  // ---------------------------------------------------------------- телефон и чат
  const panel = root.querySelector('[data-preview]');
  const where = panel.querySelector('[data-where]');
  const chatBox = panel.querySelector('[data-chat-box]');
  const phoneBox = panel.querySelector('.le-phone');
  let active = places[0];
  let result = null;
  let aimed = 0;

  const phone = window.NatriumPhone.create(panel, {
    request: ({ signal }) => {
      const body = form ? new URLSearchParams(new FormData(form)) : new URLSearchParams({ csrf_token: root.dataset.csrf });
      body.set('level', active.level);
      body.set('week', active.week);
      return fetch(root.dataset.previewUrl, { method: 'POST', body, credentials: 'same-origin', signal });
    },
    onResult: (next) => { result = next; draw(); },
    onTab: () => draw(),
    fieldTitle: (key) => {
      const place = byKey.get(key.slice(key.indexOf(':') + 1));
      return place ? `${name(place)}, ${key.startsWith('points') ? 'очки' : 'текст'}` : 'Уровни';
    },
  });

  /** Обводит в кадре строку направления и подводит к ней экран. */
  function aim(attempt = 0) {
    clearTimeout(aimed);
    aimed = setTimeout(() => {
      const frame = panel.querySelector('iframe');
      const row = frame?.contentDocument?.querySelector('.chl-body:not([hidden])')?.closest('.chl-row')
        || frame?.contentDocument?.querySelectorAll('.chl .chl-row')[activeRow()];
      if (!row || !row.getClientRects().length) {
        if (attempt < 10) aim(attempt + 1); // кадр мог ещё не дорисовать экран
        return;
      }
      const box = row.closest('.chl').getBoundingClientRect();
      const own = row.getBoundingClientRect();
      const top = own.bottom - box.top < frame.clientHeight - 150 ? box.top : own.top;
      frame.contentWindow.scrollTo(0, top + frame.contentWindow.scrollY - 70);
    }, 150);
  }

  const activeRow = () => Number(result?.screen.cards.map((card) => card.view).find((view) => view?.type === 'challenges')
    ?.rows.findIndex((row) => row.expanded) ?? 0);

  function draw() {
    where.textContent = `Ученик-образец: ${active.week}-я неделя на уровне ${active.position}`;
    const inChat = phone.tab === 'chat';
    chatBox.hidden = !inChat || !result;
    phoneBox.hidden = inChat;
    if (!result) return;
    chatBox.querySelector('[data-chat]').replaceChildren(...window.NatriumPhone.rich(result.chat.text || ''));
    chatBox.querySelector('[data-chat-buttons]').replaceChildren(...(result.chat.buttons || []).map((label) => {
      const item = document.createElement('li');
      item.textContent = label;
      return item;
    }));
    phone.show({ screen: result.screen });
    if (!inChat) aim();
  }

  function select(place) {
    if (place === active) return;
    active.node.classList.remove('is-active');
    active = place;
    active.node.classList.add('is-active');
    draw();
    phone.schedule();
  }

  // ---------------------------------------------------------------- действия
  const placeOf = (target) => byKey.get(target.closest?.('[data-place]')?.dataset.place);

  /** Пишет в поля и сообщает об этом форме, чтобы catalog.js заметил правку. */
  function changed(place) {
    paint(place);
    update();
    select(place);
    place.on.dispatchEvent(new Event('input', { bubbles: true }));
    phone.schedule();
  }

  const center = root.querySelector('.le-center');
  center.addEventListener('focusin', (event) => { const place = placeOf(event.target); if (place) select(place); });
  center.addEventListener('click', (event) => {
    const place = placeOf(event.target);
    if (!place) return;
    select(place);
    if (event.target.closest('[data-add]')) {
      place.on.value = '1';
      if (!place.points.value.trim()) place.points.value = root.dataset.defaultPoints;
      changed(place);
      place.text.focus();
    } else if (event.target.closest('[data-remove]')) {
      place.on.value = '0';
      // Место и так было пропуском: набранное не оставляем невидимой правкой.
      if (!place.orig.on) { place.text.value = place.orig.text; place.points.value = place.orig.points; }
      changed(place);
      place.node.querySelector('[data-add]').focus();
    } else if (event.target.closest('[data-default-button]')) {
      place.on.value = '1';
      place.text.value = place.node.dataset.defaultText;
      place.points.value = place.node.dataset.defaultPoints;
      changed(place);
      place.text.focus();
    }
  });
  form?.addEventListener('input', (event) => {
    const place = placeOf(event.target);
    if (!place || event.target === place.on) return;
    if (event.target === place.text) grow(place.text);
    paint(place);
    update();
    phone.schedule();
  });
  form?.addEventListener('keydown', (event) => {
    // Enter в поле очков не должен сохранять всё направление.
    if (event.key === 'Enter' && event.target.matches('[data-points]')) event.preventDefault();
  });

  // На узком экране кадр появляется только по кнопке «Посмотреть».
  root.querySelectorAll('[data-preview-open]').forEach((node) => node.addEventListener('click', draw));
  window.addEventListener('pageshow', () => { places.forEach(paint); update(); });

  places.forEach(paint);
  update();
  const anchor = document.getElementById(decodeURIComponent(window.location.hash).slice(1));
  const wanted = root.querySelector('[aria-invalid="true"]')?.closest('[data-place]')
    || root.querySelector('.tx-theirs')?.closest('[data-place]');
  const start = byKey.get((wanted || anchor?.querySelector('[data-place]'))?.dataset.place);
  if (start) active = start;
  active.node.classList.add('is-active');
  draw();
  phone.refresh();
  if (wanted) {
    (wanted.querySelector('[aria-invalid="true"]') || wanted.querySelector('[data-text]'))?.focus({ preventScroll: true });
    // После кадра: к этому моменту уже видна полоса сохранения, и страница стала выше.
    requestAnimationFrame(() => requestAnimationFrame(() => wanted.scrollIntoView({ block: 'center' })));
  }
})();
