// Редактор уровня: что показать в телефоне (phone.js), описание правок в полосе сохранения и материалы (materials.js).
// Защиту от потери правок и Ctrl+S даёт catalog.js (form[data-catalog-editor]); без JS форма уровня сохраняется обычной отправкой.
(() => {
  const root = document.querySelector('[data-level-editor]');
  if (!root) return;
  const form = root.querySelector('form[data-level-form]');
  const data = JSON.parse(document.getElementById('level-editor-data').textContent);
  const writable = root.dataset.write === '1';

  // ---------------------------------------------------------------- путь уровней
  const railBox = root.querySelector('[data-rail]');
  const wide = window.matchMedia('(min-width: 1200px)');
  const fitRail = () => { railBox.open = wide.matches; };
  wide.addEventListener('change', fitRail);
  fitRail();

  // ---------------------------------------------------------------- предпросмотр
  const panel = root.querySelector('[data-preview]');
  const chatLine = panel.querySelector('[data-preview-line]');
  const stateButtons = Array.from(panel.querySelectorAll('[data-state]'));
  let state = 'main';
  let shown = data.previews[state];

  const phone = window.NatriumPhone.create(panel, {
    request: ({ signal }) => {
      const body = new URLSearchParams(new FormData(form));
      body.set('state', state);
      return fetch(root.dataset.previewUrl, { method: 'POST', body, credentials: 'same-origin', signal });
    },
    onResult: (result) => {
      shown = result;
      state = result.state;
      draw();
    },
    onTab: () => draw(),
    fieldTitle: (name) => form.querySelector(`[name="${name}"]`)?.closest('[data-label]')?.dataset.label || name,
  });

  function draw() {
    stateButtons.forEach((button) => {
      button.setAttribute('aria-pressed', String(button.dataset.state === state));
      if (button.dataset.state === 'alternative') {
        button.hidden = !(shown ? shown.states.includes('alternative') : false);
      }
    });
    chatLine.textContent = shown ? shown.line : '—';
    phone.show({ screen: shown?.screens[phone.tab] });
  }

  stateButtons.forEach((button) => button.addEventListener('click', () => {
    state = button.dataset.state;
    if (writable) phone.refresh();
    else {
      shown = data.previews[state] || shown;
      draw();
    }
  }));

  function schedule() {
    if (writable) phone.schedule();
  }

  // ---------------------------------------------------------------- полоса сохранения
  const bar = window.NatriumPhone.saveBar(form, {
    onReset: () => {
      form.querySelector('[name="alt_enabled"]')?.dispatchEvent(new Event('change', { bubbles: true }));
      updateBar();
      schedule();
    },
  });
  const { unsaved } = bar;
  const when = panel.querySelector('[data-preview-when]');
  const TEXT = ['title', 'task_text', 'checklist_template', 'plan_b_text', 'why_text', 'difficulty'];
  const LOAD = ['cadence', 'report_scope', 'target_per_week', 'min_start_per_week', 'plan_b_target_per_week', 'target_choices'];
  // Серия обнуляется, только если изменилась недельная частота (progression_rules.inherited).
  const FREQUENCY = ['target_per_week'];
  const NAMES = {
    title: 'название', task_text: 'задание', checklist_template: 'строка чек-листа', why_text: '«Зачем»',
    plan_b_text: 'План Б', prep_step_text: 'подготовительный шаг', materials_text: 'заметка для команды',
    difficulty: 'сложность', cadence: 'ритм', report_scope: 'период отчёта', target_per_week: 'цель',
    min_start_per_week: 'минимум для старта', plan_b_target_per_week: 'цель Плана Б', target_choices: 'варианты цели',
    alternative: 'альтернатива',
  };

  const plural = (number, one, few, many) => {
    const last = number % 10;
    const last2 = number % 100;
    if (last === 1 && last2 !== 11) return one;
    if (last >= 2 && last <= 4 && (last2 < 12 || last2 > 14)) return few;
    return many;
  };
  const students = (number) => `${number} ${plural(number, 'ученик', 'ученика', 'учеников')}`;
  const normalize = (value) => String(value ?? '').replace(/\r\n?/g, '\n').trim();

  function changedFields() {
    const changed = [];
    Array.from(form.elements).forEach((field) => {
      if (!field.name || !(field.name in data.saved)) return;
      if (normalize(field.value) !== normalize(data.saved[field.name])) changed.push(field.name);
    });
    // Поля выключенной альтернативы ничего не меняют.
    const enabled = form.elements.namedItem('alt_enabled')?.value === '1';
    const result = changed.filter((name) => !name.startsWith('alt_'));
    const alternative = changed.some((name) => name === 'alt_enabled')
      || (enabled && changed.some((name) => name.startsWith('alt_')));
    if (alternative) result.push('alternative');
    return result;
  }

  function describe(changed) {
    const sentences = [`Изменено: ${changed.map((name) => NAMES[name] || name).join(', ')}.`];
    if (data.creating) return [...sentences, 'Уровень новый: учеников на нём пока нет.'];
    const all = data.active + data.upcoming;
    if (!all) return [...sentences, 'Сейчас на уровне нет учеников.'];
    if (changed.some((name) => TEXT.includes(name))) {
      const difficultyOnly = changed.filter((name) => TEXT.includes(name)).every((name) => name === 'difficulty');
      sentences.push(`${difficultyOnly ? 'Сложность' : 'Текст'} сразу ${plural(all, 'увидит', 'увидят', 'увидят')} ${students(all)}.`);
    }
    const load = changed.filter((name) => LOAD.includes(name));
    if (load.length) {
      const subject = load.length === 1 ? NAMES[load[0]].replace(/^./, (c) => c.toUpperCase()) : 'Новая нагрузка';
      if (data.active) {
        const reset = load.some((name) => FREQUENCY.includes(name))
          ? ', серия успешных недель начнётся заново' : '';
        sentences.push(`${subject}: у ${data.active} ${plural(data.active, 'ученика', 'учеников', 'учеников')}, `
          + `${plural(data.active, 'который проходит', 'которые проходят', 'которые проходят')} уровень, `
          + `начнёт действовать со следующей недели${reset}. Очки не пересчитываются.`);
      } else {
        sentences.push('Сейчас уровень никто не проходит: нагрузка никого из текущих не меняет.');
      }
    }
    if (changed.includes('prep_step_text')) {
      sentences.push(normalize(data.saved.prep_step_text)
        ? 'Подготовительный шаг: новый увидят только те, кому уровень выдадут позже.'
        : 'Новый подготовительный шаг увидят только те, кому уровень выдадут позже.');
    }
    return sentences;
  }

  function updateBar() {
    if (!bar.exists) return;
    const changed = changedFields();
    when.hidden = !(data.active && changed.some((name) => LOAD.includes(name)));
    bar.update(changed.length > 0 || unsaved, changed.length ? describe(changed).join(' ')
      : unsaved ? 'Правки не сохранены: проверь поля с ошибками.' : '');
  }

  form.addEventListener('input', (event) => {
    if (!event.target.name) return;
    updateBar();
    schedule();
  });
  form.addEventListener('change', (event) => {
    if (!event.target.name) return;
    updateBar();
    schedule();
  });
  const firstError = form.querySelector('[aria-invalid="true"], .field-error:not([hidden])');
  if (firstError) {
    firstError.closest('details')?.setAttribute('open', '');
    const field = firstError.closest('.field') || firstError;
    field.querySelector('input, select, textarea')?.focus({ preventScroll: true });
    // После кадра: к этому моменту уже видна полоса сохранения, и страница стала выше.
    requestAnimationFrame(() => requestAnimationFrame(() => field.scrollIntoView({ block: 'center' })));
  }

  // ---------------------------------------------------------------- материалы (materials.js)
  const box = root.querySelector('[data-materials]');
  if (box && writable) {
    const counts = root.querySelector('[data-material-counts]');
    window.NatriumMaterials.mount(box, {
      csrf: form.elements.namedItem('csrf_token').value, view: 'editor',
      status: root.querySelector('[data-material-status]'),
      onResult: (result) => {
        counts.textContent = `${result.ready} готово${result.preparing ? ` · ${result.preparing} готовится` : ''}`;
        const rail = root.querySelector('[data-rail-preparing]');
        if (rail) {
          rail.hidden = !result.preparing;
          rail.textContent = `${result.preparing} ${plural(result.preparing, 'материал готовится', 'материала готовятся', 'материалов готовятся')}`;
        }
        // Открытый экран берём заново: материалы на нём изменились.
        phone.refresh();
      },
    });
  }

  window.addEventListener('pageshow', () => { updateBar(); });
  draw();
  updateBar();
  if (writable && (unsaved || data.creating)) phone.refresh();
})();
