(() => {
  const selector = '[data-tooltip]';
  const tooltip = document.createElement('div');
  tooltip.id = 'icon-tooltip';
  tooltip.className = 'icon-tooltip';
  tooltip.setAttribute('role', 'tooltip');
  tooltip.hidden = true;
  document.body.append(tooltip);

  let trigger = null;
  let hideTimer;

  function hide() {
    clearTimeout(hideTimer);
    trigger?.removeAttribute('aria-describedby');
    trigger = null;
    tooltip.hidden = true;
  }

  function position() {
    const gap = 6;
    const edge = 8;
    const anchor = trigger.getBoundingClientRect();
    const viewportHeight = document.documentElement.clientHeight;
    if (anchor.bottom < 0 || anchor.top > viewportHeight) {
      hide();
      return;
    }
    const { width, height } = tooltip.getBoundingClientRect();
    const centered = anchor.left + (anchor.width - width) / 2;
    const maxLeft = document.documentElement.clientWidth - width - edge;
    tooltip.style.left = `${Math.max(edge, Math.min(centered, maxLeft))}px`;
    const above = anchor.top - height - gap;
    const below = Math.min(anchor.bottom + gap, viewportHeight - height - edge);
    tooltip.style.top = `${above >= edge ? above : Math.max(edge, below)}px`;
  }

  function show(element, message = element.dataset.tooltip) {
    clearTimeout(hideTimer);
    if (trigger === element) return;
    hide();
    trigger = element;
    tooltip.textContent = message;
    tooltip.hidden = false;
    trigger.setAttribute('aria-describedby', tooltip.id);
    position();
  }

  document.addEventListener('pointerover', event => {
    if (event.pointerType === 'touch') return;
    if (tooltip.contains(event.target)) {
      clearTimeout(hideTimer);
      return;
    }
    const element = event.target.closest(selector);
    if (element && element !== event.relatedTarget?.closest?.(selector)) show(element);
  });

  document.addEventListener('pointerout', event => {
    if (!trigger || event.pointerType === 'touch' || trigger.matches(':focus-visible')) return;
    if (!trigger.contains(event.target) && !tooltip.contains(event.target)) return;
    if (trigger.contains(event.relatedTarget) || tooltip.contains(event.relatedTarget)) return;
    hideTimer = setTimeout(hide, 180);
  });

  document.addEventListener('focusin', event => {
    const element = event.target;
    if (!element.matches(':focus-visible')) return;
    if (element.matches(selector)) show(element);
    else if (element.matches('.result-summary')) {
      const labels = Array.from(element.querySelectorAll(selector), item => item.dataset.tooltip);
      if (labels.length) show(element, labels.join(' · '));
    }
  });
  document.addEventListener('focusout', event => {
    if (event.target === trigger) hide();
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') hide();
  });
  window.addEventListener('scroll', () => {
    if (trigger && (trigger.matches(':hover, :focus-visible') || tooltip.matches(':hover'))) position();
    else hide();
  }, { capture: true, passive: true });
  window.addEventListener('resize', () => {
    if (trigger) position();
  });
})();
