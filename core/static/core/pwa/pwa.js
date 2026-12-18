/* Barber Aura — PWA: service worker + "O'rnatish" tugmasi */
(function () {
    'use strict';

    var DISMISS_KEY = 'barberAuraPwaDismissedAt';
    var DISMISS_DAYS = 7;

    var root = document.documentElement;
    var banner = document.getElementById('pwa-banner');
    var textEl = document.getElementById('pwa-banner-text');
    var closeBtn = document.getElementById('pwa-close');
    var installButtons = document.querySelectorAll('[data-pwa-install]');
    var deferredPrompt = null;

    var ua = navigator.userAgent || '';
    var isIOS = /iphone|ipad|ipod/i.test(ua) ||
        (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    var isAndroid = /android/i.test(ua);
    var isStandalone = window.matchMedia('(display-mode: standalone)').matches ||
        window.navigator.standalone === true;

    /* ---------- Service worker ---------- */
    if ('serviceWorker' in navigator && window.isSecureContext) {
        window.addEventListener('load', function () {
            navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function () {});
        });
    }

    /* ---------- Yordamchilar ---------- */
    function wasDismissedRecently() {
        try {
            var t = parseInt(localStorage.getItem(DISMISS_KEY) || '0', 10);
            return t && (Date.now() - t) < DISMISS_DAYS * 24 * 3600 * 1000;
        } catch (e) { return false; }
    }

    function syncBannerHeight() {
        if (banner && !banner.hidden) {
            root.style.setProperty('--pwa-banner-h', banner.offsetHeight + 'px');
        }
    }

    function showBanner() {
        if (!banner || isStandalone || wasDismissedRecently()) return;
        banner.hidden = false;
        root.classList.add('pwa-banner-on');
        syncBannerHeight();
    }

    function hideBanner() {
        if (!banner) return;
        banner.hidden = true;
        root.classList.remove('pwa-banner-on');
        root.style.removeProperty('--pwa-banner-h');
    }

    function setInstallButtonsVisible(visible) {
        installButtons.forEach(function (b) { b.hidden = !visible; });
    }

    function promptInstall() {
        if (!deferredPrompt) return;
        var p = deferredPrompt;
        deferredPrompt = null;
        p.prompt();
        p.userChoice.then(function () {
            setInstallButtonsVisible(false);
            hideBanner();
        });
    }

    /* ---------- Chrome / Edge / Android: o'rnatish mumkin ---------- */
    window.addEventListener('beforeinstallprompt', function (e) {
        e.preventDefault();
        deferredPrompt = e;
        if (textEl) {
            textEl.textContent = isAndroid
                ? 'Bosh ekranga qo‘shing: ilova kabi tez ochiladi.'
                : 'Ish stolida ikonka paydo bo‘ladi va alohida oynada ochiladi.';
        }
        setInstallButtonsVisible(true);
        showBanner();
    });

    window.addEventListener('appinstalled', function () {
        deferredPrompt = null;
        setInstallButtonsVisible(false);
        hideBanner();
    });

    installButtons.forEach(function (b) {
        b.addEventListener('click', function (ev) {
            ev.preventDefault();
            promptInstall();
        });
    });

    if (closeBtn) {
        closeBtn.addEventListener('click', function () {
            try { localStorage.setItem(DISMISS_KEY, String(Date.now())); } catch (e) {}
            hideBanner();
        });
    }

    window.addEventListener('resize', syncBannerHeight);

    /* ---------- iPhone / iPad (Safari): qo'lda qo'shish ko'rsatmasi ---------- */
    if (isIOS && !isStandalone) {
        if (textEl) {
            textEl.textContent = 'Safari’da “Ulashish” tugmasini bosing va “Bosh ekranga qo‘shish”ni tanlang.';
        }
        // iOS'da tugma ishlamaydi, faqat ko'rsatma
        installButtons.forEach(function (b) {
            if (b.classList.contains('pwa-install-btn')) b.hidden = true;
        });
        showBanner();
    }
})();
