(function(){
'use strict';
const COOKIE='openpay_cookie_consent';
const VERSION='2026-11-v1';
const MAX_AGE=60*60*24*180;
const defaults={necessary:true,analytics:false,marketing:false};
let current={...defaults};
const readCookie=()=>{const match=document.cookie.match(new RegExp('(?:^|; )'+COOKIE+'=([^;]*)'));if(!match)return null;try{return JSON.parse(decodeURIComponent(match[1]))}catch(_){return null}};
const writeCookie=value=>{let cookie=COOKIE+'='+encodeURIComponent(JSON.stringify(value))+'; Max-Age='+MAX_AGE+'; Path=/; SameSite=Lax';if(location.protocol==='https:')cookie+='; Secure';document.cookie=cookie};
const valid=value=>value&&value.version===VERSION&&typeof value.analytics==='boolean'&&typeof value.marketing==='boolean';
const dispatch=()=>{window.dispatchEvent(new CustomEvent('openpay:consent',{detail:{...current}}));activatePermittedScripts()};
function activatePermittedScripts(){
 document.querySelectorAll('script[data-cookie-category],script[type="text/plain"][data-cookie-category]').forEach(node=>{
  const category=node.dataset.cookieCategory;
  if(!['analytics','marketing'].includes(category)||!current[category]||node.dataset.cookieLoaded==='true')return;
  const script=document.createElement('script');
  for(const attr of node.attributes){if(attr.name==='type'||attr.name==='data-cookie-category'||attr.name==='data-cookie-loaded'||attr.name==='data-src')continue;script.setAttribute(attr.name,attr.value)}
  if(node.dataset.src)script.src=node.dataset.src;
  else script.textContent=node.textContent;
  script.async=true;node.dataset.cookieLoaded='true';node.parentNode.insertBefore(script,node.nextSibling);
 });
}
function persist(){const value={version:VERSION,necessary:true,analytics:!!current.analytics,marketing:!!current.marketing,updatedAt:new Date().toISOString()};writeCookie(value);hideBanner();closeSettings();dispatch()}
function hideBanner(){const banner=document.getElementById('op-cookie-banner');if(banner)banner.classList.remove('op-visible');const settings=document.getElementById('op-cookie-settings');if(settings)settings.classList.add('op-visible')}
function showBanner(){const banner=document.getElementById('op-cookie-banner');if(banner)banner.classList.add('op-visible');const settings=document.getElementById('op-cookie-settings');if(settings)settings.classList.remove('op-visible')}
function openSettings(){const overlay=document.getElementById('op-cookie-overlay');if(!overlay)return;document.getElementById('op-cookie-analytics').checked=!!current.analytics;document.getElementById('op-cookie-marketing').checked=!!current.marketing;overlay.classList.add('op-visible');overlay.setAttribute('aria-hidden','false');document.body.style.overflow='hidden';document.getElementById('op-cookie-save').focus()}
function closeSettings(){const overlay=document.getElementById('op-cookie-overlay');if(!overlay)return;overlay.classList.remove('op-visible');overlay.setAttribute('aria-hidden','true');document.body.style.overflow=''}
function build(){
 if(document.getElementById('op-cookie-banner'))return;
 const banner=document.createElement('section');banner.id='op-cookie-banner';banner.setAttribute('aria-label','Настройки файлов cookie');banner.setAttribute('aria-live','polite');
 banner.innerHTML='<div class="op-cookie-copy"><h2 class="op-cookie-title">Мы используем cookie</h2><p class="op-cookie-text">Необходимые cookie обеспечивают работу OpenPay. С вашего разрешения мы также можем использовать необязательные технологии аналитики и маркетинга. Вы можете изменить выбор в любое время. <a href="/cookie.html">Подробнее в политике cookie</a>.</p></div><div class="op-cookie-actions"><button class="op-cookie-btn op-cookie-primary" type="button" id="op-cookie-accept">Принять все</button><button class="op-cookie-btn op-cookie-secondary" type="button" id="op-cookie-reject">Только необходимые</button><button class="op-cookie-btn op-cookie-link" type="button" id="op-cookie-open">Настроить</button></div>';
 const settings=document.createElement('button');settings.id='op-cookie-settings';settings.type='button';settings.textContent='Настройки cookie';settings.setAttribute('aria-label','Открыть настройки cookie');
 const overlay=document.createElement('div');overlay.id='op-cookie-overlay';overlay.setAttribute('aria-hidden','true');
 overlay.innerHTML='<section class="op-cookie-dialog" role="dialog" aria-modal="true" aria-labelledby="op-cookie-heading"><div class="op-cookie-dialog-head"><div><h2 id="op-cookie-heading">Настройки cookie</h2><p>Выберите, какие категории технологий разрешить. Необходимые cookie всегда включены, поскольку без них сайт и авторизация не смогут работать корректно.</p></div><button class="op-cookie-close" type="button" id="op-cookie-close" aria-label="Закрыть">×</button></div><div class="op-cookie-category"><div><strong>Необходимые</strong><small>Сессия входа, безопасность и сохранение выбранных настроек согласия.</small></div><label class="op-cookie-toggle"><input type="checkbox" checked disabled aria-label="Необходимые cookie включены"><span></span></label></div><div class="op-cookie-category"><div><strong>Аналитические</strong><small>Помогают оценивать посещаемость и улучшать страницы. Включаются только после вашего согласия.</small></div><label class="op-cookie-toggle"><input id="op-cookie-analytics" type="checkbox"><span></span></label></div><div class="op-cookie-category"><div><strong>Маркетинговые</strong><small>Могут использоваться для измерения эффективности рекламы и показа релевантных предложений.</small></div><label class="op-cookie-toggle"><input id="op-cookie-marketing" type="checkbox"><span></span></label></div><div class="op-cookie-dialog-actions"><button class="op-cookie-btn op-cookie-primary" type="button" id="op-cookie-save">Сохранить выбор</button><button class="op-cookie-btn op-cookie-secondary" type="button" id="op-cookie-all">Разрешить все</button><button class="op-cookie-btn op-cookie-link" type="button" id="op-cookie-necessary">Оставить только необходимые</button></div><div class="op-cookie-status" id="op-cookie-status" role="status"></div></section>';
 document.body.append(banner,settings,overlay);
 document.getElementById('op-cookie-accept').addEventListener('click',()=>{current={necessary:true,analytics:true,marketing:true};persist()});
 document.getElementById('op-cookie-reject').addEventListener('click',()=>{current={...defaults};persist()});
 document.getElementById('op-cookie-open').addEventListener('click',openSettings);
 settings.addEventListener('click',openSettings);
 document.getElementById('op-cookie-close').addEventListener('click',closeSettings);
 overlay.addEventListener('click',e=>{if(e.target===overlay)closeSettings()});
 document.getElementById('op-cookie-save').addEventListener('click',()=>{current={necessary:true,analytics:document.getElementById('op-cookie-analytics').checked,marketing:document.getElementById('op-cookie-marketing').checked};persist()});
 document.getElementById('op-cookie-all').addEventListener('click',()=>{current={necessary:true,analytics:true,marketing:true};persist()});
 document.getElementById('op-cookie-necessary').addEventListener('click',()=>{current={...defaults};persist()});
 document.addEventListener('keydown',e=>{if(e.key==='Escape')closeSettings()});
}
function init(){
 build();
 const saved=readCookie();
 if(valid(saved)){current={necessary:true,analytics:saved.analytics,marketing:saved.marketing};hideBanner();dispatch()}
 else{current={...defaults};showBanner();dispatch()}
}
window.OpenPayCookies={
 has:category=>category==='necessary'||(['analytics','marketing'].includes(category)&&!!current[category]),
 get:()=>({...current}),
 openSettings,
 revoke:()=>{current={...defaults};persist()},
 onChange:callback=>window.addEventListener('openpay:consent',event=>callback(event.detail))
};
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',init,{once:true});else init();
})();