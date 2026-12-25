// Материалы полки: правка тут же, порядок, перенос (_materials.html). NatriumMaterials.mount нужен и редактору
// уровня; ниже него — страница «Материалы» с телефоном. Без сборщика.
(() => {
  const SAVED = { save: 'Материал сохранён.', create: 'Материал добавлен.', move: 'Порядок сохранён.',
    delete: 'Материал удалён.' };
  const LIBRARY_ROLES = ['library', 'onboarding'];

  function guessType(url) {
    let host = '';
    try { host = new URL(url.trim()).hostname.replace(/^www\./, ''); } catch { return null; }
    if (host === 't.me') return 'telegram_post';
    return host === 'youtu.be' || /(^|\.)youtube\.com$/.test(host) ? 'video' : null;
  }

  const read = (field) => (field.type === 'checkbox' ? (field.checked ? 'ready' : 'preparing') : field.value);
  const stored = (field) => {
    if (field.type === 'checkbox') return field.defaultChecked ? 'ready' : 'preparing';
    if (field.tagName !== 'SELECT') return field.defaultValue;
    return (Array.from(field.options).find((option) => option.defaultSelected) || field.options[0]).value;
  };
  const fieldsOf = (item) => Array.from(item.querySelectorAll('[data-field]'));
  const fieldOf = (item, name) => item.querySelector(`[data-field="${name}"]`);
  const isDirty = (item) => fieldsOf(item).some((field) => read(field) !== stored(field));
  /** Полка, на которой материал окажется после сохранения. */
  const targetOf = (item) => fieldOf(item, 'shelf')?.value || item.dataset.shelf;

  function values(item) {
    const result = Object.fromEntries(fieldsOf(item).map((field) => [field.dataset.field, read(field)]));
    if (!targetOf(item).startsWith('level-')) {
      result.role = LIBRARY_ROLES.includes(item.dataset.role) ? item.dataset.role : 'library';
    }
    return result;
  }

  function sync(item) {
    const whenLabel = item.querySelector('[data-level-only]');
    if (whenLabel) whenLabel.hidden = !targetOf(item).startsWith('level-');
    item.classList.toggle('is-dirty', isDirty(item));
  }

  /**
   * box — контейнер со списком (сервер присылает его целиком после каждого изменения).
   * view — "editor" или полка страницы. onResult(result) — после изменения; onDraft(item) — ввод в материале;
   * onSelect(item) — открыт или выбран другой материал (null — закрыт).
   */
  function mount(box, { csrf, view, status, onResult, onDraft = () => {}, onSelect = () => {} }) {
    const dialog = document.getElementById('admin-confirm');
    let busy = false;
    const items = () => Array.from(box.querySelectorAll('[data-material]'));
    const find = (key) => box.querySelector(`[data-material="${key}"]`);
    const detailsOf = (item) => (item.matches('details') ? item : item.querySelector('details'));
    const unhide = () => box.querySelectorAll('[data-js-only]').forEach((node) => { node.hidden = false; });
    const focusField = (item) => {
      const field = fieldOf(item, 'url') || item.querySelector('summary');
      field.focus({ preventScroll: true });
      item.scrollIntoView({ block: 'nearest' });
    };

    function showErrors(item, errors, message) {
      // Уровень и тему задаёт выбор «Где лежит».
      const named = Object.fromEntries(Object.entries(errors).map(([key, text]) => [
        key === 'level_id' || key === 'topic' ? 'shelf' : key, text]));
      item.querySelectorAll('[data-error]').forEach((node) => {
        const text = named[node.dataset.error];
        node.hidden = !text;
        node.textContent = text || '';
        fieldOf(item, node.dataset.error)?.toggleAttribute('aria-invalid', Boolean(text));
      });
      const rest = Object.entries(named).filter(([key]) => !item.querySelector(`[data-error="${key}"]`));
      const general = item.querySelector('.mt-error');
      const text = message || rest.map(([, value]) => value).join(' ');
      general.hidden = !text;
      general.textContent = text;
    }

    /** Новый список с сервера, не теряя несохранённый ввод в остальных материалах. */
    function replace(result, savedKey) {
      const kept = new Map(items().filter((item) => item.dataset.material !== savedKey && isDirty(item))
        .map((item) => [item.dataset.material, item]));
      const open = new Set(items().filter((item) => detailsOf(item).open).map((item) => item.dataset.material));
      box.innerHTML = result.html;
      unhide();
      items().forEach((item) => {
        const key = item.dataset.material;
        if (open.has(key) && !(savedKey === 'new' && key === 'new')) detailsOf(item).open = true;
        const old = kept.get(key);
        if (!old) return;
        fieldsOf(old).forEach((field) => {
          const next = fieldOf(item, field.dataset.field);
          if (!next) return;
          if (field.type === 'checkbox') next.checked = field.checked;
          else next.value = field.value;
        });
        detailsOf(item).open = true;
        // Версию берём новую, только если запись изменили мы сами (перестановка): чужую правку не затрём.
        if (old.dataset.stamp && !result.touched.includes(Number(key))) item.dataset.stamp = old.dataset.stamp;
        if (key === 'new') item.dataset.requestKey = old.dataset.requestKey;
        sync(item);
      });
    }

    async function send(item, action, path, fields) {
      if (busy) return;
      busy = true;
      const key = item.dataset.material;
      const before = items().map((node) => node.dataset.material).filter((id) => id !== 'new');
      const body = new URLSearchParams({ csrf_token: csrf, view: box.dataset.view || view, ...fields });
      showErrors(item, {}, '');
      status.textContent = action === 'move' ? 'Сохраняем порядок…' : 'Сохраняем материал…';
      try {
        const response = await fetch(`/catalog/content/shelf/${item.dataset.shelf}${path}`,
          { method: 'POST', body, credentials: 'same-origin' });
        const result = await response.json();
        if (!response.ok) {
          status.textContent = '';
          showErrors(item, result.errors || {}, result.message || '');
          return;
        }
        if (result.view) box.dataset.view = result.view;
        replace(result, key);
        status.textContent = SAVED[action];
        let current = find(result.id);
        if (action === 'save' && !current) {
          // Материал ушёл из очереди: открываем следующий пустой.
          const from = before.indexOf(key);
          const next = [...before.slice(from + 1), ...before.slice(0, from)].find((id) => find(id));
          current = next ? find(next) : null;
          if (current) {
            detailsOf(current).open = true;
            focusField(current);
          }
        } else if (current) {
          current.querySelector('summary').focus({ preventScroll: true });
          current.scrollIntoView({ block: 'nearest' });
        }
        onSelect(current && detailsOf(current).open ? current : null);
        onResult?.(result);
      } catch {
        status.textContent = '';
        showErrors(item, {}, 'Не удалось сохранить. Проверь связь или войди заново.');
      } finally {
        busy = false;
      }
    }

    function confirmDelete(title) {
      const message = `Удалить материал «${title}»? Вместе с ним исчезнут отметки «изучено».`;
      if (!dialog?.showModal) return Promise.resolve(window.confirm(message));
      document.getElementById('admin-confirm-message').textContent = message;
      dialog.querySelector('button[value="confirm"]').textContent = 'Удалить';
      dialog.returnValue = 'cancel';
      dialog.showModal();
      return new Promise((resolve) => {
        dialog.addEventListener('close', () => resolve(dialog.returnValue === 'confirm'), { once: true });
      });
    }

    function save(item) {
      const key = item.dataset.material;
      if (key === 'new') {
        send(item, 'create', '', { ...values(item), request_key: item.dataset.requestKey });
        return;
      }
      if (targetOf(item) !== item.dataset.shelf && items().some((other) => other !== item && isDirty(other))) {
        showErrors(item, {}, 'Сначала сохрани другие изменённые материалы: перенос открывает другую полку.');
        return;
      }
      send(item, 'save', `/${key}`, { ...values(item), updated_at: item.dataset.stamp });
    }

    box.addEventListener('click', async (event) => {
      const summary = event.target.closest('summary');
      if (summary) {
        const item = summary.closest('[data-material]');
        // Клик приходит до раскрытия: open ещё старый.
        if (item) onSelect(detailsOf(item).open ? null : item);
        return;
      }
      const button = event.target.closest('button');
      if (!button) return;
      const item = button.closest('[data-material]');
      const { materialMove } = button.dataset;
      if (materialMove) {
        send(item, 'move', `/${item.dataset.material}/move`,
          { direction_step: materialMove, updated_at: item.dataset.stamp });
      } else if (button.hasAttribute('data-material-save')) {
        save(item);
      } else if (button.hasAttribute('data-material-delete')) {
        const title = item.querySelector('.mt-title').textContent;
        if (await confirmDelete(title)) {
          send(item, 'delete', `/${item.dataset.material}/delete`, { updated_at: item.dataset.stamp });
        }
      }
    });

    function edited(event) {
      const item = event.target.closest('[data-material]');
      const name = event.target.dataset.field;
      if (!item || !name) return;
      if (name === 'source_type') item.dataset.typeChosen = '1';
      if (name === 'status') item.dataset.readyChosen = '1';
      if (name === 'url' && item.dataset.material === 'new' && !item.dataset.typeChosen) {
        const type = fieldOf(item, 'source_type');
        type.value = guessType(event.target.value) || stored(type);
      }
      // У пустого материала появились текст или ссылка — он готов, если переключатель не трогали.
      if ((name === 'url' || name === 'body') && item.hasAttribute('data-empty') && !item.dataset.readyChosen) {
        const ready = fieldOf(item, 'status');
        ready.checked = Boolean(fieldOf(item, 'url').value.trim() || fieldOf(item, 'body').value.trim())
          || ready.defaultChecked;
      }
      sync(item);
      onDraft(item);
    }
    box.addEventListener('input', edited);
    box.addEventListener('change', edited); // списки и переключатель в части браузеров шлют только change
    box.addEventListener('focusin', (event) => {
      const item = event.target.closest('[data-material]');
      if (item && event.target.matches('[data-field]')) onSelect(item);
    });
    // Enter в поле материала сохраняет материал, а не форму вокруг.
    box.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter' || event.target.tagName !== 'INPUT') return;
      event.preventDefault();
      save(event.target.closest('[data-material]'));
    });
    window.addEventListener('beforeunload', (event) => {
      if (!items().some(isDirty)) return;
      event.preventDefault();
      event.returnValue = '';
    });

    // «Отменить правки» уровня сбрасывает и поля материалов внутри той же формы.
    box.closest('form')?.addEventListener('reset', () => setTimeout(() => items().forEach(sync)));

    unhide();
    return { items, find, save };
  }

  window.NatriumMaterials = { mount };

  // ---------------------------------------------------------------- страница «Материалы»
  const root = document.querySelector('[data-materials-page]');
  if (!root) return;
  const rail = root.querySelector('[data-rail]');
  const wide = window.matchMedia('(min-width: 1200px)');
  const fitRail = () => { rail.open = wide.matches; };
  wide.addEventListener('change', fitRail);
  fitRail();

  const box = root.querySelector('[data-materials]');
  if (!box) return; // результаты поиска
  const writable = root.dataset.write === '1';
  const status = root.querySelector('[data-material-status]');
  const panel = root.querySelector('[data-preview]');
  const chatBox = panel.querySelector('[data-chat-box]');
  const chat = panel.querySelector('[data-chat]');
  const chatName = panel.querySelector('[data-chat-name]');
  const phoneBox = panel.querySelector('.le-phone');
  const themes = panel.querySelector('.le-switches');
  const tablist = panel.querySelector('[role="tablist"]');
  const empty = panel.querySelector('[data-preview-empty]');
  box.dataset.view = root.dataset.view;

  let activeKey = box.querySelector('[data-material] details[open]')?.closest('[data-material]').dataset.material || null;
  let result = null;
  let wantedTab = 'task';
  let materials = null;

  const active = () => (activeKey ? box.querySelector(`[data-material="${activeKey}"]`) : null);

  /** Чей экран показывать: открытого материала (с учётом переноса), иначе самой полки. */
  function shownShelf() {
    const item = active();
    if (item) return targetOf(item);
    const view = box.dataset.view;
    return view === 'todo' ? box.querySelector('[data-material]')?.dataset.shelf : view;
  }

  function drafts() {
    return Array.from(box.querySelectorAll('[data-material]'))
      .filter((item) => isDirty(item) || (item === active() && item.dataset.material === 'new'))
      .map((item) => ({ id: item.dataset.material, shelf: item.dataset.shelf, target: targetOf(item), ...values(item) }));
  }

  const phone = window.NatriumPhone.create(panel, {
    request: ({ signal }) => fetch('/catalog/content/preview', {
      method: 'POST', credentials: 'same-origin', signal,
      body: new URLSearchParams({ csrf_token: root.dataset.csrf, shelf: shownShelf(), active: activeKey || '',
        drafts: JSON.stringify(writable ? drafts() : []) }),
    }),
    onResult: (next) => {
      result = next;
      draw();
    },
    onTab: (tab) => {
      wantedTab = tab;
      draw();
    },
    fieldTitle: (name) => ({ title: 'Название', url: 'Ссылка', body: 'Текст', status: 'Готов', role: 'Когда придёт в чат',
      source_type: 'Тип', level_id: 'Где лежит', topic: 'Где лежит' })[name] || name,
  });

  function draw() {
    if (!result) return;
    const hidden = result.shelf === 'hidden';
    const byLevel = result.shelf.startsWith('level-');
    const names = hidden ? [] : byLevel ? ['task', 'library', 'chat'] : ['library'];
    panel.querySelectorAll('[role="tab"]').forEach((tab) => { tab.hidden = !names.includes(tab.dataset.tab); });
    tablist.hidden = names.length < 2;
    const tab = names.includes(wantedTab) ? wantedTab : names[0];
    if (tab && tab !== phone.tab) {
      const wanted = wantedTab;
      phone.select(tab);
      wantedTab = wanted; // выбор человека не меняется, когда вкладки нет у этой полки
    }
    const inChat = tab === 'chat';
    chatBox.hidden = !inChat;
    phoneBox.hidden = inChat;
    themes.hidden = inChat;
    if (inChat) {
      chatName.textContent = `В чате на ${result.day}-й день задания`;
      chat.replaceChildren(...result.chat.map((body) => {
        const bubble = document.createElement('div');
        bubble.className = 'tx-bubble';
        bubble.append(...window.NatriumPhone.rich(body));
        return bubble;
      }));
      return;
    }
    if (empty) empty.textContent = hidden ? 'Ученики этот материал не видят: показывать нечего.' : 'Загружаем экран ученика…';
    phone.show({ screen: result.screens[tab] });
    phone.outline(active() ? result.needle : '');
  }

  function preview(soon) {
    if (!shownShelf()) {
      result = null;
      phone.show({});
      if (empty) empty.textContent = 'Здесь появится экран открытого материала.';
      return;
    }
    if (soon) phone.schedule();
    else phone.refresh();
  }

  function select(item) {
    const key = item?.dataset.material || null;
    if (key === activeKey) return;
    activeKey = key;
    preview();
  }

  materials = mount(box, {
    csrf: root.dataset.csrf, view: root.dataset.view, status,
    onSelect: select,
    onDraft: () => preview(true),
    onResult: (next) => {
      rail.innerHTML = next.rail;
      window.history.replaceState(null, '', next.url);
      const left = box.dataset.view === 'todo' ? box.querySelectorAll('[data-material]').length : null;
      if (left !== null) status.textContent += left ? ` Осталось заполнить: ${left}.` : ' Всё заполнено.';
      preview();
    },
  });

  if (writable) {
    // Ctrl+S сохраняет материал под курсором, иначе первый изменённый.
    document.addEventListener('keydown', (event) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey || event.code !== 'KeyS') return;
      event.preventDefault();
      if (event.repeat || document.querySelector('dialog[open]')) return;
      const item = (box.contains(document.activeElement) && document.activeElement.closest('[data-material]'))
        || materials.items().find(isDirty);
      if (item) materials.save(item);
    });
  }

  // На узком экране кадр появляется только по кнопке «Посмотреть».
  root.querySelector('[data-preview-open]').addEventListener('click', draw);
  preview();
  const target = window.location.hash && document.getElementById(window.location.hash.slice(1));
  if (target) requestAnimationFrame(() => target.scrollIntoView({ block: 'center' }));
})();
