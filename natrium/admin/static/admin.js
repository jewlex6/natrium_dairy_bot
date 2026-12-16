// Подтверждения для форм с data-confirm. Inline-скрипты запрещены CSP (script-src 'self'), поэтому здесь.
// Без JS формы работают как обычно, просто без вопроса.
document.addEventListener("submit", function (event) {
  var form = event.target;
  if (!(form instanceof HTMLFormElement)) return;
  var message = form.getAttribute("data-confirm");
  if (message && !window.confirm(message)) event.preventDefault();
});
