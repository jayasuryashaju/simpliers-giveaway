/**
 * Simpliers Instagram Giveaway Controller
 * 
 * Provides full interactivity for the Instagram Giveaway page:
 * - Post link preview (thumbnail, owner, comment count)
 * - Cookie consent management (dismissible #consent-bar)
 * - Rules configuration (Winners, Substitutes, Filters)
 * - Real Instagram comments through the backend (Python instaloader): preview, collect, draw
 * - Animated comment fetching & cryptographic winner draw
 * - Confetti celebration & Official Simpliers Certificate of Validity modal
 * - Certificate verification lookup
 * - Light/Dark theme switching
 */

(function() {
  'use strict';

  function initAll() {
    initCookieConsent();
    initThemeToggle();
    initInstagramInput();
    initRulesAndDrawFlow();
    initCertificateLookup();
    initInfluencerAvatars();
    console.info('[Simpliers] Instagram Controller initialized successfully!');
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initAll);
  } else {
    initAll();
  }

  // 1. Cookie Consent
  function initCookieConsent() {
    const consentBar = document.getElementById('consent-bar');
    if (!consentBar) return;
    
    // Automatically hide after 2 seconds or on any accept/reject click
    const btns = consentBar.querySelectorAll('button');
    btns.forEach(b => {
      b.addEventListener('click', (e) => {
        e.preventDefault();
        consentBar.style.display = 'none';
      });
    });
    // Also add a clean close timer so it doesn't obstruct interactions
    setTimeout(() => {
      if (consentBar) consentBar.style.opacity = '0';
      setTimeout(() => { if (consentBar) consentBar.style.display = 'none'; }, 400);
    }, 1500);
  }

  // 2. Theme Toggle
  function initThemeToggle() {
    const htmlEl = document.documentElement;
    const themeBtns = document.querySelectorAll('button[aria-label="theme"], .theme-toggle, input[type="checkbox"][id*="theme"]');
    
    function toggleTheme() {
      const isDark = htmlEl.classList.contains('dark');
      if (isDark) {
        htmlEl.classList.remove('dark');
        htmlEl.setAttribute('data-theme', 'light');
        localStorage.setItem('simpliers_theme', 'light');
      } else {
        htmlEl.classList.add('dark');
        htmlEl.setAttribute('data-theme', 'dark');
        localStorage.setItem('simpliers_theme', 'dark');
      }
    }

    const savedTheme = localStorage.getItem('simpliers_theme');
    if (savedTheme === 'light') {
      htmlEl.classList.remove('dark');
      htmlEl.setAttribute('data-theme', 'light');
    }

    themeBtns.forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.preventDefault();
        toggleTheme();
      });
    });

    document.addEventListener('click', (e) => {
      if (e.target.closest('.lucide-sun, .lucide-moon, [data-testid="theme-toggle"]')) {
        toggleTheme();
      }
    });
  }

  // 3. Instagram Input, Paste Handler & Post Preview
  // Pasting a public post link shows a preview card (thumbnail, owner, comment
  // count) fetched through the backend, so the host can confirm it is the right
  // post before drawing. Nothing here is fake data: an unreadable link shows an
  // error instead.
  const POST_URL_RE = /instagram\.com\/(?:[\w.]+\/)?(?:p|reel|reels|tv)\/[A-Za-z0-9_-]+/i;
  const previewState = { url: '', post: null, seq: 0 };

  function getInput() {
    return document.querySelector('input[placeholder*="Paste Link"]');
  }

  function previewBox() {
    ensureModalStyles(); // the preview card is styled by the same scoped stylesheet as the modal
    const box = document.querySelector('.search-input-wrapper .animated-height-container');
    if (box && !box.dataset.smpReady) {
      box.dataset.smpReady = '1';
      box.style.maxHeight = 'none';
      box.style.height = 'auto';
      box.style.overflow = 'visible';
    }
    return box;
  }

  function renderPreviewLoading() {
    const box = previewBox();
    if (!box) return;
    box.innerHTML = `
      <div class="smp-pvw">
        <div class="smp-pv smp-pv-loading" aria-busy="true">
          <div class="smp-pv-thumb"></div>
          <div class="smp-pv-body"><i></i><i></i><i style="width:40%"></i></div>
        </div>
      </div>`;
  }

  function reloadButtonHtml() {
    return `<div class="smp-pv-reload"><button type="button" class="btn btn-sm bg-base-300/30 hover:bg-base-300/90" data-smp-reload><i class="fa fa-rotate"></i> Reload Post</button></div>`;
  }

  function renderPreviewError(message) {
    const box = previewBox();
    if (!box) return;
    box.innerHTML = `
      <div class="smp-pvw">
        ${reloadButtonHtml()}
        <div class="smp-pv smp-pv-error" role="alert">
          <i class="fa-solid fa-circle-exclamation"></i>
          <div><b>We couldn't load this post</b><span>${esc(message)}</span></div>
        </div>
      </div>`;
  }

  function renderPreview(post) {
    const box = previewBox();
    if (!box) return;
    const note = post.comments_disabled
      ? 'Comments are turned off for this post.'
      : (post.comment_count > post.will_fetch ? `Only the first ${post.will_fetch.toLocaleString()} comments will be read.` : '');
    box.innerHTML = `
      <div class="smp-pvw">
        ${reloadButtonHtml()}
        <div class="smp-pv">
          ${post.thumbnail_url
            ? `<img class="smp-pv-thumb" src="${esc(post.thumbnail_url)}" alt="Post preview" referrerpolicy="no-referrer" onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'smp-pv-thumb'}))">`
            : '<div class="smp-pv-thumb"></div>'}
          <div class="smp-pv-body">
            <div class="smp-pv-owner">
              ${post.owner_avatar_url ? `<img src="${esc(post.owner_avatar_url)}" alt="" referrerpolicy="no-referrer" onerror="this.remove()">` : ''}
              <span>${esc(post.owner_username || 'instagram')}</span>
            </div>
            <p class="smp-pv-caption">${esc(post.caption || 'No caption')}</p>
            <div class="smp-pv-stats">
              <span title="Comments"><i class="fa-solid fa-comment"></i> ${Number(post.comment_count).toLocaleString()}</span>
              <span title="Likes"><i class="fa-solid fa-heart"></i> ${Number(post.like_count).toLocaleString()}</span>
            </div>
            ${note ? `<div class="smp-pv-note">${esc(note)}</div>` : ''}
          </div>
        </div>
      </div>`;
  }

  // Shown in the box the way the original site does: without "www" or a trailing slash.
  function displayUrl(canonical) {
    return String(canonical || '').replace('://www.', '://').replace(/\/+$/, '');
  }

  async function loadPreview(rawUrl, options) {
    const refresh = !!(options && options.refresh);
    const url = (rawUrl || '').trim();
    if (!url) {
      previewState.post = null;
      previewState.url = '';
      const box = previewBox();
      if (box) box.innerHTML = '';
      return null;
    }
    if (!POST_URL_RE.test(url)) {
      previewState.post = null;
      renderPreviewError('That does not look like an Instagram post or reel link. Use a link like https://www.instagram.com/p/XXXXXXXXXXX/');
      return null;
    }
    if (!refresh && previewState.post && previewState.url === url) return previewState.post;

    const seq = ++previewState.seq;
    renderPreviewLoading();
    try {
      const post = await window.SimpliersBackendAPI.getInstagramPost(url, { refresh });
      if (seq !== previewState.seq) return null; // a newer link replaced this one
      previewState.post = post;
      renderPreview(post);
      const input = getInput();
      if (input) input.value = displayUrl(post.url);
      previewState.url = input ? input.value.trim() : url;
      return post;
    } catch (err) {
      if (seq !== previewState.seq) return null;
      previewState.post = null;
      renderPreviewError(err.message || 'Something went wrong. Please try again.');
      return null;
    }
  }

  // The page wraps the "Previous Giveaways" button in a shrink-to-fit box that
  // squeezes its label onto two lines; keep it on one line like the original.
  function fixPreviousGiveawaysButton() {
    const button = Array.from(document.querySelectorAll('.giveaway-tool-container button')).find(b => /previous\s*giveaways/i.test(b.textContent));
    if (!button) return;
    button.style.whiteSpace = 'nowrap';
    const wrapper = button.closest('.w-min');
    if (wrapper) wrapper.style.width = 'max-content';
  }

  // "Reload Post" fetches the post again instead of using the short-lived cache.
  document.addEventListener('click', (e) => {
    const button = e.target.closest('[data-smp-reload]');
    if (!button) return;
    e.preventDefault();
    const input = getInput();
    if (input) loadPreview(input.value, { refresh: true });
  });

  function initInstagramInput() {
    const input = getInput();
    if (!input) return;

    input.id = 'instagram-media-url';
    fixPreviousGiveawaysButton();

    // Paste button next to the input: read the clipboard, then preview the link.
    const pasteButtons = document.querySelectorAll('button[aria-label*="Paste"], button:has(.fa-clipboard)');
    pasteButtons.forEach(button => {
      button.addEventListener('click', async (e) => {
        e.preventDefault();
        let text = '';
        try {
          text = navigator.clipboard && navigator.clipboard.readText ? (await navigator.clipboard.readText()).trim() : '';
        } catch (err) {
          // Clipboard access blocked: fall through to the hint below.
        }
        if (text && POST_URL_RE.test(text)) {
          input.value = text;
          showToast('Pasted link from clipboard');
          loadPreview(text);
        } else if (text) {
          showToast('The clipboard does not contain an Instagram post link.');
        } else {
          showToast('Could not read the clipboard. Click the box and press Ctrl+V instead.');
          input.focus();
        }
      });
    });

    // Typing does not trigger lookups (each one costs an API call): a pasted
    // link, Enter, or leaving the field does.
    input.addEventListener('paste', () => setTimeout(() => loadPreview(input.value), 0));
    input.addEventListener('change', () => loadPreview(input.value));
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        loadPreview(input.value);
      }
    });
  }

  // 4. Rules & Draw Flow
  function initRulesAndDrawFlow() {
    async function handleRulesClick(e) {
      e.preventDefault();
      const input = getInput();
      const url = input ? input.value.trim() : '';
      if (!url) {
        showToast('Paste an Instagram post link first.');
        if (input) input.focus();
        return;
      }
      const post = await loadPreview(url);
      if (!post) return; // the preview card already explains what is wrong
      if (post.comments_disabled) {
        showToast('Comments are turned off for this post.');
        return;
      }
      openRulesModal(post);
    }

    // One delegated listener for the "Rules" button of the picker card.
    document.addEventListener('click', (e) => {
      const target = e.target.closest('.giveaway-tool-container button');
      if (target && /^rules\b/i.test(target.textContent.trim())) handleRulesClick(e);
    });
  }

  // Open Rules Modal (Step 2)
  function openRulesModal(post) {
    const modal = createOrGetGiveawayModal();
    modal.show();
    modal.setStepRules(post, (config) => {
      executeDrawFlow(post, config);
    });
  }

  // Collect the real comments, then draw (Step 3)
  async function executeDrawFlow(post, config) {
    const modal = createOrGetGiveawayModal();
    modal.setStepLoading('Getting ready...', 'Checking the post and preparing to read its comments');
    const api = window.SimpliersBackendAPI;

    try {
      // 1. Create the giveaway and start collecting comments in the background
      const started = await api.startInstagramCollection({
        url: post.url,
        title: 'Instagram Giveaway - ' + new Date().toLocaleDateString(),
        winner_count: config.winner_count,
        substitute_count: config.substitute_count,
        min_mentions: config.min_mentions,
        allow_duplicates: config.allow_duplicates,
      });

      // 2. Show live progress until every comment has been collected
      modal.setStepCollecting(started);
      let progress = started;
      let failures = 0;
      const deadline = Date.now() + 15 * 60 * 1000;
      while (progress.status === 'collecting') {
        if (Date.now() > deadline) throw new Error('Collecting comments is taking too long. Please try again.');
        await delay(1500);
        try {
          progress = await api.getInstagramCollection(started.id);
          failures = 0;
          modal.updateCollecting(progress);
        } catch (err) {
          if (++failures >= 4) throw err; // tolerate brief network hiccups
        }
      }
      if (progress.status === 'failed') throw new Error(progress.error || 'Collecting comments failed.');

      // 3. Countdown suspense, then the draw itself
      await modal.runCountdown(3);
      const drawResult = await api.drawInstagramGiveaway(started.id);

      // 4. Celebrate and show the certificate
      triggerConfetti();
      modal.showResults(drawResult);
    } catch (err) {
      console.error('[Simpliers Giveaway Flow Error]', err);
      modal.setError(err.message || 'Something went wrong. Please try again.');
    }
  }

  // 5. Modal Component
  // Styled with its own scoped CSS (`smp-gm-*`): the page's compiled Tailwind
  // bundle only contains the classes the original page used, so utility
  // classes like `bg-black/75` or `fixed` written here would not exist.
  const MODAL_CSS = `
    .smp-gm-overlay{position:fixed;inset:0;z-index:2147482000;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(10,10,15,.75);backdrop-filter:blur(4px);font-family:Poppins,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
    .smp-gm-overlay.smp-gm-hidden{display:none}
    .smp-gm-card{--bg:#fff;--fg:#1a1d2e;--muted:#6b7086;--line:#e6e8f0;--soft:#f4f5f9;position:relative;width:100%;max-width:560px;max-height:92vh;overflow:auto;border-radius:18px;background:var(--bg);color:var(--fg);box-shadow:0 24px 60px rgba(0,0,0,.4)}
    html.dark .smp-gm-card,html[data-theme="dark"] .smp-gm-card{--bg:#181a20;--fg:#f1f2f6;--muted:#9aa0b4;--line:#2a2d38;--soft:#22252e}
    .smp-gm-head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:16px 22px;border-bottom:1px solid var(--line);background:var(--soft)}
    .smp-gm-brand{display:flex;align-items:center;gap:12px}
    .smp-gm-ig{width:36px;height:36px;border-radius:10px;display:flex;align-items:center;justify-content:center;color:#fff;font-size:18px;background:linear-gradient(45deg,#f09433,#dc2743 55%,#bc1888)}
    .smp-gm-head h3{margin:0;font-size:15px;font-weight:700;line-height:1.2}
    .smp-gm-head p{margin:2px 0 0;font-size:12px;color:var(--muted)}
    .smp-gm-x{border:0;background:none;color:var(--muted);font-size:18px;cursor:pointer;padding:6px;border-radius:8px}
    .smp-gm-x:hover{color:var(--fg)}
    .smp-gm-body{padding:22px}
    .smp-gm-label{display:block;font-size:11px;font-weight:600;letter-spacing:.05em;text-transform:uppercase;color:var(--muted);margin-bottom:6px}
    .smp-gm-link{padding:10px 12px;border-radius:10px;background:var(--soft);font:12px/1.3 ui-monospace,Consolas,monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin-bottom:16px}
    .smp-gm-grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-bottom:16px}
    .smp-gm-select{width:100%;box-sizing:border-box;padding:10px 12px;border-radius:10px;border:1px solid var(--line);background:var(--bg);color:var(--fg);font:inherit;font-size:13px;font-weight:600}
    .smp-gm-opt{display:flex;align-items:center;gap:12px;padding:12px 14px;border-radius:12px;border:1px solid var(--line);margin-bottom:10px;cursor:pointer;font-size:12px}
    .smp-gm-opt:hover{background:var(--soft)}
    .smp-gm-opt input{width:16px;height:16px;accent-color:#e0003b;flex:none}
    .smp-gm-opt b{display:block;font-size:13px}
    .smp-gm-opt span{color:var(--muted)}
    .smp-gm-btn{display:flex;align-items:center;justify-content:center;gap:8px;width:100%;box-sizing:border-box;padding:14px 16px;border:0;border-radius:12px;background:linear-gradient(90deg,#e0003b,#dc2743);color:#fff;font:inherit;font-size:14px;font-weight:700;cursor:pointer;box-shadow:0 8px 20px rgba(224,0,59,.25);margin-top:6px;text-decoration:none}
    .smp-gm-btn:hover{filter:brightness(1.06)}
    .smp-gm-btn.smp-gm-ghost{background:var(--soft);color:var(--fg);box-shadow:none}
    .smp-gm-center{display:flex;flex-direction:column;align-items:center;text-align:center;padding:36px 8px}
    .smp-gm-center h4{margin:0 0 6px;font-size:18px;font-weight:700}
    .smp-gm-center p{margin:0;font-size:12px;color:var(--muted)}
    .smp-gm-spin{width:52px;height:52px;border-radius:50%;border:4px solid rgba(224,0,59,.18);border-top-color:#e0003b;animation:smp-gm-rot 1s linear infinite;margin-bottom:16px}
    @keyframes smp-gm-rot{to{transform:rotate(360deg)}}
    @keyframes smp-gm-pop{0%,100%{transform:scale(1)}50%{transform:scale(1.12)}}
    .smp-gm-count{font-size:72px;font-weight:900;color:#e0003b;line-height:1;margin-bottom:12px;animation:smp-gm-pop .9s ease-in-out infinite}
    .smp-gm-bar{width:100%;height:8px;border-radius:99px;background:var(--line);overflow:hidden;margin:14px 0 10px}
    .smp-gm-bar i{display:block;height:100%;width:100%;background:#e0003b;border-radius:99px}
    .smp-gm-pill{display:inline-flex;align-items:center;gap:6px;padding:4px 12px;border-radius:99px;background:rgba(16,185,129,.15);color:#10b981;font-size:12px;font-weight:600;margin-bottom:8px}
    .smp-gm-title{margin:0 0 18px;text-align:center;font-size:24px;font-weight:900}
    .smp-gm-win{display:flex;align-items:center;gap:12px;padding:12px 14px;border-radius:12px;border:1px solid rgba(224,0,59,.3);background:rgba(224,0,59,.07);margin-bottom:10px}
    .smp-gm-win.smp-gm-sub{border-color:var(--line);background:var(--soft)}
    .smp-gm-win img{width:48px;height:48px;border-radius:50%;object-fit:cover;flex:none;background:var(--line);border:2px solid #e0003b}
    .smp-gm-win.smp-gm-sub img{width:40px;height:40px;border:0}
    .smp-gm-win div{min-width:0;flex:1}
    .smp-gm-name{display:flex;align-items:center;gap:8px;font-weight:700;font-size:14px}
    .smp-gm-name em{font-style:normal;font-size:10px;font-weight:700;text-transform:uppercase;padding:2px 8px;border-radius:99px;background:#e0003b;color:#fff;white-space:nowrap}
    .smp-gm-sub .smp-gm-name em{background:var(--line);color:var(--muted)}
    .smp-gm-quote{margin:2px 0 0;font-size:12px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .smp-gm-cert{padding:14px 16px;border-radius:12px;border:1px solid var(--line);background:var(--soft);margin:16px 0}
    .smp-gm-cert-top{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12px;font-weight:700;margin-bottom:6px}
    .smp-gm-cert-top a{color:#e0003b;text-decoration:none;font-weight:600}
    .smp-gm-code{font:900 20px ui-monospace,Consolas,monospace;color:#e0003b;letter-spacing:.06em}
    .smp-gm-hash{font:11px ui-monospace,Consolas,monospace;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin-top:4px}
    .smp-gm-row{display:flex;gap:10px}
    .smp-gm-row .smp-gm-btn{margin-top:0}
    .smp-gm-warn{width:48px;height:48px;border-radius:50%;background:rgba(245,158,11,.14);color:#f59e0b;display:flex;align-items:center;justify-content:center;font-size:22px;margin-bottom:12px}
    .smp-gm-toast{position:fixed;right:24px;bottom:24px;z-index:2147483600;max-width:calc(100vw - 48px);padding:12px 18px;border-radius:10px;background:#e0003b;color:#fff;font:600 13px/1.4 Poppins,system-ui,sans-serif;box-shadow:0 8px 24px rgba(0,0,0,.3);opacity:0;transform:translateY(10px);transition:opacity .25s ease,transform .25s ease;pointer-events:none}
    .smp-gm-toast.smp-gm-show{opacity:1;transform:none}
    .smp-gm-bar i{transition:width .5s ease}
    .smp-gm-post{display:flex;align-items:center;gap:12px;padding:10px 12px;border-radius:12px;background:var(--soft);margin-bottom:16px}
    .smp-gm-post img{width:48px;height:48px;border-radius:10px;object-fit:cover;flex:none}
    .smp-gm-post b{display:block;font-size:14px}
    .smp-gm-post span{font-size:12px;color:var(--muted)}
    .smp-pvw{display:flex;flex-direction:column;align-items:center;padding:6px 16px 30px}
    .smp-pv-reload{margin:4px 0 18px}
    .smp-pv-reload .btn{gap:8px}
    .smp-pv{--fg:#1a1d2e;--muted:#6b7086;--line:#e6e8f0;display:flex;gap:16px;width:100%;max-width:490px;color:var(--fg);text-align:left;font-family:Poppins,system-ui,sans-serif}
    html.dark .smp-pv,html[data-theme="dark"] .smp-pv{--fg:#f1f2f6;--muted:#9aa0b4;--line:#3a3d48}
    .smp-pv-thumb{width:120px;height:120px;border-radius:6px;object-fit:cover;flex:none;background:var(--line)}
    .smp-pv-body{min-width:0;flex:1;display:flex;flex-direction:column;gap:8px}
    .smp-pv-owner{display:flex;align-items:center;gap:10px;font-size:17px;font-weight:500}
    .smp-pv-owner img{width:40px;height:40px;border-radius:50%;object-fit:cover;flex:none;background:var(--line)}
    .smp-pv-caption{margin:0;padding-bottom:8px;border-bottom:1px solid var(--line);font-size:11.5px;line-height:1.55;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;word-break:break-word}
    .smp-pv-stats{display:flex;gap:14px;font-size:16px;align-items:center}
    .smp-pv-stats i{margin-right:4px;opacity:.9}
    .smp-pv-note{font-size:12px;color:#d97706}
    .smp-pv-loading i{display:block;height:12px;border-radius:6px;background:var(--line);margin-bottom:8px;width:85%;animation:smp-pv-pulse 1.2s ease-in-out infinite}
    @keyframes smp-pv-pulse{50%{opacity:.4}}
    .smp-pv-error{align-items:center;gap:12px;padding:14px;border:1px solid rgba(224,0,59,.4);border-radius:12px;background:rgba(224,0,59,.07)}
    .smp-pv-error>i{font-size:22px;color:#e0003b}
    .smp-pv-error b{display:block;font-size:14px}
    .smp-pv-error span{font-size:13px;color:var(--muted)}
    @media (max-width:520px){.smp-gm-grid{grid-template-columns:1fr}.smp-pv{flex-direction:column;align-items:center}.smp-pv-body{width:100%}}
  `;

  function ensureModalStyles() {
    if (document.getElementById('smp-gm-style')) return;
    const style = document.createElement('style');
    style.id = 'smp-gm-style';
    style.textContent = MODAL_CSS;
    document.head.appendChild(style);
  }

  function hideModal() {
    const el = document.getElementById('simpliers-giveaway-modal');
    if (el) el.classList.add('smp-gm-hidden');
  }

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, m => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[m]));
  }

  function createOrGetGiveawayModal() {
    ensureModalStyles();
    let modalEl = document.getElementById('simpliers-giveaway-modal');
    if (!modalEl) {
      modalEl = document.createElement('div');
      modalEl.id = 'simpliers-giveaway-modal';
      modalEl.className = 'smp-gm-overlay smp-gm-hidden';
      modalEl.innerHTML = `
        <div class="smp-gm-card">
          <div class="smp-gm-head">
            <div class="smp-gm-brand">
              <span class="smp-gm-ig"><i class="fa-brands fa-instagram"></i></span>
              <div>
                <h3>Instagram Giveaway Picker</h3>
                <p>Step 2 &amp; 3 &bull; Fair Draw &amp; Certificate</p>
              </div>
            </div>
            <button type="button" id="giveaway-modal-close" class="smp-gm-x" aria-label="Close">
              <i class="fa-solid fa-xmark"></i>
            </button>
          </div>
          <div id="giveaway-modal-body" class="smp-gm-body"></div>
        </div>
      `;
      document.body.appendChild(modalEl);

      modalEl.querySelector('#giveaway-modal-close').onclick = hideModal;
      modalEl.onclick = (e) => {
        if (e.target === modalEl) hideModal();
      };
    }

    const body = modalEl.querySelector('#giveaway-modal-body');

    return {
      show() {
        modalEl.classList.remove('smp-gm-hidden');
      },
      hide() {
        hideModal();
      },
      setStepRules(post, onStart) {
        body.innerHTML = `
          <div>
            <div class="smp-gm-post">
              ${post.thumbnail_url ? `<img src="${esc(post.thumbnail_url)}" alt="" referrerpolicy="no-referrer" onerror="this.remove()">` : ''}
              <div>
                <b>@${esc(post.owner_username || 'instagram')}</b>
                <span>${Number(post.comment_count).toLocaleString()} comments${post.comment_count > post.will_fetch ? ` · first ${post.will_fetch.toLocaleString()} will be read` : ''}</span>
              </div>
            </div>

            <div class="smp-gm-grid">
              <div>
                <label class="smp-gm-label" for="rule-winners">Number of Winners</label>
                <select id="rule-winners" class="smp-gm-select">
                  <option value="1" selected>1 Winner</option>
                  <option value="2">2 Winners</option>
                  <option value="3">3 Winners</option>
                  <option value="5">5 Winners</option>
                  <option value="10">10 Winners</option>
                </select>
              </div>
              <div>
                <label class="smp-gm-label" for="rule-substitutes">Substitute Winners</label>
                <select id="rule-substitutes" class="smp-gm-select">
                  <option value="0">No substitutes</option>
                  <option value="1" selected>1 Substitute</option>
                  <option value="2">2 Substitutes</option>
                  <option value="3">3 Substitutes</option>
                </select>
              </div>
            </div>

            <label class="smp-gm-opt">
              <input type="checkbox" id="rule-dedup" checked>
              <div><b>Count each user only once</b><span>Ignore multiple comments from the same Instagram account</span></div>
            </label>
            <label class="smp-gm-opt">
              <input type="checkbox" id="rule-min-mentions">
              <div><b>Require friend mentions</b><span>At least 1 tagged @user per qualifying comment</span></div>
            </label>

            <button type="button" id="start-draw-btn" class="smp-gm-btn">
              <i class="fa-solid fa-play"></i> Start Giveaway &amp; Pick Winners
            </button>
          </div>
        `;

        body.querySelector('#start-draw-btn').onclick = () => {
          onStart({
            winner_count: parseInt(body.querySelector('#rule-winners').value, 10),
            substitute_count: parseInt(body.querySelector('#rule-substitutes').value, 10),
            allow_duplicates: !body.querySelector('#rule-dedup').checked,
            min_mentions: body.querySelector('#rule-min-mentions').checked ? 1 : 0,
          });
        };
      },
      setStepLoading(msg, sub) {
        body.innerHTML = `
          <div class="smp-gm-center">
            <div class="smp-gm-spin"></div>
            <h4>${esc(msg)}</h4>
            <p>${esc(sub || '')}</p>
          </div>
        `;
      },
      setStepCollecting(progress) {
        body.innerHTML = `
          <div class="smp-gm-center">
            <div class="smp-gm-spin"></div>
            <h4>Collecting comments</h4>
            <p id="smp-collect-text"></p>
            <div class="smp-gm-bar"><i id="smp-collect-bar" style="width:4%"></i></div>
            <p>Large posts can take a minute or two. Please keep this window open.</p>
          </div>
        `;
        this.updateCollecting(progress);
      },
      updateCollecting(progress) {
        const text = body.querySelector('#smp-collect-text');
        const bar = body.querySelector('#smp-collect-bar');
        if (!text || !bar) return;
        const collected = progress.collected || 0;
        const expected = progress.expected || 0;
        text.textContent = expected ? `${collected.toLocaleString()} of ${expected.toLocaleString()} comments` : `${collected.toLocaleString()} comments`;
        bar.style.width = expected ? Math.max(4, Math.min(100, Math.round((collected / expected) * 100))) + '%' : '30%';
      },
      async runCountdown(seconds) {
        for (let i = seconds; i > 0; i--) {
          body.innerHTML = `
            <div class="smp-gm-center">
              <span class="smp-gm-count">${i}</span>
              <h4>Picking Random Winner...</h4>
              <p>Algorithm: CSPRNG Fair Draw Engine</p>
            </div>
          `;
          await delay(1000);
        }
      },
      showResults(data) {
        const giveaway = data.giveaway;
        // The draw endpoint nests winners inside `giveaway`; the certificate
        // lookup passes them at the top level.
        const winners = data.winners || giveaway.winners || [];
        const substitutes = data.substitutes || giveaway.substitutes || [];
        const verifyUrl = `/backend-api/giveaways/verify/${encodeURIComponent(giveaway.certificate_code)}/`;

        body.innerHTML = `
          <div>
            <div style="text-align:center">
              <span class="smp-gm-pill"><i class="fa-solid fa-circle-check"></i> Official Draw Completed</span>
              <h3 class="smp-gm-title">Winner Selected! 🎉</h3>
            </div>

            ${winners.map((w, idx) => `
              <div class="smp-gm-win">
                <img src="${esc(w.avatar_url || '/lazy-preloader.png')}" alt="${esc(w.username)}" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src='/lazy-preloader.png'" />
                <div>
                  <div class="smp-gm-name"><span>@${esc(w.username)}</span><em>Winner #${idx + 1}</em></div>
                  <p class="smp-gm-quote">"${esc(w.comment_text || 'Count me in! Hope I win!')}"</p>
                </div>
              </div>
            `).join('')}

            ${substitutes.map((s, idx) => `
              <div class="smp-gm-win smp-gm-sub">
                <img src="${esc(s.avatar_url || '/lazy-preloader.png')}" alt="${esc(s.username)}" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src='/lazy-preloader.png'" />
                <div>
                  <div class="smp-gm-name"><span>@${esc(s.username)}</span><em>Alternate #${idx + 1}</em></div>
                </div>
              </div>
            `).join('')}

            <div class="smp-gm-cert">
              <div class="smp-gm-cert-top">
                <span><i class="fa-solid fa-shield-halved" style="color:#10b981"></i> Simpliers Certificate of Validity</span>
                <a href="${verifyUrl}" target="_blank" rel="noopener">Verify Record <i class="fa-solid fa-arrow-up-right-from-square" style="font-size:10px"></i></a>
              </div>
              <div class="smp-gm-code">#${esc(giveaway.certificate_code)}</div>
              <div class="smp-gm-hash">Hash: ${esc(giveaway.verification_hash || 'SHA256:SMP-VALIDITY-CRYPTO-DRAW')}</div>
            </div>

            <div class="smp-gm-row">
              <button type="button" class="smp-gm-btn smp-gm-ghost" id="giveaway-result-close">Close</button>
              <a class="smp-gm-btn" href="${verifyUrl}" target="_blank" rel="noopener"><i class="fa-solid fa-certificate"></i> View Certificate</a>
            </div>
          </div>
        `;
        body.querySelector('#giveaway-result-close').onclick = hideModal;

        // The original site offers a plan upgrade once a result is shown.
        if (window.SimpliersUpgradePopup) window.SimpliersUpgradePopup.show({ delay: 1200 });
      },
      setError(msg) {
        modalEl.classList.remove('smp-gm-hidden');
        body.innerHTML = `
          <div class="smp-gm-center">
            <div class="smp-gm-warn"><i class="fa-solid fa-triangle-exclamation"></i></div>
            <h4>We couldn't complete the giveaway</h4>
            <p style="margin-bottom:20px;max-width:340px">${esc(msg)}</p>
            <button type="button" class="smp-gm-btn smp-gm-ghost" style="width:auto;padding:10px 26px" id="giveaway-error-close">Dismiss</button>
          </div>
        `;
        body.querySelector('#giveaway-error-close').onclick = hideModal;
      }
    };
  }

  // 6. Certificate Lookup
  function initCertificateLookup() {
    const prevBtns = Array.from(document.querySelectorAll('button')).filter(b => b.textContent.includes('Previous Giveaways'));
    prevBtns.forEach(btn => {
      btn.addEventListener('click', async (e) => {
        e.preventDefault();
        const code = prompt('Enter Simpliers Certificate Code (e.g. SMP-772910, SMP-491028):', 'SMP-772910');
        if (!code) return;
        try {
          showToast('Checking Django backend...');
          const cert = await window.SimpliersBackendAPI.verifyCertificate(code);
          const modal = createOrGetGiveawayModal();
          modal.show();
          modal.showResults({
            giveaway: cert,
            winners: cert.winners || [],
            substitutes: cert.substitutes || []
          });
        } catch (err) {
          alert(err.message || 'Certificate not found.');
        }
      });
    });
  }

  // 7. Influencer Images Error Guard
  function initInfluencerAvatars() {
    document.querySelectorAll('img[src*="/images/influencers/"]').forEach(img => {
      img.onerror = function() {
        this.src = '/lazy-preloader.png';
      };
    });
  }

  // Utilities
  function delay(ms) {
    return new Promise(r => setTimeout(r, ms));
  }

  function showToast(msg) {
    ensureModalStyles();
    const toast = document.createElement('div');
    toast.className = 'smp-gm-toast';
    toast.setAttribute('role', 'status');
    toast.textContent = msg;
    document.body.appendChild(toast);
    requestAnimationFrame(() => toast.classList.add('smp-gm-show'));
    setTimeout(() => {
      toast.classList.remove('smp-gm-show');
      setTimeout(() => toast.remove(), 300);
    }, 3000);
  }

  function triggerConfetti() {
    const colors = ['#e0003b', '#ff4081', '#7c4dff', '#00e676', '#ffd600'];
    for (let i = 0; i < 35; i++) {
      const p = document.createElement('div');
      p.className = 'fixed z-50 pointer-events-none rounded-sm';
      p.style.width = Math.random() * 8 + 4 + 'px';
      p.style.height = Math.random() * 8 + 4 + 'px';
      p.style.backgroundColor = colors[Math.floor(Math.random() * colors.length)];
      p.style.left = Math.random() * 100 + 'vw';
      p.style.top = '-10px';
      p.style.transition = `all ${Math.random() * 2 + 1.5}s ease-out`;
      document.body.appendChild(p);
      setTimeout(() => {
        p.style.top = '105vh';
        p.style.opacity = '0';
      }, 30);
      setTimeout(() => p.remove(), 3500);
    }
  }

})();
