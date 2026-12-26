// «Пользователи» и экран профиля: окно срока, разделы профиля без перезагрузки, пример фразы контакта.
// Без JS всё работает ссылками и формами: сервер отдаёт те же экраны целиком.
(() => {
  const page = document.querySelector("[data-people]");
  if (!page) return;

  // ---- пример фразы бота под контактом ----
  const contactInput = page.querySelector("[data-contact-input]");
  const sampleContact = page.querySelector("[data-sample-contact]");
  if (contactInput && sampleContact) {
    const fallback = page.querySelector("[data-sample]").dataset.fallback;
    contactInput.addEventListener("input", () => {
      const name = contactInput.value.trim().replace(/^(https?:\/\/)?t\.me\/|^@/i, "").replace(/\/$/, "");
      sampleContact.textContent = name ? `@${name}` : fallback;
    });
  }

  // ---- окно «Сделать учеником» / «Изменить срок» ----
  const dialog = document.getElementById("pp-term");
  if (dialog && typeof dialog.showModal === "function") {
    const form = dialog.querySelector("[data-term-form]");
    const part = (name) => dialog.querySelector(`[data-term-${name}]`);
    const until = form.elements.until;
    const syncDate = () => { until.required = form.elements.mode.value === "date"; };
    form.addEventListener("change", syncDate);
    syncDate();
    if (dialog.hasAttribute("data-open")) {
      // Сервер открыл окно после ошибки: переоткрываем модально.
      dialog.removeAttribute("open");
      dialog.showModal();
    }
    page.addEventListener("click", (event) => {
      const link = event.target.closest("[data-term]");
      if (!link || event.button || event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      const data = link.dataset;
      form.action = data.action;
      part("title").textContent = data.title;
      part("name").textContent = data.name;
      part("submit").textContent = data.submit || "Сделать учеником";
      part("progress").hidden = data.progress !== "1";
      part("message").hidden = data.silent === "1";
      part("error")?.remove();
      form.elements.mode.value = data.until ? "date" : "forever";
      until.value = data.until || "";
      syncDate();
      dialog.showModal();
    });
    part("cancel").addEventListener("click", (event) => {
      event.preventDefault();
      dialog.close();
    });
    // Двойное нажатие не отправляет форму дважды.
    form.addEventListener("submit", () => { part("submit").disabled = true; });
    window.addEventListener("pageshow", () => { part("submit").disabled = false; });
  }

  // ---- разделы профиля ----

  function stateBlock(text, retry) {
    const box = document.createElement("div");
    box.className = "pp-state";
    box.setAttribute("role", retry ? "alert" : "status");
    const line = document.createElement("p");
    line.textContent = text;
    box.append(line);
    if (retry) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary";
      button.textContent = "Повторить";
      button.addEventListener("click", retry);
      box.append(button);
    }
    return box;
  }

  async function fetchFragment(url) {
    const response = await fetch(url, { headers: { Accept: "text/html" } });
    // Истёкшая сессия уводит на вход: перезагрузка покажет форму входа.
    if (response.redirected) { location.reload(); throw new Error("redirect"); }
    if (!response.ok) throw new Error(String(response.status));
    const box = document.createElement("template");
    box.innerHTML = await response.text();
    return box.content;
  }

  function address(params) {
    const url = new URL(location.href);
    ["section", "weeks", "cl_page", "form", "done", "error", "trainer", "demo", "demo_done"]
      .forEach((name) => url.searchParams.delete(name));
    for (const [name, value] of Object.entries(params)) url.searchParams.set(name, value);
    url.hash = "";
    history.replaceState(null, "", url);
  }

  async function loadSection(root, link) {
    const body = root.querySelector("[data-section-body]");
    const source = new URL(link.href);
    const url = new URL(root.dataset.base, location.origin);
    const params = { section: link.dataset.section };
    for (const name of ["weeks", "cl_page"]) {
      if (source.searchParams.get(name)) params[name] = source.searchParams.get(name);
    }
    for (const [name, value] of Object.entries(params)) url.searchParams.set(name, value);
    root.querySelectorAll(".pp-sections a").forEach((tab) => {
      if (tab.dataset.section === link.dataset.section) tab.setAttribute("aria-current", "page");
      else tab.removeAttribute("aria-current");
    });
    address(params);
    // «Показать больше недель» не сворачивает то, что уже раскрыто.
    const opened = [...body.querySelectorAll("details[id][open]")].map((node) => node.id);
    const request = Symbol();
    body.request = request;
    body.setAttribute("aria-busy", "true");
    try {
      const fragment = await fetchFragment(url);
      if (body.request !== request) return;
      opened.forEach((id) => fragment.getElementById(id)?.setAttribute("open", ""));
      body.replaceChildren(fragment);
      enhance(body);
    } catch {
      if (body.request !== request) return;
      body.replaceChildren(stateBlock("Не удалось загрузить раздел.", () => loadSection(root, link)));
    }
    body.removeAttribute("aria-busy");
  }

  page.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const section = event.target.closest("a[data-section]");
    if (section) {
      event.preventDefault();
      loadSection(section.closest("[data-profile-root]"), section);
    }
  });

  // ---- то, что появляется вместе с фрагментом ----
  function enhance(root) {
    root.querySelectorAll("[data-copy-id]").forEach((button) => {
      if (!navigator.clipboard?.writeText) return;
      button.hidden = false;
      button.addEventListener("click", async () => {
        const status = button.closest("div").querySelector(".pp-copy-status");
        try {
          await navigator.clipboard.writeText(button.dataset.copyId);
          status.textContent = "Скопировано";
        } catch {
          status.textContent = "Не удалось скопировать";
        }
      });
    });
    const points = root.querySelector(".pp-points-form");
    if (points) livePoints(points);
  }

  // Очки демо-ученика: число обновляется само, пока его не редактируют.
  function livePoints(form) {
    const input = form.elements.points;
    const save = form.querySelector("button");
    const profile = form.closest("[data-profile-root]") || document;
    const show = (name, value) => profile.querySelectorAll(`[data-points-${name}]`).forEach((node) => { node.textContent = value; });
    const dirty = () => input.value !== input.defaultValue;
    const sync = () => { save.hidden = !dirty(); };
    let submitting = false;
    input.value = input.defaultValue;
    sync();
    input.addEventListener("focus", () => input.select());
    input.addEventListener("input", sync);
    input.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      input.value = input.defaultValue;
      sync();
      input.blur();
    });
    form.addEventListener("submit", () => { submitting = true; });
    window.addEventListener("pageshow", () => { submitting = false; });
    const timer = setInterval(async () => {
      if (!form.isConnected) { clearInterval(timer); return; }
      if (document.hidden || submitting || dirty()) return;
      try {
        const response = await fetch(form.dataset.pointsUrl, { headers: { Accept: "application/json" } });
        if (response.redirected || (response.status >= 400 && response.status < 500)) { clearInterval(timer); return; }
        if (!response.ok) return;
        const data = await response.json();
        if (submitting || dirty()) return;
        if (input.value !== String(data.points)) {
          input.defaultValue = data.points;
          input.value = data.points;
        }
        show("value", data.points);
        show("earned", data.earned);
        show("status", data.status);
      } catch { /* Нет связи: повторим на следующем шаге. */ }
    }, 5000);
  }

  enhance(page);
})();
