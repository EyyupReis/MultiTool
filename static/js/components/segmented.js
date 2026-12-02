// Segmented control behaving as an ARIA radiogroup: click, arrow keys, roving tabindex.

export function segmented(container, { onChange } = {}) {
  const buttons = () => [...container.querySelectorAll('[role="radio"]')];
  let value = buttons().find(b => b.getAttribute('aria-checked') === 'true')?.dataset.value ?? buttons()[0]?.dataset.value;

  function render() {
    for (const button of buttons()) {
      const on = button.dataset.value === value;
      button.setAttribute('aria-checked', String(on));
      button.classList.toggle('active', on);
      button.tabIndex = on ? 0 : -1;
    }
  }

  function select(next, { focus = false, silent = false } = {}) {
    if (next === undefined || next === null) return;
    const changed = String(next) !== value;
    value = String(next);
    render();
    if (focus) buttons().find(b => b.dataset.value === value)?.focus();
    if (changed && !silent) onChange?.(value);
  }

  container.addEventListener('click', event => {
    const button = event.target.closest('[role="radio"]');
    if (button && container.contains(button) && !button.disabled) select(button.dataset.value);
  });
  container.addEventListener('keydown', event => {
    const list = buttons().filter(b => !b.disabled);
    const index = list.findIndex(b => b.dataset.value === value);
    let next = null;
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = list[(index + 1) % list.length];
    else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = list[(index - 1 + list.length) % list.length];
    else if (event.key === 'Home') next = list[0];
    else if (event.key === 'End') next = list[list.length - 1];
    if (next) {
      event.preventDefault();
      select(next.dataset.value, { focus: true });
    }
  });
  render();
  return {
    get value() { return value; },
    set: (next, options) => select(next, { silent: true, ...options }),
  };
}
