// Конструктор опроса: список вопросов, правка выбранного, телефон (phone.js) и описание правок. Вся форма уходит одним
// скрытым полем state; защиту от потери правок и Ctrl+S даёт catalog.js (form[data-catalog-editor]).
(() => {
  const root = document.querySelector('[data-survey-editor]');
  if (!root) return;
  const data = JSON.parse(document.getElementById('survey-editor-data').textContent);
  const writable = root.dataset.write === '1';
  const form = root.querySelector('form[data-survey-form]');
  const list = root.querySelector('[data-list]');
  const panelBox = form.querySelector('[data-question]');
  const textField = panelBox.querySelector('[data-text]');
  const optionList = panelBox.querySelector('[data-options]');
  const announcer = root.querySelector('[data-announce]');
  const confirmDialog = document.getElementById('admin-confirm');
  const { limits } = data;

  root.querySelector('[data-static]').hidden = true;

  // ---------------------------------------------------------------- состояние
  let nextUid = 1;
  const withUid = (item) => ({ ...item, uid: nextUid++ });
  const load = (source) => ({
    enabled: source.enabled,
    show_in_app: source.show_in_app,
    questions: source.questions.map((q) => withUid({ ...q, options: q.options.map((o) => withUid({ ...o })) })),
  });
  let state = load(data.state);
  let generalError = data.errors.questions || '';

  // Ошибки сервера приходят по номерам; привязываем их к самим вопросам, чтобы они переезжали вместе с ними.
  let firstError = null;
  Object.entries(data.errors).forEach(([key, message]) => {
    const match = key.match(/^questions\.(\d+)\.(?:(text|options)$|options\.(\d+)\.label$)/);
    const question = match && state.questions[match[1]];
    if (!question) return;
    const [, , field, index] = match;
    if (field) question[`${field}Error`] = message;
    else if (question.options[index]) question.options[index].error = message;
    firstError ??= { uid: question.uid, field: field || 'option', option: question.options[index]?.uid };
  });
  const hasError = (q) => Boolean(q.textError || q.optionsError || q.options.some((o) => o.error));
  let selected = firstError?.uid ?? state.questions[0]?.uid;

  const current = () => state.questions.find((q) => q.uid === selected);
  const indexOf = (question) => state.questions.indexOf(question);
  const serialize = (source) => JSON.stringify({
    enabled: source.enabled,
    show_in_app: source.show_in_app,
    questions: source.questions.map((q) => ({
      id: q.id,
      text: q.text,
      options: q.options.map((o) => ({ id: o.id, label: o.label, offers_trainer: o.offers_trainer })),
    })),
  });

  // ---------------------------------------------------------------- мелочи
  const plural = (number, one, few, many) => {
    const last = number % 10;
    const last2 = number % 100;
    if (last === 1 && last2 !== 11) return one;
    if (last >= 2 && last <= 4 && (last2 < 12 || last2 > 14)) return few;
    return many;
  };
  const announce = (message) => { announcer.textContent = message; };

  function element(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    Object.entries(props).forEach(([name, value]) => {
      if (name.startsWith('aria-') || name.startsWith('data-')) node.setAttribute(name, value);
      else node[name] = value;
    });
    node.append(...children);
    return node;
  }

  function button(label, title, className, disabled, onClick) {
    return element('button', {
      type: 'button', className, disabled, title, 'aria-label': title, onclick: onClick,
    }, label);
  }

  function setError(node, message, field) {
    node.hidden = !message;
    node.textContent = message || '';
    field?.toggleAttribute('aria-invalid', Boolean(message));
  }

  function confirmAction(message) {
    if (!confirmDialog?.showModal) return Promise.resolve(window.confirm(message));
    document.getElementById('admin-confirm-message').textContent = message;
    confirmDialog.querySelector('button[value="confirm"]').textContent = 'Удалить';
    confirmDialog.returnValue = 'cancel';
    confirmDialog.showModal();
    return new Promise((resolve) => {
      confirmDialog.addEventListener('close', () => resolve(confirmDialog.returnValue === 'confirm'), { once: true });
    });
  }

  // ---------------------------------------------------------------- список вопросов
  let dragged = null;

  function move(items, from, to) {
    if (to < 0 || to >= items.length || from === to) return false;
    items.splice(to, 0, ...items.splice(from, 1));
    return true;
  }

  function moveQuestion(question, to, focus) {
    if (!move(state.questions, indexOf(question), to)) return;
    renderList();
    renderQuestion();
    commit();
    announce(`Вопрос теперь ${to + 1} из ${state.questions.length}.`);
    if (!focus) return;
    const item = list.querySelector(`[data-uid="${question.uid}"]`);
    const same = item.querySelector(`[data-move="${focus}"]`);
    (same.disabled ? item.querySelector('[data-move]:not(:disabled)') : same)?.focus();
  }

  function fillItem(item, question) {
    const count = question.options.length;
    item.querySelector('.sv-pick-text').textContent = question.text.trim() || 'Новый вопрос';
    item.querySelector('.sv-pick-meta').textContent = `${count} ${plural(count, 'вариант', 'варианта', 'вариантов')}`;
    item.querySelector('.sv-pick-error').hidden = !hasError(question);
  }

  function renderList() {
    list.replaceChildren(...state.questions.map((question, index) => {
      const pick = element('button', {
        type: 'button', className: 'sv-pick', onclick: () => select(question.uid, true),
      },
      element('span', { className: 'le-node' }, String(index + 1)),
      element('span', { className: 'sv-pick-body' },
        element('strong', { className: 'sv-pick-text' }),
        element('span', { className: 'sv-pick-meta' }),
        element('span', { className: 'sv-pick-error' }, 'есть ошибка')));
      if (question.uid === selected) pick.setAttribute('aria-current', 'true');
      const item = element('li', { 'data-uid': question.uid }, pick);
      if (writable) {
        const last = state.questions.length - 1;
        const up = button('↑', `Поднять вопрос ${index + 1}`, 'secondary', index === 0,
          () => moveQuestion(question, index - 1, 'up'));
        const down = button('↓', `Опустить вопрос ${index + 1}`, 'secondary', index === last,
          () => moveQuestion(question, index + 1, 'down'));
        up.dataset.move = 'up';
        down.dataset.move = 'down';
        item.prepend(element('span', { className: 'sv-grip', title: 'Перетащить', 'aria-hidden': 'true' }, '⠿'));
        item.append(element('span', { className: 'sv-order' }, up, down));
        item.draggable = true;
        item.addEventListener('dragstart', (event) => {
          dragged = question;
          event.dataTransfer.effectAllowed = 'move';
          event.dataTransfer.setData('text/plain', String(index + 1));
          item.classList.add('is-dragged');
        });
        item.addEventListener('dragend', () => { dragged = null; item.classList.remove('is-dragged'); });
        item.addEventListener('dragover', (event) => {
          if (!dragged || dragged === question) return;
          event.preventDefault();
          item.classList.add(indexOf(dragged) < index ? 'is-after' : 'is-before');
        });
        item.addEventListener('dragleave', () => item.classList.remove('is-before', 'is-after'));
        item.addEventListener('drop', (event) => {
          if (!dragged) return;
          event.preventDefault();
          moveQuestion(dragged, index);
        });
      }
      fillItem(item, question);
      return item;
    }));
    const add = root.querySelector('[data-add-question]');
    if (add) add.disabled = state.questions.length >= limits.questions;
    setError(root.querySelector('[data-error="questions"]'), generalError);
  }

  function refreshItem(question) {
    const item = list.querySelector(`[data-uid="${question.uid}"]`);
    if (item) fillItem(item, question);
  }

  // ---------------------------------------------------------------- выбранный вопрос
  function renderQuestion() {
    const question = current();
    panelBox.hidden = !question;
    form.querySelector('[data-empty]').hidden = Boolean(question);
    if (!question) return;
    panelBox.querySelector('[data-question-title]').textContent = `Вопрос ${indexOf(question) + 1} из ${state.questions.length}`;
    if (textField.value !== question.text) textField.value = question.text;
    setError(panelBox.querySelector('[data-error="text"]'), question.textError, textField);
    setError(panelBox.querySelector('[data-error="options"]'), question.optionsError);
    renderOptions(question);
  }

  function renderOptions(question) {
    const last = question.options.length - 1;
    optionList.replaceChildren(...question.options.map((option, index) => {
      const error = element('span', { className: 'field-error', role: 'alert' });
      const input = element('input', {
        type: 'text', value: option.label, disabled: !writable, 'aria-label': `Вариант ${index + 1}`,
        placeholder: 'Подпись на кнопке',
      });
      setError(error, option.error, input);
      input.addEventListener('input', () => {
        option.label = input.value;
        option.error = question.optionsError = '';
        setError(error, '', input);
        refreshItem(question);
        commit();
      });
      const coach = element('input', { type: 'checkbox', checked: option.offers_trainer, disabled: !writable });
      coach.addEventListener('change', () => { option.offers_trainer = coach.checked; commit(); });
      const item = element('li', { 'data-uid': option.uid },
        input, error, element('label', { className: 'sv-check sv-coach' }, coach, element('span', {}, 'Предложить тренера')));
      if (writable) {
        const shift = (to, direction) => () => {
          if (!move(question.options, index, to)) return;
          renderOptions(question);
          commit();
          announce(`Вариант теперь ${to + 1} из ${question.options.length}.`);
          const row = optionList.querySelector(`[data-uid="${option.uid}"]`);
          const same = row.querySelector(`[data-move="${direction}"]`);
          (same.disabled ? row.querySelector('[data-move]:not(:disabled)') : same)?.focus();
        };
        const up = button('↑', `Поднять вариант ${index + 1}`, 'secondary', index === 0, shift(index - 1, 'up'));
        const down = button('↓', `Опустить вариант ${index + 1}`, 'secondary', index === last, shift(index + 1, 'down'));
        up.dataset.move = 'up';
        down.dataset.move = 'down';
        const remove = button('✕', `Убрать вариант ${index + 1}`, 'secondary', question.options.length <= limits.options_min,
          () => {
            question.options.splice(index, 1);
            question.optionsError = '';
            renderQuestion();
            refreshItem(question);
            commit();
            announce('Вариант убран.');
            optionList.querySelectorAll('input[type="text"]')[Math.min(index, question.options.length - 1)]?.focus();
          });
        item.append(element('span', { className: 'sv-order' }, up, down, remove));
      }
      return item;
    }));
    const add = panelBox.querySelector('[data-add-option]');
    if (add) add.disabled = question.options.length >= limits.options_max;
  }

  function select(uid, reveal) {
    selected = uid;
    list.querySelectorAll('.sv-pick').forEach((node) => {
      if (node.closest('li').dataset.uid === String(uid)) node.setAttribute('aria-current', 'true');
      else node.removeAttribute('aria-current');
    });
    renderQuestion();
    phone.refresh();
    // В одну колонку вопрос лежит под списком.
    if (reveal && window.matchMedia('(max-width: 759px)').matches) panelBox.scrollIntoView({ block: 'start' });
  }

  const blankOption = () => withUid({ id: null, label: '', offers_trainer: false });

  root.querySelector('[data-add-question]')?.addEventListener('click', () => {
    const question = withUid({ id: null, text: '', options: [blankOption(), blankOption()] });
    state.questions.push(question);
    selected = question.uid;
    generalError = '';
    renderList();
    renderQuestion();
    commit();
    announce(`Добавлен вопрос ${state.questions.length}. Напиши текст и варианты.`);
    textField.focus();
  });

  panelBox.querySelector('[data-add-option]')?.addEventListener('click', () => {
    const question = current();
    question.options.push(blankOption());
    question.optionsError = '';
    renderOptions(question);
    refreshItem(question);
    commit();
    optionList.querySelector('li:last-child input').focus();
  });

  panelBox.querySelector('[data-delete-question]')?.addEventListener('click', async () => {
    const question = current();
    const index = indexOf(question);
    const answered = data.answered[question.id] || 0;
    if (answered && !await confirmAction(`Удалить вопрос «${question.text.trim().replace(/[?.!…]+$/, '')}»? На него уже отвечали `
      + `(${answered} ${plural(answered, 'ответ', 'ответа', 'ответов')}). Прежние ответы останутся в разделе «Ответы». `
      + 'Вопрос исчезнет после сохранения.')) return;
    state.questions.splice(index, 1);
    selected = state.questions[Math.min(index, state.questions.length - 1)]?.uid;
    renderList();
    renderQuestion();
    commit();
    announce('Вопрос удалён. Изменение применится после сохранения.');
    (list.querySelector('[aria-current]') || root.querySelector('[data-add-question]'))?.focus();
  });

  textField.addEventListener('input', () => {
    const question = current();
    // Вопрос — одна строка: перенос из вставленного текста заменяем пробелом.
    if (/[\r\n]/.test(textField.value)) textField.value = textField.value.replace(/[\r\n]+/g, ' ');
    question.text = textField.value;
    question.textError = '';
    setError(panelBox.querySelector('[data-error="text"]'), '', textField);
    refreshItem(question);
    commit();
  });
  form.addEventListener('keydown', (event) => {
    // Enter в поле не должен сохранять весь опрос.
    if (event.key === 'Enter' && event.target.matches('textarea, input')) event.preventDefault();
  });

  // ---------------------------------------------------------------- когда показывать
  const switches = Array.from(root.querySelectorAll('[data-setting]'));
  function renderSwitches() {
    switches.forEach((input) => {
      input.checked = state[input.dataset.setting];
      if (input.dataset.setting === 'show_in_app') input.disabled = !writable || !state.enabled;
    });
    root.querySelector('[data-off]').hidden = state.enabled;
    root.querySelector('[data-preview-off]').hidden = state.enabled;
  }
  switches.forEach((input) => input.addEventListener('change', () => {
    state[input.dataset.setting] = input.checked;
    renderSwitches();
    commit();
  }));

  // ---------------------------------------------------------------- телефон и чат
  const panel = root.querySelector('[data-preview]');
  const chat = panel.querySelector('[data-chat]');
  let shown = null;

  const phone = window.NatriumPhone.create(panel, {
    request: ({ signal }) => {
      const body = new URLSearchParams({
        csrf_token: form.elements.namedItem('csrf_token').value,
        state: serialize(state),
        selected: String(Math.max(0, indexOf(current()))),
      });
      return fetch('/surveys/questions/preview', { method: 'POST', body, credentials: 'same-origin', signal });
    },
    onResult: (result) => { shown = result; draw(); },
    onTab: () => draw(),
    fieldTitle: (name) => {
      const [, question, , option] = name.split('.');
      if (question === undefined) return 'Вопросы';
      return `Вопрос ${Number(question) + 1}${option === undefined ? '' : `, вариант ${Number(option) + 1}`}`;
    },
  });

  // Сообщение бота — HTML Telegram. Повторяем только оформление, всё остальное остаётся текстом.
  const TAGS = ['B', 'STRONG', 'I', 'EM', 'U', 'S', 'CODE'];
  function rich(source) {
    const walk = (node) => Array.from(node.childNodes, (child) => {
      if (child.nodeType === Node.TEXT_NODE) return child.textContent;
      if (child.nodeType !== Node.ELEMENT_NODE) return '';
      return TAGS.includes(child.tagName) ? element(child.tagName.toLowerCase(), {}, ...walk(child)) : walk(child);
    }).flat();
    return walk(new DOMParser().parseFromString(source, 'text/html').body);
  }

  // Карточка опроса ниже шапки главной: при переходе к другому вопросу или итогу подводим к ней телефон.
  let framed = '';
  function revealCard(attempt = 0) {
    const frame = panel.querySelector('iframe');
    const card = frame?.contentDocument?.querySelector('.poll');
    // Ждём, пока кадр нарисует именно этот вопрос (или итог), а не прежний.
    const ready = phone.tab === 'done' ? card?.querySelector('.done')
      : card?.querySelector('h2')?.textContent === current()?.text.trim();
    if (ready && frame.clientHeight) {
      framed = `${phone.tab}:${selected}`;
      frame.contentWindow.scrollTo(0, card.getBoundingClientRect().top + frame.contentWindow.scrollY - 12);
    } else if (attempt < 20) {
      setTimeout(revealCard, 100, attempt + 1);
    }
  }

  function draw() {
    const visible = state.questions.length ? shown : null;
    const empty = panel.querySelector('[data-preview-empty]');
    if (empty) {
      empty.textContent = state.questions.length ? 'Заполни вопрос и варианты, чтобы увидеть экран.'
        : 'Добавь вопрос, чтобы увидеть экран.';
    }
    phone.show({ screen: visible?.screens[phone.tab] });
    if (visible && framed !== `${phone.tab}:${selected}`) revealCard();
    const message = visible?.chat[phone.tab];
    chat.hidden = !message;
    if (!message) return;
    chat.querySelector('[data-chat-text]').replaceChildren(...rich(message.text));
    chat.querySelector('[data-chat-buttons]').replaceChildren(
      ...message.buttons.map((label) => element('li', {}, label)));
  }

  // ---------------------------------------------------------------- полоса сохранения
  const bar = window.NatriumPhone.saveBar(form, {
    onReset: () => {
      state = load(data.saved);
      selected = state.questions[0]?.uid;
      generalError = '';
      renderAll();
      commit();
    },
  });

  function changes() {
    const saved = data.saved;
    const names = [];
    const byId = new Map(saved.questions.map((q) => [q.id, q]));
    const shape = (q) => JSON.stringify([q.text.trim(), q.options.map((o) => [o.id, o.label.trim(), o.offers_trainer])]);
    let content = false;
    if (state.enabled !== saved.enabled) names.push('отправка в чат');
    if (state.show_in_app !== saved.show_in_app) names.push('показ в Mini App');
    state.questions.forEach((question, index) => {
      const before = byId.get(question.id);
      if (before && shape(before) === shape(question)) return;
      names.push(before ? `вопрос ${index + 1}` : `новый вопрос ${index + 1}`);
      content = true;
    });
    const kept = new Set(state.questions.map((q) => q.id));
    saved.questions.forEach((question, index) => {
      if (kept.has(question.id)) return;
      names.push(`удалён вопрос ${index + 1}`);
      content = true;
    });
    const before = saved.questions.map((q) => q.id).filter((id) => kept.has(id));
    const after = state.questions.map((q) => q.id).filter((id) => byId.has(id));
    if (before.join() !== after.join()) {
      names.push('порядок');
      content = true;
    }
    return { names, content };
  }

  function describe({ names, content }) {
    const sentences = [`Изменено: ${names.join(', ')}.`];
    if (!state.enabled) {
      if (data.saved.enabled) sentences.push('Опрос перестанет приходить после этапов.');
    } else if (content || !data.saved.enabled) {
      sentences.push('Изменения увидят те, кто ещё проходит опрос, и все следующие ученики.');
    }
    sentences.push(data.open
      ? `Сейчас опрос проходят ${data.open} ${plural(data.open, 'ученик', 'ученика', 'учеников')}.`
        .replace('проходят 1 ', 'проходит 1 ')
      : 'Сейчас опрос никто не проходит.');
    if (content) sentences.push('Прежние ответы не меняются.');
    return sentences.join(' ');
  }

  function updateBar() {
    if (!bar.exists) return;
    const changed = changes();
    bar.update(changed.names.length > 0 || bar.unsaved, changed.names.length ? describe(changed)
      : bar.unsaved ? 'Правки не сохранены: проверь поля с ошибками.' : '');
  }

  function sync() {
    const field = form.elements.namedItem('state');
    field.value = serialize(state);
    field.dispatchEvent(new Event('input', { bubbles: true }));
  }

  function commit() {
    sync();
    updateBar();
    draw();
    phone.schedule();
  }

  function renderAll() {
    renderSwitches();
    renderList();
    renderQuestion();
  }

  renderAll();
  sync();
  updateBar();
  window.addEventListener('pageshow', () => { updateBar(); });
  if (state.questions.length) phone.refresh();
  // На узком экране кадр появляется только по кнопке «Посмотреть».
  root.querySelectorAll('[data-preview-open]').forEach((node) => node.addEventListener('click', () => {
    framed = '';
    draw();
  }));

  if (firstError) {
    const field = firstError.field === 'text' ? textField
      : firstError.field === 'option' ? optionList.querySelector(`[data-uid="${firstError.option}"] input`)
        : panelBox.querySelector('[data-add-option]');
    field?.focus({ preventScroll: true });
    // После кадра: к этому моменту уже видна полоса сохранения, и страница стала выше.
    requestAnimationFrame(() => requestAnimationFrame(() => field?.scrollIntoView({ block: 'center' })));
  }
})();
