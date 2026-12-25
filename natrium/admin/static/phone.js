// Телефон с настоящим экраном Mini App рядом с правкой и полоса сохранения. Разметка: _phone.html, _save_bar.html,
// стили: editor.css (всё внутри контейнера .le). Без сборщика: window.NatriumPhone.
(() => {
  // Сообщение бота: повторяем только разрешённое Telegram оформление, всё прочее остаётся текстом.
  const TAGS = { B: 'b', STRONG: 'b', I: 'i', EM: 'i', U: 'u', INS: 'u', S: 's', STRIKE: 's', DEL: 's',
    CODE: 'code', PRE: 'pre', BLOCKQUOTE: 'blockquote' };
  /** Разметка Telegram -> узлы DOM. */
  function rich(source) {
    const walk = (node) => Array.from(node.childNodes, (child) => {
      if (child.nodeType === Node.TEXT_NODE) return child.textContent;
      if (child.nodeType !== Node.ELEMENT_NODE) return '';
      const inner = walk(child);
      let element = null;
      if (TAGS[child.tagName]) element = document.createElement(TAGS[child.tagName]);
      else if (child.tagName === 'A') {
        element = document.createElement('span');
        element.className = 'tx-link';
        element.title = child.getAttribute('href') || '';
      }
      if (!element) return inner;
      element.append(...inner);
      return element;
    }).flat();
    return walk(new DOMParser().parseFromString(source, 'text/html').body);
  }

  /**
   * panel — aside[data-preview] из _phone.html.
   * request({signal}) — fetch черновика; ответ 200 (JSON) уходит в onResult, 422 {errors: {поле: текст}} — в пометку.
   * onResult(data) — страница сама вызывает show(). onTab(tab) — выбрана другая вкладка (имя в phone.tab).
   * fieldTitle(name) — подпись поля для пометки об ошибке.
   */
  function create(panel, { request, onResult, onTab, fieldTitle = (name) => name }) {
    const root = panel.closest('.le') || document.body;
    const frame = panel.querySelector('iframe');
    const noteBox = panel.querySelector('[data-preview-note]');
    const empty = panel.querySelector('[data-preview-empty]');
    const tabs = Array.from(panel.querySelectorAll('[role="tab"]'));
    const themeButtons = Array.from(panel.querySelectorAll('[data-theme-choice]'));
    let tab = tabs.find((item) => item.getAttribute('aria-selected') === 'true')?.dataset.tab;
    let theme = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    let shown = {};
    let ready = false;
    let controller = null;
    let timer = 0;

    root.classList.add('is-js');
    root.querySelectorAll('[data-js-only]').forEach((node) => { node.hidden = false; });

    function draw() {
      themeButtons.forEach((button) => button.setAttribute('aria-pressed', String(button.dataset.themeChoice === theme)));
      const filled = Boolean(shown.screen || shown.state);
      if (empty) empty.hidden = filled;
      if (!frame) return;
      frame.hidden = !filled;
      if (ready && filled) {
        frame.contentWindow.postMessage({ type: 'natrium-preview', theme, ...shown }, window.location.origin);
      }
    }

    /**
     * Что показать в кадре: screen (ответ habit_screen), state (экран без ответа сервера), texts (подписи),
     * nav — меню приложения вокруг экрана ("bar", "more", "back"); по умолчанию его не рисуют.
     */
    function show({ screen, state, texts, nav } = {}) {
      shown = {};
      if (nav) shown.nav = nav;
      if (screen) shown.screen = screen;
      if (state) shown.state = state;
      if (texts) shown.texts = texts;
      draw();
    }

    /** Пометка над телефоном; без текста — убрать. */
    function note(message) {
      noteBox.textContent = message || '';
      noteBox.hidden = !message;
    }

    async function refresh() {
      clearTimeout(timer);
      controller?.abort();
      controller = new AbortController();
      try {
        const response = await request({ signal: controller.signal });
        if (response.status === 422) {
          const { errors } = await response.json();
          const [name] = Object.keys(errors);
          const title = fieldTitle(name);
          // Сервер начинает текст ошибки с названия поля; здесь оно уже есть.
          const problem = errors[name].startsWith(`${title}: `) ? errors[name].slice(title.length + 2) : errors[name];
          note(shown.screen || shown.state
            ? `Показан последний верный экран. Мешает поле «${title}»: ${problem}`
            : `Заполни поле «${title}», чтобы увидеть экран.`);
          return;
        }
        if (!response.ok || response.redirected) throw new Error('preview');
        const data = await response.json();
        note();
        onResult(data);
      } catch (error) {
        if (error.name === 'AbortError') return;
        note('Не удалось обновить предпросмотр. Проверь связь или войди заново.');
      }
    }

    function schedule() {
      clearTimeout(timer);
      controller?.abort();
      timer = setTimeout(refresh, 300);
    }

    window.addEventListener('message', (event) => {
      if (!frame || event.origin !== window.location.origin || event.source !== frame.contentWindow) return;
      if (event.data?.type !== 'natrium-preview-ready') return;
      ready = true;
      draw();
    });
    // Кадр мог загрузиться раньше этого скрипта: перезагружаем, чтобы не пропустить сообщение о готовности.
    if (frame) frame.src = frame.dataset.src;

    function selectTab(next, focus) {
      tab = next.dataset.tab;
      tabs.forEach((item) => {
        item.setAttribute('aria-selected', String(item === next));
        item.tabIndex = item === next ? 0 : -1;
      });
      if (focus) next.focus();
      onTab?.(tab);
    }
    tabs.forEach((item) => {
      item.addEventListener('click', () => selectTab(item));
      item.addEventListener('keydown', (event) => {
        const open = tabs.filter((other) => !other.hidden); // страница может прятать лишние вкладки
        const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
        const target = step ? open[(open.indexOf(item) + step + open.length) % open.length]
          : event.key === 'Home' ? open[0] : event.key === 'End' ? open[open.length - 1] : null;
        if (!target) return;
        event.preventDefault();
        selectTab(target, true);
      });
    });
    themeButtons.forEach((button) => button.addEventListener('click', () => {
      theme = button.dataset.themeChoice;
      draw();
    }));

    // ------------------------------------------------ на узком экране телефон открывается поверх страницы
    const closer = panel.querySelector('[data-preview-close]');
    const narrow = window.matchMedia('(max-width: 759px)');
    let opener = null;
    let covered = [];

    function setOpen(open) {
      panel.classList.toggle('is-open', open);
      document.body.classList.toggle('le-preview-open', open);
      covered.forEach((node) => { node.inert = false; });
      covered = [];
      if (open) {
        // Всё, что под панелью: соседи её самой и всех её родителей.
        for (let node = panel; node !== document.body; node = node.parentElement) {
          covered.push(...Array.from(node.parentElement.children).filter((item) => item !== node && !item.inert));
        }
        covered.forEach((node) => { node.inert = true; });
        panel.setAttribute('role', 'dialog');
        panel.setAttribute('aria-modal', 'true');
        closer.focus();
      } else {
        panel.removeAttribute('role');
        panel.removeAttribute('aria-modal');
      }
    }
    function close() {
      setOpen(false);
      opener?.focus({ preventScroll: true });
    }
    root.querySelectorAll('[data-preview-open]').forEach((button) => button.addEventListener('click', () => {
      opener = button;
      setOpen(true);
    }));
    closer.addEventListener('click', close);
    panel.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && panel.classList.contains('is-open')) close();
    });
    narrow.addEventListener('change', () => { if (!narrow.matches) setOpen(false); });

    let outlined = null;
    let outlineTimer = 0;
    /** Обводит в кадре текст и подводит к нему экран; пустая строка снимает обводку. */
    function outline(text, attempt = 0) {
      clearTimeout(outlineTimer);
      outlineTimer = setTimeout(() => {
        const doc = frame?.contentDocument;
        if (outlined) outlined.style.outline = '';
        outlined = null;
        if (!doc?.body || !text || text.length < 2) return;
        const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
          const element = node.parentElement;
          if (!node.textContent.includes(text) || !element.getClientRects().length
            || element.closest('.visually-hidden')) continue;
          outlined = element;
          break;
        }
        if (!outlined) {
          // Кадр мог ещё не дорисовать новый экран.
          if (attempt < 3) outline(text, attempt + 1);
          return;
        }
        outlined.style.outline = '2px dashed #e3194b';
        outlined.style.outlineOffset = '2px';
        const box = outlined.getBoundingClientRect();
        if (!outlined.closest('.dock, .menu') && (box.top < 60 || box.bottom > frame.clientHeight - 100)) {
          frame.contentWindow.scrollTo(0, box.top + frame.contentWindow.scrollY - frame.clientHeight / 3);
        }
      }, 120);
    }

    draw();
    const select = (name) => selectTab(tabs.find((item) => item.dataset.tab === name));
    return { show, schedule, refresh, note, outline, select, get tab() { return tab; } };
  }

  /**
   * Полоса сохранения из _save_bar.html внутри form. update(visible, message) показывает её и объявляет описание.
   * onReset() — после «Отменить правки» (форма уже сброшена).
   */
  function saveBar(form, { onReset } = {}) {
    const bar = form.querySelector('[data-save-bar]');
    const unsaved = form.hasAttribute('data-catalog-unsaved');

    function update(visible, message) {
      if (!bar) return;
      const summary = bar.querySelector('[data-change-summary]');
      bar.classList.toggle('is-visible', visible);
      if (summary.textContent !== message) {
        summary.textContent = message;
        form.querySelector('[data-change-live]').textContent = message;
      }
    }

    form.querySelector('[data-reset]')?.addEventListener('click', (event) => {
      if (unsaved) return; // сервер вернул правки с ошибками: вернуть сохранённое можно только перезагрузкой
      event.preventDefault();
      form.reset();
      form.dispatchEvent(new Event('change'));
      onReset?.();
    });

    return { update, unsaved, exists: Boolean(bar) };
  }

  window.NatriumPhone = { create, saveBar, rich };
})();
