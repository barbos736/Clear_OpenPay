(() => {
  const header = `
    <header class="op-site-header">
      <div class="op-header-inner">
        <a class="op-brand" href="/" aria-label="OpenPay — главная"><span>OpenPay</span></a>
        <nav class="op-nav" aria-label="Основная навигация">
          <div class="op-foreign-dropdown">
            <span class="op-foreign-trigger" tabindex="0" aria-haspopup="true" aria-expanded="false">Зарубежные карты <span class="op-foreign-chevron" aria-hidden="true"></span></span>
            <div class="op-foreign-menu">
              <a href="/foreign-services">Оплата зарубежных сервисов</a>
              <a href="/virtual-cards.html">Виртуальные карты</a>
              <a href="/neural-networks">Нейросети</a>
              <a href="/ai-developer-tools">AI-инструменты для программистов</a>
              <a href="/streamings">Стриминги</a>
              <a href="/apple-services">Сервисы Apple</a>
              <a href="/google-services">Сервисы Google</a>
              <a href="/chinese-services.html">Китайские сервисы</a>
              <a href="/advertising-cabinets.html">Рекламные кабинеты</a>
              <a href="/cloud-services-api.html">Облачные сервисы и API</a>
            </div>
          </div>
          <a href="/instructions.html">Инструкции</a>
          <a href="/faq.html">Вопросы и ответы</a>
          <a href="/contacts.html">Контакты</a>
        </nav>
        <div class="op-actions">
          <a class="op-support" href="/contacts.html">Отдел поддержки</a>
          <a class="op-login" href="/auth">Войти</a>
          <a class="op-primary" href="/auth">Оформить карту</a>
        </div>
      </div>
    </header>`;
  const footer = `
    <footer class="openpay-footer" aria-label="Информация об OpenPay">
      <div class="openpay-footer-main">
        <div class="openpay-footer-company-column">
          <a class="openpay-footer-logo-text" aria-label="OpenPay — главная" href="/">OpenPay</a>
          <p class="openpay-footer-description">Современные платёжные решения для удобной оплаты зарубежных сервисов и покупок по всему миру.</p>
          <div class="openpay-footer-company"><p>Индивидуальный Предприниматель «ОупенПэй»</p></div>
        </div>
        <nav class="openpay-footer-links" aria-label="Разделы сайта">
          <span class="footer-link-heading">Разделы OpenPay</span>
          <a href="/">Главная</a>
          <a href="/foreign-services">Зарубежные сервисы</a>
          <a href="/virtual-cards.html">Виртуальные карты</a>
          <a href="/neural-networks">Нейросети</a>
          <a href="/ai-developer-tools">AI-инструменты для программистов</a>
          <a href="/streamings">Стриминги</a>
          <a href="/apple-services">Сервисы Apple</a>
          <a href="/google-services">Сервисы Google</a>
          <a href="/chinese-services.html">Китайские сервисы</a>
          <a href="/advertising-cabinets.html">Рекламные кабинеты</a>
          <a href="/cloud-services-api.html">Облачные сервисы и API</a>
          <a href="/instructions.html">Центр инструкций</a>
          <a href="/faq.html">Часто задаваемые вопросы</a>
          <a href="/about.html">О нас</a>
          <a href="/contacts.html">Контакты и поддержка</a>
          <a href="/#complaint">Жалоба директору</a>
          <span class="footer-link-gap" aria-hidden="true"></span>
          <span class="footer-link-heading">Документы</span>
          <a href="/privacy.html">Политика конфиденциальности</a>
          <a href="/offer.html">Публичная оферта</a>
          <a href="/consent.html">Согласие на обработку данных</a>
          <a href="/cookie.html">Политика обработки cookie</a>
        </nav>
        <div class="openpay-footer-visual">
          <a class="openpay-footer-cta" href="/auth">Выпустить виртуальную карту</a>
        </div>
      </div>
      <div class="openpay-footer-bottom"><p class="openpay-footer-copyright">© 2026 OpenPay</p></div>
    </footer>`;
  const install = () => {
    document.querySelectorAll('header.top, header:not(.op-site-header)').forEach(el => el.remove());
    document.querySelectorAll('footer.footer, footer:not(.openpay-footer)').forEach(el => el.remove());
    if (!document.querySelector('.op-site-header')) document.body.insertAdjacentHTML('afterbegin', header);
    if (!document.querySelector('.openpay-footer')) document.body.insertAdjacentHTML('beforeend', footer);
    document.body.classList.add('op-shell-ready');
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install, { once: true });
  else install();
})();