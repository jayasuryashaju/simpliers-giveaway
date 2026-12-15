/**
 * Simpliers "Upgrade Your Subscription" popup
 *
 * Shown after a giveaway / random pick result is displayed, mirroring the
 * original simpliers.com behaviour (offers: "Upgrade Your Subscription",
 * "Buy a One Time Package").
 *
 * Self-contained: injects its own scoped CSS (prefixed `smp-up-`) so it does
 * not depend on the page's compiled Tailwind/DaisyUI classes.
 *
 * Usage: window.SimpliersUpgradePopup.show({ delay: 900 });
 */
(function (window) {
  'use strict';

  var STYLE_ID = 'smp-up-style';
  var ROOT_ID = 'smp-up-root';

  var CSS = [
    '.smp-up-overlay{position:fixed;inset:0;z-index:2147483000;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(10,10,15,.72);backdrop-filter:blur(4px);opacity:0;transition:opacity .25s ease;font-family:Poppins,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}',
    '.smp-up-overlay.smp-up-in{opacity:1}',
    '.smp-up-card{position:relative;width:100%;max-width:440px;border-radius:20px;overflow:hidden;background:#fff;color:#1a1d2e;box-shadow:0 24px 60px rgba(0,0,0,.35);transform:translateY(14px) scale(.97);transition:transform .25s ease}',
    '.smp-up-in .smp-up-card{transform:none}',
    'html.dark .smp-up-card,html[data-theme="dark"] .smp-up-card{background:#1b1d25;color:#f1f2f6}',
    '.smp-up-head{padding:26px 26px 18px;text-align:center;background:linear-gradient(135deg,#e0003b 0%,#a10a8f 100%);color:#fff}',
    '.smp-up-badge{display:inline-flex;align-items:center;justify-content:center;width:52px;height:52px;border-radius:50%;background:rgba(255,255,255,.2);font-size:24px;margin-bottom:10px}',
    '.smp-up-title{margin:0;font-size:21px;font-weight:800;line-height:1.25}',
    '.smp-up-sub{margin:6px 0 0;font-size:13px;opacity:.9}',
    '.smp-up-body{padding:20px 26px 6px}',
    '.smp-up-list{list-style:none;margin:0 0 6px;padding:0}',
    '.smp-up-list li{display:flex;gap:10px;align-items:flex-start;font-size:13.5px;line-height:1.45;padding:7px 0}',
    '.smp-up-list li:before{content:"\\2713";flex:none;width:20px;height:20px;border-radius:50%;background:rgba(16,185,129,.16);color:#10b981;font-weight:800;font-size:12px;display:flex;align-items:center;justify-content:center;margin-top:1px}',
    '.smp-up-actions{display:flex;flex-direction:column;gap:10px;padding:14px 26px 8px}',
    '.smp-up-btn{display:block;width:100%;box-sizing:border-box;text-align:center;text-decoration:none;cursor:pointer;border:0;border-radius:12px;padding:13px 16px;font:inherit;font-size:14px;font-weight:700;transition:transform .12s ease,filter .12s ease}',
    '.smp-up-btn:hover{filter:brightness(1.06);transform:translateY(-1px)}',
    '.smp-up-primary{background:#e0003b;color:#fff;box-shadow:0 8px 20px rgba(224,0,59,.28)}',
    '.smp-up-secondary{background:transparent;color:inherit;border:1.5px solid rgba(120,120,140,.4)}',
    '.smp-up-later{display:block;margin:6px auto 18px;padding:6px 10px;background:none;border:0;cursor:pointer;font:inherit;font-size:12.5px;color:#8a8fa3}',
    '.smp-up-later:hover{text-decoration:underline}',
    '.smp-up-close{position:absolute;top:10px;right:12px;width:30px;height:30px;border:0;border-radius:50%;background:rgba(255,255,255,.2);color:#fff;font-size:18px;line-height:1;cursor:pointer}',
    '.smp-up-close:hover{background:rgba(255,255,255,.35)}'
  ].join('\n');

  function pricesUrl() {
    var a = document.querySelector('a[href*="/prices"], a[href*="#prices"]');
    return (a && a.getAttribute('href')) || 'https://simpliers.com/en/prices';
  }

  function close() {
    var root = document.getElementById(ROOT_ID);
    if (!root) return;
    root.classList.remove('smp-up-in');
    document.removeEventListener('keydown', onKey);
    setTimeout(function () { if (root.parentNode) root.parentNode.removeChild(root); }, 250);
  }

  function onKey(e) {
    if (e.key === 'Escape') close();
  }

  function open() {
    if (document.getElementById(ROOT_ID)) return;

    if (!document.getElementById(STYLE_ID)) {
      var style = document.createElement('style');
      style.id = STYLE_ID;
      style.textContent = CSS;
      document.head.appendChild(style);
    }

    var url = pricesUrl();
    var root = document.createElement('div');
    root.id = ROOT_ID;
    root.className = 'smp-up-overlay';
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    root.setAttribute('aria-labelledby', 'smp-up-title');
    root.innerHTML =
      '<div class="smp-up-card">' +
        '<button type="button" class="smp-up-close" aria-label="Close">&times;</button>' +
        '<div class="smp-up-head">' +
          '<div class="smp-up-badge">⭐</div>' +
          '<h3 class="smp-up-title" id="smp-up-title">Upgrade Your Subscription</h3>' +
          '<p class="smp-up-sub">Your winners are ready. Unlock more with a plan.</p>' +
        '</div>' +
        '<div class="smp-up-body"><ul class="smp-up-list">' +
          '<li>Run giveaways with more than 200 comments</li>' +
          '<li>Check advanced rules and set the countdown timer</li>' +
          '<li>Download winners and publish certified results</li>' +
        '</ul></div>' +
        '<div class="smp-up-actions">' +
          '<a class="smp-up-btn smp-up-primary" href="' + url + '" target="_blank" rel="noopener">Upgrade Your Subscription</a>' +
          '<a class="smp-up-btn smp-up-secondary" href="' + url + '" target="_blank" rel="noopener">Buy a One Time Package</a>' +
        '</div>' +
        '<button type="button" class="smp-up-later">Maybe later</button>' +
      '</div>';

    document.body.appendChild(root);
    root.querySelector('.smp-up-close').addEventListener('click', close);
    root.querySelector('.smp-up-later').addEventListener('click', close);
    root.addEventListener('click', function (e) { if (e.target === root) close(); });
    document.addEventListener('keydown', onKey);
    // next frame so the CSS transition runs
    requestAnimationFrame(function () { root.classList.add('smp-up-in'); });
  }

  window.SimpliersUpgradePopup = {
    show: function (opts) {
      var delay = (opts && typeof opts.delay === 'number') ? opts.delay : 900;
      setTimeout(open, delay);
    },
    close: close
  };
})(window);
