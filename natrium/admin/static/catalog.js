document.querySelectorAll('[data-catalog-list]').forEach((catalog) => {
  const search = catalog.querySelector('[data-catalog-search]');
  if (!search) return;

  const input = search.querySelector('input');
  const count = search.querySelector('[data-catalog-count]');
  const empty = catalog.querySelector('[data-catalog-empty]');
  const rows = Array.from(catalog.querySelectorAll('[data-catalog-entry], tbody tr'));
  const table = catalog.querySelector('[data-catalog-results], .scroll');
  const normalize = (text) => text.toLocaleLowerCase('ru').replace(/ё/g, 'е').trim();
  const searchText = (row) => normalize(row.dataset.searchText ?? (row.matches('[data-catalog-entry]')
    ? `${row.dataset.levelPosition} ${row.dataset.levelTitle}` : row.textContent));
  const entries = rows.map((row) => ({ row, text: searchText(row) }));

  function filter() {
    const words = normalize(input.value).split(/\s+/);
    let visible = 0;
    entries.forEach(({ row, text }) => {
      row.hidden = !words.every((word) => text.includes(word));
      if (!row.hidden) visible += 1;
    });
    count.textContent = `Показано ${visible} из ${rows.length}`;
    if (count.hasAttribute('data-count-on-query')) count.hidden = !normalize(input.value);
    empty.hidden = visible !== 0;
    if (table) table.hidden = visible === 0;
  }

  search.hidden = false;
  input.addEventListener('input', filter);
  catalog.addEventListener('catalog-order-changed', () => {
    entries.forEach((entry) => {
      entry.text = searchText(entry.row);
    });
    filter();
  });
  window.addEventListener('pageshow', () => {
    // Let the browser finish restoring the input value during history traversal.
    window.setTimeout(filter, 0);
  });
  filter();
});

document.querySelectorAll('[data-level-reorder]').forEach((list) => {
  const catalog = list.closest('[data-catalog-list]');
  const search = catalog.querySelector('[data-catalog-search] input');
  const status = catalog.querySelector('[data-order-status]');
  const instruction = 'Перетащите за номер или выберите два номера.';
  const keyboardInstruction = 'Выберите Enter или пробелом, перемещайте стрелками, подтвердите Enter. Esc — отмена.';
  const blockedMessage = 'Очистите быстрый поиск, чтобы изменить порядок.';
  const rows = () => Array.from(list.children);
  const handle = (row) => row.querySelector('.catalog-level-number');
  const position = (row) => row.dataset.levelPosition;
  const version = (row) => row.querySelector('form[data-level-delete] input[name="updated_at"]');
  const ghost = document.createElement('div');
  ghost.className = 'catalog-order-ghost';
  ghost.hidden = true;
  ghost.setAttribute('aria-hidden', 'true');
  catalog.append(ghost);
  const hint = document.createElement('p');
  hint.className = 'hint catalog-order-hint';
  hint.id = 'catalog-order-hint';
  status.before(hint);
  const description = document.createElement('span');
  description.className = 'catalog-order-accessible';
  status.hidden = false;
  let source = null;
  let target = null;
  let pointer = null;
  let frame = 0;
  let saving = false;
  let needsRefresh = false;
  let gripGesture = false;
  let statusTimer = 0;
  let statusMode = '';
  const filtered = () => Boolean(search?.value.trim());
  const disabled = () => saving || needsRefresh || filtered();

  function message(text, mode = '') {
    clearTimeout(statusTimer);
    statusMode = mode;
    status.textContent = text;
    status.classList.toggle('is-visible', Boolean(mode));
    status.classList.toggle('is-error', mode === 'error');
    if (mode === 'error') {
      const refresh = document.createElement('a');
      refresh.href = location.href;
      refresh.textContent = 'Обновить страницу';
      status.append(' ', refresh);
    }
    if (mode === 'success') {
      statusTimer = setTimeout(() => message(''), 2500);
    }
  }

  function updateAvailability() {
    list.classList.toggle('is-order-disabled', disabled());
    rows().forEach((row) => {
      const grip = handle(row);
      grip.setAttribute('aria-disabled', String(disabled()));
      grip.title = filtered() ? blockedMessage : saving ? 'Сохраняем порядок…' :
        needsRefresh ? 'Обновите страницу' : 'Изменить порядок: перетащить или выбрать номер';
      row.querySelector('form[data-level-delete] button').disabled = saving;
    });
    description.textContent = filtered() ? '' : ` ${keyboardInstruction}`;
    hint.replaceChildren(filtered() ? blockedMessage : instruction, description);
  }

  function updateLabels(row) {
    const name = `уровень ${position(row)} «${row.dataset.levelTitle}»`;
    handle(row).setAttribute('aria-label', `Переместить ${name}`);
    const form = row.querySelector('form[data-level-delete]');
    const remove = form.querySelector('button');
    const oldTitle = remove.title;
    remove.title = `Удалить ${name}`;
    remove.setAttribute('aria-label', remove.title);
    if (form.dataset.confirm.startsWith(oldTitle)) {
      form.dataset.confirm = remove.title + form.dataset.confirm.slice(oldTitle.length);
    }
  }

  function releasePointer() {
    cancelAnimationFrame(frame);
    frame = 0;
    ghost.hidden = true;
    if (!pointer) return;
    const { grip, id } = pointer;
    pointer = null;
    if (grip.hasPointerCapture(id)) grip.releasePointerCapture(id);
  }

  function clearSelection() {
    releasePointer();
    if (source) {
      source.classList.remove('is-order-source');
      handle(source).setAttribute('aria-pressed', 'false');
    }
    target?.classList.remove('is-order-before', 'is-order-after');
    source = target = null;
  }

  function cancel(text = 'Перемещение отменено.') {
    clearSelection();
    if (!saving && !needsRefresh) message(text);
  }

  function choose(row, keyboard = false) {
    clearSelection();
    source = row;
    source.classList.add('is-order-source');
    handle(source).setAttribute('aria-pressed', 'true');
    const next = keyboard ? 'Выберите стрелками, подтвердите Enter. Esc — отмена.' : 'Нажмите нужный номер.';
    message(`Выбран уровень ${position(source)}. ${next}`, 'selection');
  }

  function aim(row) {
    target?.classList.remove('is-order-before', 'is-order-after');
    target = row;
    if (target === source) {
      message(`Перемещение уровня ${position(source)}. Выберите другое место.`, pointer?.dragging ? '' : 'selection');
      return;
    }
    const order = rows();
    const after = order.indexOf(target) > order.indexOf(source);
    target.classList.add(after ? 'is-order-after' : 'is-order-before');
    const destination = `Уровень ${position(source)} → ${position(target)}.`;
    message(pointer?.dragging ? destination : `${destination} Подтвердите Enter. Esc — отмена.`, pointer?.dragging ? '' : 'selection');
  }

  async function save(from, to) {
    if (disabled() || !from || !to || from === to) {
      cancel();
      return;
    }
    clearSelection();
    saving = true;
    updateAvailability();
    message('Сохраняем порядок уровней…', 'pending');
    const order = rows();
    const body = new URLSearchParams({
      csrf_token: list.dataset.csrf,
      direction: list.dataset.direction,
      target_id: to.dataset.levelId,
      expected_order: order.map((row) => row.dataset.levelId).join(','),
      expected_versions: order.map((row) => version(row).value).join(','),
    });
    try {
      const response = await fetch(`/catalog/levels/${encodeURIComponent(from.dataset.levelId)}/reorder`, {
        method: 'POST', credentials: 'same-origin', body,
      });
      if (!response.ok) {
        let error = 'Не удалось сохранить порядок уровней.';
        if (response.status === 409 || response.status === 422) {
          const data = await response.json();
          if (typeof data.message === 'string') error = data.message;
        }
        throw new Error(error);
      }
      const data = await response.json();
      const byId = new Map(order.map((row) => [row.dataset.levelId, row]));
      if (!Array.isArray(data.levels) || data.levels.length !== order.length ||
          new Set(data.levels.map((level) => String(level.id))).size !== order.length ||
          data.levels.some((level) => !byId.has(String(level.id)) || !Number.isInteger(level.position) || typeof level.updated_at !== 'string')) {
        throw new Error('Сервер вернул неожиданный список уровней.');
      }
      const focused = document.activeElement;
      data.levels.forEach((level) => {
        const row = byId.get(String(level.id));
        row.dataset.levelPosition = String(level.position);
        handle(row).textContent = String(level.position);
        version(row).value = level.updated_at;
        updateLabels(row);
        list.append(row);
      });
      catalog.dispatchEvent(new Event('catalog-order-changed'));
      if (list.contains(focused) && !focused.closest('[hidden]')) focused.focus({ preventScroll: true });
      message(`Уровень ${position(from)} на новом месте. Порядок сохранён.`, 'success');
    } catch (error) {
      needsRefresh = true;
      message(error instanceof TypeError || error instanceof SyntaxError ? 'Не удалось сохранить порядок уровней.' : error.message, 'error');
    } finally {
      saving = false;
      updateAvailability();
    }
  }

  function activate(row, keyboard = false) {
    if (disabled()) return;
    if (!source) choose(row, keyboard);
    else if (source === row) cancel();
    else save(source, row);
  }

  function insideList(x, y) {
    const rect = list.getBoundingClientRect();
    return x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom &&
      x >= 0 && x < window.innerWidth && y >= 0 && y < window.innerHeight;
  }

  function updateDrag() {
    if (!pointer?.dragging) return;
    const { x, y } = pointer;
    if (!insideList(x, y)) {
      cancel();
      return;
    }
    const order = rows();
    const row = order.find((item, index) => {
      const next = order[index + 1];
      return !next || y < (item.getBoundingClientRect().bottom + next.getBoundingClientRect().top) / 2;
    });
    if (row !== target) aim(row);
    ghost.textContent = `${position(source)} → ${position(row)}`;
    ghost.style.left = `${Math.min(x + 12, window.innerWidth - ghost.offsetWidth - 8)}px`;
    ghost.style.top = `${Math.max(8, y - ghost.offsetHeight - 10)}px`;
  }

  function scrollDrag(now) {
    if (!pointer?.dragging) return;
    const edge = 35;
    const y = pointer.y;
    const direction = y < edge ? -1 : y > window.innerHeight - edge ? 1 : 0;
    if (pointer.scrollDirection !== direction) {
      pointer.scrollDirection = direction;
      pointer.edgeSince = now;
      pointer.scrollRemainder = 0;
    }
    const elapsed = now - pointer.edgeSince;
    const deltaTime = Math.min(now - (pointer.lastFrame || now), 50);
    pointer.lastFrame = now;
    if (direction && elapsed >= 220) {
      const depth = direction < 0 ? edge - y : y - window.innerHeight + edge;
      const speed = (160 + Math.min(elapsed - 220, 900) * 0.8) * (0.25 + 0.75 * depth / edge);
      const distance = direction * speed * deltaTime / 1000 + pointer.scrollRemainder;
      const rect = list.getBoundingClientRect();
      const step = Math.trunc(Math.max(rect.top - y, Math.min(rect.bottom - y, distance)));
      pointer.scrollRemainder = distance - Math.trunc(distance);
      if (step) {
        window.scrollBy(0, step);
        updateDrag();
      }
    }
    if (pointer?.dragging) frame = requestAnimationFrame(scrollDrag);
  }

  rows().forEach((row) => {
    const grip = handle(row);
    grip.setAttribute('role', 'button');
    grip.tabIndex = 0;
    grip.setAttribute('aria-describedby', hint.id);
    grip.setAttribute('aria-pressed', 'false');
    updateLabels(row);
    grip.addEventListener('focus', () => {
      if (!gripGesture && !source && !disabled() && grip.matches(':focus-visible')) {
        message(keyboardInstruction, 'keyboard');
      }
    });
    grip.addEventListener('blur', () => {
      if (statusMode === 'keyboard') message('');
    });

    grip.addEventListener('pointerdown', (event) => {
      gripGesture = true;
      if (disabled() || pointer || !event.isPrimary || event.button !== 0) return;
      event.preventDefault();
      grip.focus({ preventScroll: true });
      grip.setPointerCapture(event.pointerId);
      pointer = { grip, id: event.pointerId, x: event.clientX, y: event.clientY, startX: event.clientX, startY: event.clientY, dragging: false };
    });
    grip.addEventListener('pointermove', (event) => {
      if (pointer?.id !== event.pointerId) return;
      pointer.x = event.clientX;
      pointer.y = event.clientY;
      if (!pointer.dragging && Math.hypot(pointer.x - pointer.startX, pointer.y - pointer.startY) >= 7) {
        // Keep capture while replacing a previous click/keyboard selection.
        const activePointer = pointer;
        pointer = null;
        choose(row);
        pointer = activePointer;
        pointer.dragging = true;
        message(`Перемещение уровня ${position(source)}.`);
        ghost.hidden = false;
        frame = requestAnimationFrame(scrollDrag);
      }
      updateDrag();
    });
    grip.addEventListener('pointerup', (event) => {
      if (pointer?.id !== event.pointerId) return;
      if (pointer.dragging) {
        pointer.x = event.clientX;
        pointer.y = event.clientY;
        updateDrag();
        if (pointer) save(source, target);
      } else {
        releasePointer();
        if (insideList(event.clientX, event.clientY)) activate(row);
        else cancel();
      }
    });
    ['pointercancel', 'lostpointercapture'].forEach((type) => {
      grip.addEventListener(type, (event) => {
        if (pointer?.id === event.pointerId) cancel();
      });
    });
    grip.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
      if (event.detail === 0 && !event.pointerType) activate(row, true);
    });
    grip.addEventListener('keydown', (event) => {
      if (!['Enter', ' ', 'ArrowUp', 'ArrowDown'].includes(event.key)) return;
      event.preventDefault();
      event.stopPropagation();
      if (disabled() || pointer) return;
      if (event.key === 'Enter' || event.key === ' ') {
        if (event.repeat) return;
        if (source === row && target && target !== source) save(source, target);
        else activate(row, true);
        return;
      }
      if (!source) choose(row, true);
      const order = rows();
      const index = order.indexOf(target || source);
      const next = order[index + (event.key === 'ArrowUp' ? -1 : 1)];
      if (next) {
        aim(next);
        handle(next).scrollIntoView({ block: 'nearest' });
      }
    });
    grip.addEventListener('keyup', (event) => {
      if (event.key === ' ' || event.key === 'Enter') event.preventDefault();
    });
  });

  // A cancelled capture can retarget the eventual click to the summary.
  document.addEventListener('pointerdown', () => { gripGesture = false; }, true);
  list.addEventListener('click', (event) => {
    if (gripGesture && event.detail !== 0 && !event.target.closest('.catalog-level-number')) {
      event.preventDefault();
      event.stopPropagation();
    }
    gripGesture = false;
  }, true);
  document.addEventListener('click', (event) => {
    if (source && !pointer && !event.target.closest('.catalog-level-number')) cancel();
  });
  list.addEventListener('submit', (event) => {
    if (saving && event.target.matches('form[data-level-delete]')) event.preventDefault();
  }, true);

  document.addEventListener('keydown', (event) => {
    gripGesture = false;
    if (event.key === 'Escape' && (source || pointer)) {
      event.preventDefault();
      cancel();
    }
  });
  function searchChanged() {
    if (filtered() && (source || pointer)) cancel(blockedMessage);
    if (!filtered() && status.textContent === blockedMessage) message('');
    updateAvailability();
  }
  search?.addEventListener('input', searchChanged);
  window.addEventListener('blur', () => {
    if (pointer) cancel();
  });
  window.addEventListener('pageshow', () => {
    if (source || pointer) cancel();
    setTimeout(searchChanged, 0);
  });
  updateAvailability();
});

document.querySelectorAll('[data-catalog-editor]').forEach((form) => {
  const status = form.querySelector('[data-catalog-dirty]');
  const statusPanel = form.querySelector('[data-catalog-editor-status]');
  const saveButton = form.querySelector('.catalog-save button[type="submit"]');
  // Не FormData: он пропускает отключённые поля, а тему материала уровня форма отключает сама.
  const snapshot = () => JSON.stringify(Array.from(form.elements)
    .filter((field) => field.name)
    .map((field) => [field.name, ['checkbox', 'radio'].includes(field.type) ? field.checked : field.value]));
  const initial = snapshot();
  const unsaved = form.hasAttribute('data-catalog-unsaved');
  let dirty = false;
  let submitting = false;

  function protect(event) {
    if (submitting) return;
    event.preventDefault();
    event.returnValue = '';
  }

  function update() {
    const changed = unsaved || snapshot() !== initial;
    if (changed !== dirty) {
      if (changed) window.addEventListener('beforeunload', protect);
      else window.removeEventListener('beforeunload', protect);
      dirty = changed;
    }
    status.classList.toggle('is-dirty', dirty);
    const message = dirty ? 'Есть несохранённые правки' : 'Нет несохранённых правок';
    if (status.textContent !== message) status.textContent = message;
  }

  statusPanel.hidden = false;
  const difficulty = form.elements.namedItem('difficulty');
  const difficultyPreview = form.closest('.catalog-level-editor')?.querySelector('[data-difficulty-preview] .catalog-difficulty');
  if (difficulty && difficultyPreview) {
    const scale = difficultyPreview.querySelector('i');
    const title = difficultyPreview.querySelector('[data-difficulty-title]');
    function showDifficulty() {
      const option = difficulty.selectedOptions[0];
      if (!option) return;
      const value = Number(option.value);
      difficultyPreview.className = `catalog-difficulty catalog-difficulty-${value}`;
      scale.setAttribute('aria-label', `Сложность ${value} из 5`);
      scale.querySelectorAll('b').forEach((bar, index) => {
        bar.classList.toggle('is-filled', index < value);
      });
      title.textContent = option.dataset.difficultyTitle;
    }
    difficulty.addEventListener('change', showDifficulty);
    window.addEventListener('pageshow', showDifficulty);
    showDifficulty();
  }
  form.addEventListener('input', update);
  form.addEventListener('change', update);
  form.addEventListener('submit', (event) => {
    if (!event.defaultPrevented) submitting = true;
  });
  window.addEventListener('pageshow', () => {
    submitting = false;
    update();
  });
  update();

  if (typeof form.requestSubmit === 'function') {
    form.querySelector('[data-catalog-save-hint]').hidden = false;
    saveButton.setAttribute('aria-keyshortcuts', 'Control+S Meta+S');
    document.addEventListener('keydown', (event) => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.shiftKey) return;
      if (!(event.ctrlKey || event.metaKey)) return;
      if (event.key.toLowerCase() !== 's' && event.code !== 'KeyS') return;
      if (document.querySelector('dialog[open]')) return;
      event.preventDefault();
      if (!event.repeat && !submitting) form.requestSubmit(saveButton);
    });
  }

  const alternative = form.elements.namedItem('alt_enabled');
  const alternativeFields = form.querySelector('[data-catalog-alt-fields]');
  if (alternative && alternativeFields) {
    const hasErrors = Boolean(alternativeFields.querySelector('.field-error'));
    const showAlternative = () => {
      alternativeFields.hidden = alternative.value !== '1' && !hasErrors;
    };
    alternative.addEventListener('change', showAlternative);
    window.addEventListener('pageshow', showAlternative);
    showAlternative();
  }

  const contentLevel = form.querySelector('[data-content-level]');
  if (contentLevel) {
    const topic = form.elements.namedItem('topic');
    const role = form.elements.namedItem('role');
    const groups = Array.from(role.querySelectorAll('[data-content-roles]'));
    let libraryTopic = contentLevel.value ? '' : topic.value;
    const showPlacement = () => {
      const levelTopic = contentLevel.selectedOptions[0]?.dataset.topic;
      if (!topic.disabled) libraryTopic = topic.value;
      topic.value = levelTopic || libraryTopic || topic.value;
      topic.disabled = Boolean(levelTopic);
      groups.forEach((group) => {
        group.disabled = (group.dataset.contentRoles === 'level') !== Boolean(levelTopic);
      });
      if (role.selectedOptions[0]?.parentElement.disabled !== false) {
        role.value = groups.find((group) => !group.disabled).querySelector('option').value;
      }
    };
    contentLevel.addEventListener('change', () => { showPlacement(); update(); });
    window.addEventListener('pageshow', showPlacement);
    showPlacement();
  }

  const load = form.querySelector('[data-catalog-load]');
  if (!load) return;
  const target = form.elements.namedItem('target_per_week');
  const label = load.querySelector('[data-catalog-load-label]');
  const plates = load.querySelectorAll('[data-plate]');

  function showLoad() {
    const value = target.value.trim();
    const valid = /^[1-7]$/.test(value);
    const weight = valid ? Number(value) : 0;
    plates.forEach((plate) => plate.classList.toggle('is-loaded', Number(plate.dataset.plate) <= weight));
    label.textContent = valid ? `Цель в неделю · ${weight} из 7` : 'Укажите цель от 1 до 7';
  }

  target.addEventListener('input', showLoad);
  window.addEventListener('pageshow', showLoad);
  load.hidden = false;
  showLoad();

  if (form.closest('.catalog-level-editor')) {
    const firstError = form.querySelector('.field-error');
    const field = firstError?.closest('.field');
    const control = field?.querySelector('input, select, textarea');
    if (control) {
      control.setAttribute('aria-invalid', 'true');
      control.focus({ preventScroll: true });
      field.scrollIntoView({ block: 'center' });
    }
  }
});
