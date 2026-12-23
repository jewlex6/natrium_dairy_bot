// Подтверждение сохраняет исходную кнопку отправки и встроенную проверку формы.
const confirmDialog = document.getElementById("admin-confirm");
let pendingSubmission = null;
let confirmedForm = null;

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || form === confirmedForm || event.defaultPrevented) return;
  const message = form.getAttribute("data-confirm");
  if (!message) return;
  // Server-backed forms can fall through to a confirmation page if dialog support is absent.
  const confirmationField = form.getAttribute("data-confirm-field");
  if (!confirmDialog || typeof confirmDialog.showModal !== "function" || typeof form.requestSubmit !== "function") {
    if (!confirmationField && !window.confirm(message)) event.preventDefault();
    return;
  }
  if (confirmDialog.open) {
    event.preventDefault();
    return;
  }
  confirmDialog.returnValue = "cancel";
  confirmDialog.querySelector('button[value="confirm"]').textContent = form.dataset.confirmSubmit || "Подтвердить";
  document.getElementById("admin-confirm-message").textContent = message;
  pendingSubmission = { form, submitter: event.submitter };
  try {
    confirmDialog.showModal();
    event.preventDefault();
  } catch {
    pendingSubmission = null;
    if (!confirmationField && !window.confirm(message)) event.preventDefault();
  }
});

confirmDialog?.addEventListener("close", () => {
  const submission = pendingSubmission;
  pendingSubmission = null;
  if (!submission || confirmDialog.returnValue !== "confirm") return;
  const { form, submitter } = submission;
  if (!form.isConnected) return;
  const fieldName = form.getAttribute("data-confirm-field");
  const field = fieldName ? document.createElement("input") : null;
  if (field) {
    field.type = "hidden";
    field.name = fieldName;
    field.value = "1";
    form.append(field);
  }
  confirmedForm = form;
  try {
    form.requestSubmit(submitter || undefined);
  } finally {
    confirmedForm = null;
    field?.remove();
  }
});

// Native details provides a working mobile menu even before JavaScript loads.
const mobileMenu = document.querySelector(".mobile-nav");
mobileMenu?.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && mobileMenu.open) {
    mobileMenu.open = false;
    mobileMenu.querySelector("summary").focus();
  }
});
