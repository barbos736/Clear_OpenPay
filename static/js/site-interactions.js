(() => {
  'use strict';

  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const faqStates = new WeakMap();
  const faqSelector = 'details.faq-item, details.openpay-faq-item';

  function getFaqAnswer(item) {
    return item.querySelector('.faq-answer, .openpay-faq-answer') || item.querySelector('summary')?.nextElementSibling || null;
  }

  function resetFaqAnswer(answer) {
    answer.style.height = '';
    answer.style.paddingBottom = '';
    answer.style.overflow = '';
  }

  function animateFaq(item) {
    const answer = getFaqAnswer(item);
    if (!answer) return;

    let state = faqStates.get(item);
    if (!state) {
      state = { targetOpen: item.open, animation: null };
      faqStates.set(item, state);
    }

    const targetOpen = !state.targetOpen;
    const visibleHeight = answer.getBoundingClientRect().height;
    const visiblePadding = item.open ? (parseFloat(getComputedStyle(answer).paddingBottom) || 0) : 0;

    if (state.animation) {
      state.animation.cancel();
      state.animation = null;
    }

    if (targetOpen) {
      item.open = true;
      item.classList.add('faq-expanded');
      answer.style.overflow = 'hidden';
      answer.style.height = visibleHeight + 'px';
      answer.style.paddingBottom = visiblePadding + 'px';

      const startHeight = visibleHeight;
      const startPadding = visiblePadding;
      answer.style.height = 'auto';
      answer.style.paddingBottom = '';
      const endHeight = answer.getBoundingClientRect().height;
      const endPadding = parseFloat(getComputedStyle(answer).paddingBottom) || 0;

      answer.style.height = startHeight + 'px';
      answer.style.paddingBottom = startPadding + 'px';
      state.targetOpen = true;

      if (reducedMotion) {
        resetFaqAnswer(answer);
        return;
      }

      const distance = Math.abs(endHeight - startHeight);
      state.animation = answer.animate(
        [
          { height: startHeight + 'px', paddingBottom: startPadding + 'px' },
          { height: endHeight + 'px', paddingBottom: endPadding + 'px' }
        ],
        { duration: Math.max(150, Math.min(440, 440 * distance / 320)), easing: 'cubic-bezier(.22,1,.36,1)', fill: 'forwards' }
      );
      const animation = state.animation;
      animation.onfinish = () => {
        if (state.animation !== animation || !state.targetOpen) return;
        resetFaqAnswer(answer);
        state.animation = null;
      };
    } else {
      const startHeight = visibleHeight;
      const startPadding = visiblePadding;
      answer.style.overflow = 'hidden';
      answer.style.height = startHeight + 'px';
      answer.style.paddingBottom = startPadding + 'px';
      state.targetOpen = false;
      item.classList.remove('faq-expanded');

      if (reducedMotion || startHeight <= 0) {
        item.open = false;
        resetFaqAnswer(answer);
        return;
      }

      state.animation = answer.animate(
        [
          { height: startHeight + 'px', paddingBottom: startPadding + 'px' },
          { height: '0px', paddingBottom: '0px' }
        ],
        { duration: Math.max(150, Math.min(440, 440 * (startHeight + startPadding) / 320)), easing: 'cubic-bezier(.22,1,.36,1)', fill: 'forwards' }
      );
      const animation = state.animation;
      animation.onfinish = () => {
        if (state.animation !== animation || state.targetOpen) return;
        item.open = false;
        resetFaqAnswer(answer);
        state.animation = null;
      };
    }
  }

  document.addEventListener('click', event => {
    const summary = event.target.closest('summary');
    if (!summary) return;
    const item = summary.closest(faqSelector);
    if (!item) return;
    event.preventDefault();
    event.stopPropagation();
    event.stopImmediatePropagation();
    animateFaq(item);
  }, true);

  document.querySelectorAll(faqSelector).forEach(item => {
    if (item.open) item.classList.add('faq-expanded');
    faqStates.set(item, { targetOpen: item.open, animation: null });
  });

  function setMenuState(dropdown, expanded) {
    const trigger = dropdown.querySelector('.foreign-nav-trigger');
    if (trigger) trigger.setAttribute('aria-expanded', expanded ? 'true' : 'false');
  }

  document.querySelectorAll('.foreign-nav-dropdown').forEach(dropdown => {
    const trigger = dropdown.querySelector('.foreign-nav-trigger');
    if (!trigger) return;
    dropdown.addEventListener('pointerenter', () => setMenuState(dropdown, true));
    dropdown.addEventListener('pointerleave', () => setMenuState(dropdown, false));
    dropdown.addEventListener('focusin', () => setMenuState(dropdown, true));
    dropdown.addEventListener('focusout', event => {
      if (!dropdown.contains(event.relatedTarget)) setMenuState(dropdown, false);
    });
  });

  document.querySelectorAll('.op-foreign-dropdown').forEach(dropdown => {
    const trigger = dropdown.querySelector('.op-foreign-trigger');
    if (!trigger) return;
    dropdown.addEventListener('pointerenter', () => trigger.setAttribute('aria-expanded', 'true'));
    dropdown.addEventListener('pointerleave', () => trigger.setAttribute('aria-expanded', 'false'));
    dropdown.addEventListener('focusin', () => trigger.setAttribute('aria-expanded', 'true'));
    dropdown.addEventListener('focusout', event => {
      if (!dropdown.contains(event.relatedTarget)) trigger.setAttribute('aria-expanded', 'false');
    });
  });

  document.addEventListener('click', event => {
    const trigger = event.target.closest('.foreign-nav-trigger, .op-foreign-trigger');
    if (!trigger) return;
    event.preventDefault();
    event.stopPropagation();
    event.stopImmediatePropagation();
  }, true);
})();