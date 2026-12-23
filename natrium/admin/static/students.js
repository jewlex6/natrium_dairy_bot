document.querySelectorAll(".students-page [data-copy-id]").forEach(function (button) {
  if (!navigator.clipboard || !navigator.clipboard.writeText) return;
  button.hidden = false;
  button.addEventListener("click", async function () {
    const status = button.parentElement.querySelector(".students-copy-status");
    try {
      await navigator.clipboard.writeText(button.dataset.copyId);
      status.textContent = "Скопировано";
    } catch {
      status.textContent = "Не удалось скопировать";
    }
  });
});

const sectionNav = document.querySelector(".students-section-nav");
if (sectionNav) {
  const links = Array.from(sectionNav.querySelectorAll("a"));
  const sections = links.map(link => document.getElementById(link.hash.slice(1)));
  function markSection() {
    const offset = sectionNav.getBoundingClientRect().bottom + 24;
    let current = sections[0];
    for (const section of sections) {
      if (section && section.getBoundingClientRect().top <= offset) current = section;
    }
    links.forEach(function (link) {
      if (current && link.hash === "#" + current.id) link.setAttribute("aria-current", "location");
      else link.removeAttribute("aria-current");
    });
  }
  window.addEventListener("scroll", markSection, { passive: true });
  window.addEventListener("resize", markSection);
  markSection();
}

// Очки демо-ученика: число обновляется само, пока его не редактируют.
const pointsForm = document.querySelector(".students-points");
if (pointsForm) {
  const input = pointsForm.elements.points;
  const save = pointsForm.querySelector("button");
  const show = (name, value) => document.querySelectorAll(`[data-points-${name}]`).forEach(node => { node.textContent = value; });
  const dirty = () => input.value !== input.defaultValue;
  const sync = () => { save.hidden = !dirty(); };
  let submitting = false;
  // Браузер мог вернуть в поле старое число после перезагрузки страницы.
  input.value = input.defaultValue;
  sync();
  input.addEventListener("focus", () => input.select());
  input.addEventListener("input", sync);
  input.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    input.value = input.defaultValue;
    sync();
    input.blur();
  });
  pointsForm.addEventListener("submit", () => { submitting = true; });
  window.addEventListener("pageshow", () => { submitting = false; });
  const timer = setInterval(async () => {
    if (document.hidden || submitting || dirty()) return;
    try {
      const response = await fetch(pointsForm.dataset.pointsUrl, { headers: { Accept: "application/json" } });
      if (response.redirected || (response.status >= 400 && response.status < 500)) {
        clearInterval(timer);
        return;
      }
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
