/**
 * Окна `<dialog>`. До iOS 15.4 у них нет `showModal` и `close`: окно открывается атрибутом `open`,
 * а на место его ставит класс `dialog-fallback` из style.css.
 */
export function openDialog(node: HTMLDialogElement) {
  if (node.hasAttribute('open')) return
  if (typeof node.showModal === 'function') node.showModal()
  else {
    node.classList.add('dialog-fallback')
    node.setAttribute('open', '')
  }
}

export function closeDialog(node: HTMLDialogElement) {
  if (typeof node.close === 'function') node.close()
  else {
    node.removeAttribute('open')
    // React узнаёт о закрытии по событию `close`.
    node.dispatchEvent(new Event('close'))
  }
}
