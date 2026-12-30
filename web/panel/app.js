(() => {
  const host = location.hostname;
  if (
    (host === "localhost" || host === "127.0.0.1") &&
    location.port === "8000" &&
    location.pathname.startsWith("/panel")
  ) {
    location.replace(
      `${location.protocol}//${host}:4200${location.pathname}${location.search}${location.hash}`
    );
    return;
  }

  const API = "/api/v1";
  const LEGACY_STORAGE_KEY = "saaschatbot_token";
  const THEME_STORAGE_KEY = "omitel_panel_theme";
  const MAX_ALERT_RECIPIENTS = 5;
  let alertRecipientLimit = MAX_ALERT_RECIPIENTS;
  const CONV_FULL_REFRESH_LIVE_MS = 60000;
  // Cuentas con miles de chats: pintar la lista entera trababa el panel en cada refresco.
  const LIST_CHUNK = 80;
  let listRenderLimit = LIST_CHUNK;
  let listRenderKey = "";
  let listScrollBound = false;
  let listAvailable = 0;
  let listRendering = false;

  const state = {
    token: null,
    user: null,
    tenant: null,
    conversations: [],
    activeId: null,
    messages: [],
    ws: null,
    canWrite: false,
    canManageGlobal: false,
    canConnectWa: false,
    wa: { status: "disconnected", qr_base64: null, phone_number: null, phone_lock: null, chatwoot_inbox_url: null },
    chatListTab: "all",
    interestedCount: 0,
    onboarding: { alertCount: null, bookingEnabled: null, totalChats: 0 },
    subscription: null,
    mail: null,
    syncInProgress: false,
    autoSyncRequested: false,
    syncWatchdog: null,
    searchQuery: "",
    searchPool: null,
    searchTimer: null,
    panelMode: "chats",
    aiProfile: null,
    aiQuestions: [],
    quickShortcuts: [],
    shortcutsDraft: [],
    appointmentsDate: null,
    appointmentsDay: null,
    appointmentsStaffId: null,
    appointmentsScope: "day",
    appointmentsLoadSeq: 0,
    appointmentsBookStaffId: null,
    staff: [],
    teamUsers: [],
    chatAssignees: false,
    appointmentModalConversationId: null,
    aiStatus: null,
    aiNotice: null,
    aiNoticeTimer: null,
  };

  const tour = { active: false, autoChecked: false, steps: [], index: 0, root: null, target: null, cleanup: null, raf: 0 };
  const diag = { data: null, timer: 0, polls: 0, wasConnected: false, loading: false };
  const setupProgress = { done: null };
  let stripAction = null;
  let chatHintAction = null;
  let listEmptyAction = null;
  const CHECK_ICON = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
  const STRIP_ICONS = {
    pause: '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><rect x="7" y="5.5" width="3.4" height="13" rx="1.2" fill="currentColor"/><rect x="13.6" y="5.5" width="3.4" height="13" rx="1.2" fill="currentColor"/></svg>',
    warn: '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" d="M12 7.5v5.5M12 16.6v.01"/></svg>',
    wa: '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" d="M20 12a8 8 0 0 1-11.6 7.1L4 20.5l1.4-4.6A8 8 0 1 1 20 12zM4 4l16 16"/></svg>',
  };
  // El QR no se puede escanear con el mismo celular que lo muestra: ahí se vincula con código.
  const waLink = { mode: "qr", editingPhone: false };
  const PAIR_PHONE_KEY = "omitel.pairPhone";
  let waConnectInFlight = null;

  // Caché de resultados de media: msgId → {ok: bool, data?} para no repetir fetches
  const mediaCache = new Map();
  let pendingImage = null; // foto pegada o adjunta en el chat, antes de enviarla
  let pendingFile = null; // documento o video adjunto con el «+», antes de enviarlo

  const $ = (id) => document.getElementById(id);

  // Indicativos de Latinoamérica (+ EE. UU./Canadá y España). `len`: dígitos del número local de celular.
  const PHONE_COUNTRIES = [
    { iso: "CO", name: "Colombia", flag: "🇨🇴", dial: "57", len: 10, example: "300 123 4567" },
    { iso: "AR", name: "Argentina", flag: "🇦🇷", dial: "54", len: 11, example: "9 11 2345 6789" },
    { iso: "BO", name: "Bolivia", flag: "🇧🇴", dial: "591", len: 8, example: "7123 4567" },
    { iso: "BR", name: "Brasil", flag: "🇧🇷", dial: "55", len: 11, example: "11 91234 5678" },
    { iso: "CA", name: "Canadá", flag: "🇨🇦", dial: "1", len: 10, example: "416 555 0123" },
    { iso: "CL", name: "Chile", flag: "🇨🇱", dial: "56", len: 9, example: "9 1234 5678" },
    { iso: "CR", name: "Costa Rica", flag: "🇨🇷", dial: "506", len: 8, example: "8312 3456" },
    { iso: "CU", name: "Cuba", flag: "🇨🇺", dial: "53", len: 8, example: "5123 4567" },
    { iso: "EC", name: "Ecuador", flag: "🇪🇨", dial: "593", len: 9, example: "99 123 4567" },
    { iso: "SV", name: "El Salvador", flag: "🇸🇻", dial: "503", len: 8, example: "7012 3456" },
    { iso: "ES", name: "España", flag: "🇪🇸", dial: "34", len: 9, example: "612 34 56 78" },
    { iso: "US", name: "Estados Unidos", flag: "🇺🇸", dial: "1", len: 10, example: "201 555 0123" },
    { iso: "GT", name: "Guatemala", flag: "🇬🇹", dial: "502", len: 8, example: "5123 4567" },
    { iso: "HN", name: "Honduras", flag: "🇭🇳", dial: "504", len: 8, example: "9123 4567" },
    { iso: "MX", name: "México", flag: "🇲🇽", dial: "52", len: 10, example: "55 1234 5678" },
    { iso: "NI", name: "Nicaragua", flag: "🇳🇮", dial: "505", len: 8, example: "8123 4567" },
    { iso: "PA", name: "Panamá", flag: "🇵🇦", dial: "507", len: 8, example: "6123 4567" },
    { iso: "PY", name: "Paraguay", flag: "🇵🇾", dial: "595", len: 9, example: "961 456 789" },
    { iso: "PE", name: "Perú", flag: "🇵🇪", dial: "51", len: 9, example: "912 345 678" },
    { iso: "PR", name: "Puerto Rico", flag: "🇵🇷", dial: "1", len: 10, example: "787 234 5678" },
    { iso: "DO", name: "República Dominicana", flag: "🇩🇴", dial: "1", len: 10, example: "809 234 5678" },
    { iso: "UY", name: "Uruguay", flag: "🇺🇾", dial: "598", len: 8, example: "94 231 234" },
    { iso: "VE", name: "Venezuela", flag: "🇻🇪", dial: "58", len: 10, example: "412 123 4567" },
  ];
  const PHONE_OTHER = "OTHER";
  const NANP_AREAS = { PR: ["787", "939"], DO: ["809", "829", "849"] };

  const phoneCountry = (iso) => PHONE_COUNTRIES.find((c) => c.iso === iso) || null;

  // +1 lo comparten EE. UU., Canadá, Puerto Rico y República Dominicana: decide el código de área.
  function countryForDigits(digits) {
    if (digits.startsWith("1")) {
      const area = digits.slice(1, 4);
      const nanp = Object.keys(NANP_AREAS).find((iso) => NANP_AREAS[iso].includes(area));
      return phoneCountry(nanp || "US");
    }
    return PHONE_COUNTRIES
      .filter((c) => c.dial !== "1" && digits.startsWith(c.dial))
      .sort((a, b) => b.dial.length - a.dial.length)[0] || null;
  }

  function defaultPhoneCountry() {
    const own = String(state.wa?.phone_number || "").replace(/\D/g, "");
    return (own && countryForDigits(own)?.iso) || "CO";
  }

  function splitPhone(value) {
    const raw = String(value || "").trim();
    const digits = raw.replace(/\D/g, "");
    if (!digits) return { iso: defaultPhoneCountry(), national: "" };
    if (/[a-z]/i.test(raw)) return { iso: PHONE_OTHER, national: raw };
    if (!raw.startsWith("+")) return { iso: defaultPhoneCountry(), national: raw };
    const country = countryForDigits(digits);
    if (!country) return { iso: PHONE_OTHER, national: raw };
    return { iso: country.iso, national: digits.slice(country.dial.length) };
  }

  function phoneCountryOptions(selected) {
    const options = PHONE_COUNTRIES.map(
      (c) => `<option value="${c.iso}"${c.iso === selected ? " selected" : ""}>${c.flag} +${c.dial} ${c.name}</option>`
    );
    options.push(`<option value="${PHONE_OTHER}"${selected === PHONE_OTHER ? " selected" : ""}>Otro país</option>`);
    return options.join("");
  }

  // Cerrado muestra solo «🇨🇴 +57»; al abrirlo, la lista con los nombres.
  function showPhoneCountryNames(select, full) {
    [...select.options].forEach((opt) => {
      const country = phoneCountry(opt.value);
      if (!country) return;
      opt.textContent = full || !opt.selected
        ? `${country.flag} +${country.dial} ${country.name}`
        : `${country.flag} +${country.dial}`;
    });
  }

  function syncPhonePlaceholder(input, select) {
    const country = phoneCountry(select.value);
    input.placeholder = country ? country.example : "+44 7700 900123";
  }

  // Envuelve un <input type="tel"> con el selector de país; el input queda solo con el número local.
  function enhancePhoneInput(input) {
    if (!input || input.dataset.phoneEnhanced) return;
    input.dataset.phoneEnhanced = "1";
    const wrap = document.createElement("div");
    wrap.className = "phone-field";
    const select = document.createElement("select");
    select.className = "phone-country";
    select.setAttribute("aria-label", "País");
    input.parentNode.insertBefore(wrap, input);
    wrap.append(select, input);
    input.classList.add("phone-number");
    setPhoneValue(input, input.value);
    select.addEventListener("mousedown", () => showPhoneCountryNames(select, true));
    select.addEventListener("focus", () => showPhoneCountryNames(select, true));
    select.addEventListener("blur", () => showPhoneCountryNames(select, false));
    select.addEventListener("change", () => {
      syncPhonePlaceholder(input, select);
      showPhoneCountryNames(select, false);
      input.focus();
    });
    // Si pegan o escriben el número completo con +, el indicativo pasa al selector.
    const absorbPrefix = () => {
      if (input.value.trim().startsWith("+")) setPhoneValue(input, input.value);
    };
    input.addEventListener("blur", absorbPrefix);
    input.addEventListener("paste", () => setTimeout(absorbPrefix, 0));
  }

  function setPhoneValue(input, value) {
    const select = input.parentNode.querySelector(".phone-country");
    if (!select) {
      input.value = value || "";
      return;
    }
    const { iso, national } = splitPhone(value);
    select.innerHTML = phoneCountryOptions(iso);
    showPhoneCountryNames(select, false);
    input.value = national;
    syncPhonePlaceholder(input, select);
  }

  function getPhoneValue(input) {
    if (!input) return "";
    const raw = input.value.trim();
    let digits = raw.replace(/\D/g, "");
    if (!digits || /[a-z]/i.test(raw)) return raw;
    const country = phoneCountry(input.parentNode.querySelector(".phone-country")?.value);
    if (raw.startsWith("+") || !country) return `+${digits}`;
    digits = digits.replace(/^0+/, "");
    if (digits.startsWith(country.dial) && digits.length === country.dial.length + country.len) {
      digits = digits.slice(country.dial.length);
    }
    // WhatsApp en Argentina usa +54 9 antes del código de área.
    if (country.iso === "AR" && digits.length === 10) digits = `9${digits}`;
    return `+${country.dial}${digits}`;
  }

  function isLocalDev() {
    const host = location.hostname;
    return host === "localhost" || host === "127.0.0.1";
  }

  // El backend inyecta la URL del sitio: en producción el panel vive en otro dominio.
  const SITE_URL = String(
    document.querySelector('meta[name="omitel-site-url"]')?.getAttribute("content") || ""
  ).replace(/\/$/, "");

  function siteUrl(path) {
    return SITE_URL && !isLocalDev() ? `${SITE_URL}${path}` : path;
  }

  document.querySelectorAll("a[data-site-path]").forEach((a) => {
    a.setAttribute("href", siteUrl(a.getAttribute("data-site-path")));
  });

  function isDevToolsEnabled() {
    return isLocalDev() || new URLSearchParams(location.search).has("debug");
  }

  function devWarn(...args) {
    if (isDevToolsEnabled()) console.warn(...args);
  }

  const WA_LINK_REJECTED_MSG =
    "WhatsApp no aceptó vincular este número. En el celular: actualiza WhatsApp, entra a " +
    "Dispositivos vinculados y cierra los que no uses. Luego espera unas horas sin reintentar " +
    "y conecta escaneando el código QR desde un computador.";

  const WA_WRONG_NUMBER_MSG =
    "Se intentó vincular un celular distinto al de la empresa. Omitel lo rechazó a propósito: " +
    "solo el dueño puede vincular, y solo con el número fijo del negocio. " +
    "No uses el WhatsApp personal de un asesor.";

  const COMPRESS_PDF_URL = "https://www.ilovepdf.com/es/comprimir_pdf";

  function compressLinkHtml(text) {
    return escapeHtml(text).replace(
      "ilovepdf.com/es/comprimir_pdf",
      `<a href="${COMPRESS_PDF_URL}" target="_blank" rel="noopener">ilovepdf.com/es/comprimir_pdf</a>`
    );
  }

  function compressButtonHtml(text) {
    return String(text || "").includes("ilovepdf")
      ? `<a class="btn primary import-compress" href="${COMPRESS_PDF_URL}" target="_blank" rel="noopener">Comprimir PDF gratis</a>`
      : "";
  }

  function alertWithCompress(message) {
    if (!String(message || "").includes("ilovepdf")) {
      alert(message);
      return;
    }
    askConfirm({
      title: "El archivo pesa demasiado",
      text: `${message}\n\nToca «Comprimir PDF gratis» para abrir la página y comprimirlo ahora.`,
      confirmLabel: "Comprimir PDF gratis",
      href: COMPRESS_PDF_URL,
    });
  }

  function humanizeWaError(msg) {
    const raw = (msg || "").trim();
    const lower = raw.toLowerCase();
    if (!raw) return "No pudimos conectar WhatsApp. Intenta de nuevo en unos segundos.";
    if (lower.includes("dev.sh") || lower.includes("waha-docker") || lower.includes("evolution-mac")) {
      return "No pudimos conectar WhatsApp. Intenta de nuevo o recarga la página.";
    }
    if (lower.includes("abort") || lower.includes("timeout") || lower.includes("tardó")) {
      return "La conexión tardó demasiado. Revisa tu internet e intenta otra vez.";
    }
    if (lower.includes("backend") || lower.includes("servidor")) {
      return "El servidor no responde. Espera un momento y recarga la página.";
    }
    if (
      lower.includes("vincular nuevos dispositivos") ||
      lower.includes("vincular dispositivo") ||
      lower.includes("unable to link") ||
      lower.includes("link device")
    ) {
      return (
        "WhatsApp no deja vincular ahora. En el celular: Ajustes → Dispositivos vinculados " +
        "y cierra las sesiones que no uses. Espera 2 o 3 minutos, toca Conectar otra vez y escanea el QR nuevo."
      );
    }
    return raw;
  }

  const BACKEND_OFFLINE_MSG = isLocalDev()
    ? "El servidor no responde. En una terminal ejecuta: ./scripts/dev.sh — luego recarga esta página (Cmd+R)."
    : "El servidor no responde. Espera un momento y recarga la página.";

  async function pingBackend(timeoutMs = 4000) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      const res = await fetch(`${API}/auth/providers`, {
        signal: ctrl.signal,
        credentials: "include",
      });
      clearTimeout(timer);
      return res.ok;
    } catch {
      clearTimeout(timer);
      return false;
    }
  }

  function setBackendOfflineBanner(offline, message) {
    const banner = $("login-offline-banner");
    const continueBtn = $("login-continue-btn");
    if (banner) {
      banner.textContent = message || BACKEND_OFFLINE_MSG;
      banner.classList.toggle("hidden", !offline);
    }
    if (continueBtn) continueBtn.disabled = !!offline;
  }

  async function ensureBackendOnline() {
    const ok = await pingBackend(4000);
    setBackendOfflineBanner(!ok);
    return ok;
  }

  function bindOAuthLink(el) {
    if (!el) return;
    el.addEventListener("click", async (event) => {
      event.preventDefault();
      const href = el.getAttribute("href") || "";
      if (!(await ensureBackendOnline())) {
        setLoginError(loginError, BACKEND_OFFLINE_MSG);
        return;
      }
      window.location.assign(href);
    });
  }

  function getTheme() {
    try {
      const stored = localStorage.getItem(THEME_STORAGE_KEY);
      return stored === "light" ? "light" : "dark";
    } catch {
      return "dark";
    }
  }

  function syncThemeToggles(theme) {
    const checked = theme === "light";
    const panelToggle = $("theme-toggle");
    const loginToggle = $("theme-toggle-login");
    if (panelToggle) panelToggle.checked = checked;
    if (loginToggle) loginToggle.checked = checked;
  }

  function syncThemeColor(theme) {
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", theme === "light" ? "#f4f6fb" : "#0b141a");
  }

  function applyTheme(theme) {
    const next = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    syncThemeColor(next);
    try {
      localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch {
      /* ignore */
    }
    syncThemeToggles(next);
  }

  function bindThemeToggle(el) {
    if (!el) return;
    el.addEventListener("change", () => {
      applyTheme(el.checked ? "light" : "dark");
    });
  }

  const loginView = $("login-view");
  const panelView = $("panel-view");
  const loginForm = $("login-form");
  const loginError = $("login-error");
  const loginStepEmail = $("login-step-email");
  const loginStepRegister = $("login-step-register");
  const loginStepSent = $("login-step-sent");
  let loginEmail = "";
  const conversationList = $("conversation-list");
  const messagesEl = $("messages");
  let pinnedToBottom = true;
  let ordersAutoPane = true;
  const emptyChat = $("empty-chat");
  const activeChat = $("active-chat");

  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const EASE_OUT = "cubic-bezier(0.23, 1, 0.32, 1)";
  const EASE_DRAWER = "cubic-bezier(0.32, 0.72, 0, 1)";

  function animateIn(el, { x = 0, y = 0, scale = 1, opacity = 0, duration = 200, easing = EASE_OUT, delay = 0, origin } = {}) {
    if (!el?.animate || reducedMotion.matches) return;
    if (origin) el.style.transformOrigin = origin;
    el.animate(
      [
        { opacity, transform: `translate(${x}px, ${y}px) scale(${scale})` },
        { opacity: 1, transform: "none" },
      ],
      { duration, easing, delay, fill: "backwards" }
    );
  }

  function mountTabPill(bar) {
    if (!bar) return;
    const pill = document.createElement("span");
    pill.className = "tab-pill";
    pill.setAttribute("aria-hidden", "true");
    bar.prepend(pill);
    bar.classList.add("has-pill");
    const place = () => {
      const tab = bar.querySelector(":scope > .active:not(.hidden)");
      if (!tab || !tab.offsetWidth) {
        pill.classList.remove("is-placed");
        return;
      }
      pill.style.width = `${tab.offsetWidth}px`;
      pill.style.height = `${tab.offsetHeight}px`;
      pill.style.transform = `translate(${tab.offsetLeft}px, ${tab.offsetTop}px)`;
      if (!pill.classList.contains("is-placed")) {
        pill.classList.add("is-placed");
        requestAnimationFrame(() => pill.classList.add("is-live"));
      }
    };
    new MutationObserver((records) => {
      if (records.some((r) => r.target !== pill)) place();
    }).observe(bar, { subtree: true, attributes: true, attributeFilter: ["class"] });
    const resize = new ResizeObserver(place);
    resize.observe(bar);
    bar.querySelectorAll(":scope > button").forEach((tab) => resize.observe(tab));
    place();
  }

  let toastTimer = null;
  function toast(text, { tone = "ok", duration } = {}) {
    let el = $("omi-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "omi-toast";
      el.className = "omi-toast";
      el.setAttribute("role", "status");
      el.setAttribute("aria-live", "polite");
      el.innerHTML = '<span class="omi-toast-icon" aria-hidden="true"></span><span class="omi-toast-text"></span>';
      el.addEventListener("click", () => el.classList.remove("is-open"));
      document.body.appendChild(el);
      el.getBoundingClientRect();
    }
    el.dataset.tone = tone;
    el.querySelector(".omi-toast-icon").textContent = tone === "error" ? "!" : tone === "info" ? "i" : "✓";
    el.querySelector(".omi-toast-text").textContent = text;
    el.classList.add("is-open");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("is-open"), duration || Math.min(7000, 2600 + text.length * 40));
  }

  function waitForNetwork(ms) {
    return new Promise((resolve) => {
      const done = () => {
        clearTimeout(timer);
        window.removeEventListener("online", done);
        resolve();
      };
      const timer = setTimeout(done, navigator.onLine === false ? 60000 : ms);
      window.addEventListener("online", done);
    });
  }

  let netPillTimer = null;
  function setNetPill(offline) {
    clearTimeout(netPillTimer);
    let el = $("net-pill");
    if (!el) {
      el = document.createElement("div");
      el.id = "net-pill";
      el.className = "net-pill";
      el.setAttribute("role", "status");
      el.setAttribute("aria-live", "polite");
      el.innerHTML = '<span class="net-pill-dot" aria-hidden="true"></span><span class="net-pill-text"></span>';
      document.body.appendChild(el);
      el.getBoundingClientRect();
    }
    const text = el.querySelector(".net-pill-text");
    if (offline) {
      el.dataset.state = "offline";
      text.textContent = "Sin conexión · lo que escribas se envía al volver";
      netPillTimer = setTimeout(() => el.classList.add("is-open"), 700);
      return;
    }
    if (!el.classList.contains("is-open")) return;
    el.dataset.state = "online";
    text.textContent = "Conexión restablecida";
    netPillTimer = setTimeout(() => el.classList.remove("is-open"), 1800);
  }

  const SKEL_W = [62, 48, 70, 55, 40, 66, 58, 44];
  function skeletonHtml(kind, n = 6, tag = "li") {
    const rows = Array.from({ length: n }, (_, i) => i);
    if (kind === "chats") {
      return rows
        .map(
          (i) => `<li class="skel-row" aria-hidden="true"><span class="skel-lines">` +
            `<span class="skel" style="width:${SKEL_W[i % 8]}%"></span>` +
            `<span class="skel skel-sm" style="width:${SKEL_W[(i + 3) % 8] + 20}%"></span></span></li>`
        )
        .join("");
    }
    if (kind === "messages") {
      const bubbles = [["in", 58], ["in", 38], ["out", 52], ["in", 66], ["out", 34], ["out", 48]];
      return `<div class="skel-thread" aria-hidden="true">${bubbles
        .map(([d, w]) => `<span class="skel skel-bubble ${d}" style="width:${w}%"></span>`)
        .join("")}</div>`;
    }
    return rows
      .map(
        (i) => `<${tag} class="skel-card" aria-hidden="true"><span class="skel" style="width:${SKEL_W[i % 8] - 10}%"></span>` +
          `<span class="skel skel-sm" style="width:${SKEL_W[(i + 2) % 8] + 15}%"></span></${tag}>`
      )
      .join("");
  }

  function showSkeleton(el, kind, n, delay = 120) {
    if (!el) return () => {};
    const timer = setTimeout(() => {
      el.innerHTML = skeletonHtml(kind, n, /^(UL|OL)$/.test(el.tagName) ? "li" : "div");
      el.setAttribute("aria-busy", "true");
    }, delay);
    return () => {
      clearTimeout(timer);
      el.removeAttribute("aria-busy");
    };
  }

  const msgCache = new Map();
  function cacheMessages(id, msgs) {
    if (!id || !msgs?.length) return;
    msgCache.delete(id);
    msgCache.set(id, msgs);
    if (msgCache.size > 30) msgCache.delete(msgCache.keys().next().value);
  }

  function setStatusText(id, text) {
    const el = $(id);
    const msg = text || "";
    if (msg.startsWith("✓ ")) {
      toast(msg.slice(2));
      if (el) el.textContent = "";
      return;
    }
    if (el) el.textContent = msg;
  }

  mountTabPill(document.querySelector(".sidebar-mode-tabs"));
  mountTabPill(document.querySelector(".chat-tabs"));
  mountTabPill(document.querySelector(".ai-sections"));
  document.querySelector(".ai-sections").addEventListener("click", (e) => {
    const tab = e.target.closest(".ai-section-tab");
    if (tab) showAiSection(tab.dataset.aiSection);
  });

  const sendForm = $("send-form");
  const messageInput = $("message-input");
  const wsStatus = $("ws-status");
  const waStatus = $("wa-status");

  function headers(json = true) {
    const h = {};
    if (json) h["Content-Type"] = "application/json";
    return h;
  }

  function networkError(msg) {
    const e = new Error(msg);
    e.network = true;
    return e;
  }

  const READ_RETRY_MS = [1200, 2500, 4000];
  /** Las lecturas se reintentan solas: un micro-corte de red no debe convertirse en un error en pantalla. */
  async function api(path, options = {}, timeoutMs = 8000) {
    const isRead = !options.method || options.method === "GET";
    for (let attempt = 0; ; attempt++) {
      try {
        return await apiOnce(path, options, timeoutMs);
      } catch (err) {
        if (!isRead || !err.network || attempt >= READ_RETRY_MS.length || navigator.onLine === false) throw err;
        await new Promise((resolve) => setTimeout(resolve, READ_RETRY_MS[attempt]));
      }
    }
  }

  async function apiOnce(path, options = {}, timeoutMs = 8000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const isForm = options.body instanceof FormData;
    try {
      const res = await fetch(`${API}${path}`, {
        ...options,
        credentials: "include",
        signal: controller.signal,
        headers: isForm
          ? { ...(options.headers || {}) }
          : { ...headers(), ...(options.headers || {}) },
      });
      const text = await res.text();
      let data = null;
      try {
        data = text ? JSON.parse(text) : null;
      } catch {
        data = text;
      }
      if (res.status === 401) {
        const e = new Error(
          "Sesión expirada. Recarga la página (Cmd+R) o entra de nuevo desde la landing."
        );
        e.status = 401;
        throw e;
      }
      if (!res.ok) {
        const detail = data?.detail;
        let msg = detail || (typeof data === "string" ? data : "Error");
        if (typeof msg === "object") msg = JSON.stringify(msg);
        if (res.status === 503 && path.includes("/whatsapp/")) {
          msg = detail || "Servicio de WhatsApp no disponible. Revisa que Evolution o WAHA esté corriendo.";
        } else if (res.status === 404 && path.includes("/interest")) {
          msg = "Función no disponible — reinicia el backend (uvicorn) para cargar la última versión.";
        } else if (res.status === 404 && detail === "Conversación no encontrada") {
          msg = "Conversación no encontrada";
        } else if (res.status === 404 && !detail) {
          msg = "No encontrado";
        }
        const e = new Error(msg);
        e.status = res.status;
        throw e;
      }
      return data;
    } catch (err) {
      if (err.name === "AbortError") throw networkError("La conexión está lenta. Intenta de nuevo.");
      const raw = String(err?.message || err || "");
      if (
        raw === "Load failed" ||
        raw === "Failed to fetch" ||
        raw.includes("NetworkError") ||
        raw.includes("network")
      ) {
        throw networkError("Sin conexión a internet. Revisa tu señal.");
      }
      throw err;
    } finally {
      clearTimeout(timer);
    }
  }

  function siteLoginUrl(nextPath) {
    const next = encodeURIComponent(nextPath || "/panel");
    if (isLocalDev() && location.port === "8000") {
      return `${location.protocol}//${location.hostname}:4200/login?next=${next}`;
    }
    return siteUrl(`/login?next=${next}`);
  }

  function redirectToSiteLogin() {
    const search = location.search || "";
    const nextPath = `/panel${search}`;
    window.location.href = siteLoginUrl(nextPath);
  }

  function showLogin() {
    redirectToSiteLogin();
  }

  function showPanel() {
    loginView?.classList.add("hidden");
    panelView?.classList.remove("hidden");
  }

  function resetPanelState() {
    stopWaPoll();
    stopWaHeartbeat();
    stopLivePoll();
    state.user = null;
    state.tenant = null;
    state.conversations = [];
    state.activeId = null;
    state.messages = [];
    state._messagesSig = "";
    state.canWrite = false;
    state.canManageGlobal = false;
    state.canConnectWa = false;
    state.chatAssignees = false;
    state.chatListTab = "all";
    state.interestedCount = 0;
    state.onboarding = { alertCount: null, bookingEnabled: null, totalChats: 0 };
    state.subscription = null;
    state.panelMode = "chats";
    state.aiProfile = null;
    tryAi.turns.forEach((t) => t.media?.url && URL.revokeObjectURL(t.media.url));
    tryAi.turns = [];
    clearTryAiFile();
    renderTryAi();
    state.quickShortcuts = [];
    state.shortcutsDraft = [];
    state.results = null;
    document.querySelectorAll(".results-slot").forEach((slot) => {
      slot.classList.add("hidden");
      slot.innerHTML = "";
    });
    state.wa = { status: "disconnected", qr_base64: null, phone_number: null, chatwoot_inbox_url: null };
    setWsBadge(false);
    updateWaBadge("disconnected");
    hideQrModal();
    conversationList.innerHTML = "";
    emptyChat.classList.remove("hidden");
    activeChat.classList.add("hidden");
    $("ai-setup-panel").classList.add("hidden");
    $("appointments-panel").classList.add("hidden");
    $("inventory-panel").classList.add("hidden");
    $("orders-panel").classList.add("hidden");
    $("quotes-panel").classList.add("hidden");
    $("ai-alert-banner").classList.add("hidden");
    setupProgress.done = null;
    $("ai-questions-badge").classList.add("hidden");
    $("orders-badge").classList.add("hidden");
    msgCache.clear();
    state.convCache = null;
    state.productsLoaded = false;
    $("mode-orders").classList.add("hidden");
    state.orders = [];
    $("sidebar-chats").classList.remove("hidden");
    $("mode-chats").classList.add("active");
    $("mode-orders").classList.remove("active");
    $("mode-quotes")?.classList.remove("active");
    $("mode-appointments").classList.remove("active");
    $("mode-inventory").classList.remove("active");
    $("mode-ai").classList.remove("active");
    $("chat-area").classList.remove("ai-setup-mode", "appointments-mode");
    $("business-name").textContent = "—";
    $("user-label").textContent = "";
    setChatListTab("all");
    updateInterestedBadge();
    endTour({ remember: false });
    tour.autoChecked = false;
    renderOnboarding();
  }

  function resetLoginForm() {
    loginEmail = "";
    showLoginStep("email");
    loginForm?.reset();
    [loginError, $("login-error-register")].forEach((el) => {
      if (el) {
        el.textContent = "";
        el.classList.add("hidden");
      }
    });
  }

  async function logout() {
    try {
      await fetch(`${API}/auth/logout`, { method: "POST", credentials: "include" });
    } catch {
      /* ignore */
    }
    try {
      localStorage.removeItem(LEGACY_STORAGE_KEY);
    } catch {
      /* ignore */
    }
    state.token = null;
    disconnectWs();
    resetPanelState();
    redirectToSiteLogin();
  }

  function roleAtLeast(role, minimum) {
    const order = { viewer: 0, agent: 1, owner: 2 };
    return (order[role] ?? 0) >= (order[minimum] ?? 0);
  }

  function formatTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    return d.toLocaleString("es-CO", { hour: "2-digit", minute: "2-digit", day: "2-digit", month: "short" });
  }

  function formatClock(iso) {
    if (!iso) return "";
    return new Date(iso).toLocaleTimeString("es-CO", { hour: "numeric", minute: "2-digit" });
  }

  function daysAgo(iso) {
    const d = new Date(iso);
    const today = new Date();
    const a = Date.UTC(d.getFullYear(), d.getMonth(), d.getDate());
    const b = Date.UTC(today.getFullYear(), today.getMonth(), today.getDate());
    return Math.round((b - a) / 86400000);
  }

  function capitalize(s) {
    return s ? s[0].toUpperCase() + s.slice(1) : s;
  }

  function dayLabel(iso) {
    const n = daysAgo(iso);
    const d = new Date(iso);
    if (n === 0) return "Hoy";
    if (n === 1) return "Ayer";
    if (n > 1 && n < 7) return capitalize(d.toLocaleDateString("es-CO", { weekday: "long" }));
    const sameYear = d.getFullYear() === new Date().getFullYear();
    return d.toLocaleDateString("es-CO", { day: "numeric", month: "long", ...(sameYear ? {} : { year: "numeric" }) });
  }

  function listTime(iso) {
    if (!iso) return "";
    const n = daysAgo(iso);
    if (n === 0) return formatClock(iso);
    if (n === 1) return "Ayer";
    if (n > 1 && n < 7) return capitalize(new Date(iso).toLocaleDateString("es-CO", { weekday: "short" }).replace(".", ""));
    return new Date(iso).toLocaleDateString("es-CO", { day: "2-digit", month: "2-digit", year: "2-digit" });
  }

  const AVATAR_HUES = [158, 200, 265, 330, 20, 42, 185, 290];
  function accountInitials(name) {
    const clean = String(name || "").replace(/[^\p{L}\p{N} ]/gu, "").trim();
    const parts = clean.split(/\s+/).filter(Boolean);
    if (!parts.length || /^\d/.test(clean)) return "O";
    // "Bajo el Cielo" → BE (salta artículos); un solo nombre → 1 letra.
    const skip = new Set(["el", "la", "los", "las", "de", "del", "y", "the"]);
    const main = parts.filter((w) => !skip.has(w.toLowerCase()));
    const use = main.length >= 2 ? main : parts;
    return (use[0][0] + (use[1]?.[0] || "")).toUpperCase();
  }
  function avatarHtml(name, cls = "avatar") {
    const clean = String(name || "").replace(/[^\p{L}\p{N} ]/gu, "").trim();
    const initials = clean ? accountInitials(clean) : "";
    let h = 0;
    for (const ch of clean) h = (h * 31 + ch.codePointAt(0)) >>> 0;
    const hue = AVATAR_HUES[h % AVATAR_HUES.length];
    const content = initials ||
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 12a4.5 4.5 0 1 0 0-9 4.5 4.5 0 0 0 0 9zm0 2c-4.4 0-8 2.2-8 5v1h16v-1c0-2.8-3.6-5-8-5z"/></svg>';
    return `<span class="${cls}" style="--av-h:${hue}" aria-hidden="true">${content}</span>`;
  }

  function updateWaBadge(status) {
    state.wa.status = status || state.wa.status;
    if (state.wa.status === "connected" && state.wa.phone_number) {
      waStatus.textContent = `WA: ${state.wa.phone_number}`;
    } else if (state.wa.status === "connecting") {
      waStatus.textContent = useOfficialConnect() ? "WA: Conectando" : "WA: Escanea el QR";
    } else {
      waStatus.textContent = "Desconectado";
    }
    waStatus.className = "badge " + (state.wa.status === "connected" ? "wa-connected" : "wa-disconnected");
    renderWaUi();
  }

  function qrSrc(base64) {
    if (!base64) return "";
    if (base64.startsWith("data:")) return base64;
    return `data:image/png;base64,${base64}`;
  }

  let waPollTimer = null;
  let syncPollTimer = null;
  let waHeartbeatTimer = null;
  let livePollTimer = null;
  let convPollTimer = null;
  let syncHealthTimer = null;

  function updateSyncStatus(parts) {
    const el = $("sync-status");
    if (!el) return;
    const ws = state.ws && state.ws.readyState === WebSocket.OPEN ? "WS✓" : "WS✗";
    const pull = parts.pull || state._lastPull || "—";
    const wh = parts.webhook || state._lastWebhook || "—";
    el.textContent = `Sync: ${ws} · Pull ${pull} · WH ${wh}`;
    el.classList.remove("ok", "warn", "err");
    if (String(pull).startsWith("ERR") || String(wh).includes("nunca")) {
      el.classList.add("err");
    } else if (String(pull).includes("+") || ws === "WS✓") {
      el.classList.add("ok");
    } else {
      el.classList.add("warn");
    }
  }

  function stopLivePoll() {
    if (livePollTimer) {
      clearInterval(livePollTimer);
      livePollTimer = null;
    }
    if (convPollTimer) {
      clearInterval(convPollTimer);
      convPollTimer = null;
    }
    if (syncHealthTimer) {
      clearInterval(syncHealthTimer);
      syncHealthTimer = null;
    }
  }

  let pullInFlight = false;
  let lastPullAt = 0;
  // Con el websocket abierto los mensajes llegan solos: el pull es solo un repaso, no cada 4 s.
  const PULL_LIVE_MIN_GAP_MS = 15000;

  async function pullActiveChat() {
    if (!state.activeId || state.wa.status !== "connected" || pullInFlight) return;
    // Pestaña en segundo plano: no gastamos servidor; al volver se pone al día.
    if (document.hidden) return;
    const wsLive = state.ws && state.ws.readyState === WebSocket.OPEN;
    if (wsLive && Date.now() - lastPullAt < PULL_LIVE_MIN_GAP_MS) return;
    lastPullAt = Date.now();
    const chatId = state.activeId;
    pullInFlight = true;
    try {
      const data = await api(`/conversations/${chatId}/sync-live`, { method: "POST" }, 12000);
      if (state.activeId !== chatId) return;

      const pullLabel = data.imported > 0 ? `+${data.imported}` : "ok";
      state._lastPull = pullLabel;
      updateSyncStatus({ pull: pullLabel });

      if (data.conversation) upsertConversation(data.conversation);

      const msgs = dedupeMessages(data.messages || []);
      const sig = msgs.map((m) => m.id || `${m.body}|${m.created_at}`).join("\n");
      if (sig !== state._messagesSig) {
        state._messagesSig = sig;
        state.messages = msgs;
        renderMessages();
      }
    } catch (err) {
      if (state.activeId !== chatId) return;
      // Si la conversación ya no existe, limpiar selección y recargar lista
      if (err.status === 404) {
        state.activeId = null;
        fetchConversations().then((rows) => {
          if (rows.length) { setConversations(rows); renderConversationList(); }
        }).catch(() => {});
        return;
      }
      state._lastPull = `ERR`;
      updateSyncStatus({ pull: `ERR` });
      devWarn("sync-live:", err.message);
      try {
        const msgs = dedupeMessages(await api(`/conversations/${chatId}/messages`, {}, 8000));
        if (state.activeId !== chatId) return;
        const sig = msgs.map((m) => m.id || `${m.body}|${m.created_at}`).join("\n");
        if (sig !== state._messagesSig) {
          state._messagesSig = sig;
          state.messages = msgs;
          renderMessages();
        }
        state._lastPull = "bd";
        updateSyncStatus({ pull: "bd" });
      } catch (fallbackErr) {
        if (fallbackErr.status === 404) {
          state.activeId = null;
          fetchConversations().then((rows) => {
            if (rows.length) { setConversations(rows); renderConversationList(); }
          }).catch(() => {});
          return;
        }
        devWarn("messages fallback:", fallbackErr.message);
      }
    } finally {
      pullInFlight = false;
    }
  }

  async function refreshSyncHealth() {
    if (!state.user || state.wa.status !== "connected") return;
    try {
      const report = await api("/whatsapp/debug/sync", {}, 12000);
      const lastWh = report.webhook?.last_received_at;
      state._lastWebhook = lastWh
        ? new Date(lastWh).toLocaleTimeString("es-CO", { hour: "2-digit", minute: "2-digit" })
        : report.webhook?.live_pull_alive
          ? "pull●"
          : "nunca";
      if (report.webhook?.url_mismatch) state._lastWebhook = "URL mal";
      updateSyncStatus({ webhook: state._lastWebhook });
      if (report.errors?.length) devWarn("sync debug:", report.errors);
    } catch (err) {
      devWarn("sync health:", err.message);
    }
  }

  function startLivePoll() {
    stopLivePoll();
    updateSyncStatus({});
    refreshSyncHealth();
    livePollTimer = setInterval(() => {
      if (!state.user || state.wa.status !== "connected") {
        stopLivePoll();
        return;
      }
      pullActiveChat();
    }, 4000);
    convPollTimer = setInterval(async () => {
      if (!state.user || state.wa.status !== "connected" || document.hidden) return;
      // Con el websocket abierto los cambios llegan solos: la lista completa es solo un repaso.
      const live = state.ws && state.ws.readyState === WebSocket.OPEN;
      if (live && Date.now() - (state.convFetchedAt || 0) < CONV_FULL_REFRESH_LIVE_MS) return;
      try {
        const rows = await fetchConversations();
        if (rows.length) {
          setConversations(rows);
          renderConversationList();
        }
      } catch {
        /* ignore */
      }
    }, 8000);
    syncHealthTimer = setInterval(() => {
      if (!document.hidden) refreshSyncHealth();
    }, 60000);
  }

  function stopWaPoll() {
    if (waPollTimer) {
      clearInterval(waPollTimer);
      waPollTimer = null;
    }
  }

  function stopWaHeartbeat() {
    if (waHeartbeatTimer) {
      clearInterval(waHeartbeatTimer);
      waHeartbeatTimer = null;
    }
  }

  async function refreshWaStatus() {
    if (!state.user) return;
    try {
      const wa = await api("/whatsapp/status", {}, 8000);
      applyWaSession(wa);
    } catch {
      /* ignore */
    }
  }

  function startWaHeartbeat() {
    stopWaHeartbeat();
    waHeartbeatTimer = setInterval(() => {
      if (!document.hidden) refreshWaStatus();
    }, 30000);
  }

  function startWaPoll() {
    stopWaPoll();
    waPollTimer = setInterval(async () => {
      if (state.wa.status !== "connecting") {
        stopWaPoll();
        return;
      }
      try {
        const wa = await api("/whatsapp/status", {}, 8000);
        applyWaSession(wa);
      } catch {
        /* ignore */
      }
    }, 3000);
  }

  function stopSyncPoll() {
    if (syncPollTimer) {
      clearInterval(syncPollTimer);
      syncPollTimer = null;
    }
  }

  function startSyncPoll() {
    stopSyncPoll();
    syncPollTimer = setInterval(() => {
      if (!state.syncInProgress) {
        stopSyncPoll();
        return;
      }
      fetchConversations()
        .then((rows) => {
          if (rows.length) {
            setConversations(rows);
            renderConversationList();
          }
        })
        .catch(() => {});
    }, 2000);
  }

  function startSyncWatchdog() {
    clearTimeout(state.syncWatchdog);
    state.syncWatchdog = setTimeout(() => {
      if (!state.syncInProgress) return;
      state.syncInProgress = false;
      stopSyncPoll();
      fetchConversations()
        .then((rows) => {
          setConversations(rows);
          renderConversationList();
        })
        .catch(() => renderConversationList());
    }, 120000);
  }

  function clearSyncWatchdog() {
    clearTimeout(state.syncWatchdog);
    state.syncWatchdog = null;
    stopSyncPoll();
  }

  function showSyncingList() {
    state.syncInProgress = true;
    startSyncWatchdog();
    startSyncPoll();
    renderConversationList();
  }

  async function triggerAutoSync() {
    if (state.autoSyncRequested || state.wa.status !== "connected") return;
    state.autoSyncRequested = true;
    showSyncingList();
    try {
      await api("/whatsapp/sync", { method: "POST" }, 15000);
    } catch (err) {
      if (!String(err.message).includes("409")) {
        devWarn("Auto-sync:", err.message);
      }
    }
  }

  function applyWaSession(wa) {
    if (!wa) return;
    const prevStatus = state.wa.status || "disconnected";
    const prevPhone = state.wa.phone_number;
    const status = wa.status || "disconnected";
    const nextPhone = status === "connected" ? (wa.phone_number ?? null) : null;
    const phoneChanged =
      status === "connected" &&
      prevStatus === "connected" &&
      prevPhone &&
      nextPhone &&
      prevPhone !== nextPhone;
    state.wa = {
      status,
      provider: wa.provider ?? state.wa.provider ?? null,
      qr_base64: wa.qr_base64 ?? null,
      pairing_code: wa.pairing_code ?? null,
      link_error: wa.link_error ?? null,
      phone_number: nextPhone,
      phone_lock: wa.phone_lock ?? state.wa.phone_lock ?? null,
      chatwoot_inbox_url: wa.chatwoot_inbox_url ?? null,
      last_connected_at: wa.last_connected_at ?? state.wa.last_connected_at ?? null,
      official_migration: wa.official_migration ?? state.wa.official_migration ?? false,
      legacy_qr_allowed: wa.legacy_qr_allowed ?? state.wa.legacy_qr_allowed ?? false,
    };
    updateWaBadge(state.wa.status);
    if (status === "disconnected" && !waConnectInFlight && !$("qr-modal").classList.contains("hidden")) {
      if (state.wa.link_error === "wrong_number") showQrError(WA_WRONG_NUMBER_MSG);
      else if (state.wa.link_error === "rejected") showQrError(WA_LINK_REJECTED_MSG);
      else if (prevStatus === "connecting") showQrError("La vinculación se cerró antes de terminar. Intenta de nuevo.");
    }
    sendForm.classList.toggle("disabled", !state.canWrite || state.wa.status !== "connected");
    messageInput.disabled = !state.canWrite || state.wa.status !== "connected";
    if (state.wa.status === "connecting") {
      if (waLink.mode === "code") {
        if (state.wa.pairing_code && !waConnectInFlight && !waLink.editingPhone) {
          showPairCode(state.wa.pairing_code);
        }
      } else if (state.wa.qr_base64) {
        showQrImage(state.wa.qr_base64);
      }
    }
    if (state.wa.status === "connected") {
      hideQrModal();
      stopWaPoll();
      startLivePoll();
      if (nextPhone !== prevPhone) {
        checkAlertRecipients();
        if (state.canManageGlobal) refreshReadinessSoon();
      }
      if (phoneChanged) {
        prepareForNewDevice();
        state.autoSyncRequested = true;
        fetchConversations()
          .then((rows) => {
            setConversations(rows);
            renderConversationList();
          })
          .catch(() => {});
      } else if (prevStatus !== "connected") {
        state.autoSyncRequested = true;
        fetchConversations()
          .then((rows) => {
            setConversations(rows);
            renderConversationList();
          })
          .catch(() => {});
      } else if (!state.syncInProgress) {
        fetchConversations()
          .then((rows) => {
            setConversations(rows);
            renderConversationList();
          })
          .catch(() => {});
      }
    } else if (state.wa.status === "connecting") {
      startWaPoll();
    } else {
      hideQrModal();
      stopWaPoll();
      stopLivePoll();
      state.syncInProgress = false;
      state.autoSyncRequested = false;
      renderConversationList();
    }
    renderOnboarding();
  }

  function applyUserFromMe(me) {
    if (!me) return;
    state.user = me;
    state.canWrite = roleAtLeast(me.role, "agent");
    state.canManageGlobal = me.role === "owner";
    // Solo el dueño vincula WhatsApp: un asesor no debe escanear el QR con su celular personal.
    state.canConnectWa = me.role === "owner";
    const userLabel = $("user-label");
    const roleName = { owner: "Dueño", admin: "Administrador", agent: "Asesor", viewer: "Solo lectura" }[me.role] || me.role;
    const displayName = (me.full_name || "").trim() || (me.email || "").split("@")[0] || "Cuenta";
    if (userLabel) userLabel.textContent = `${displayName} · ${roleName}`;
    const avatar = $("topbar-avatar");
    if (avatar) {
      // Iniciales del usuario/negocio — la "O" del HTML es solo placeholder de Omitel al cargar.
      const biz = (state.tenant?.business_name || $("business-name")?.textContent || "").trim();
      const bizOk = biz && biz !== "—";
      const seed = (me.full_name || "").trim() || (bizOk ? biz : "") || (me.email || "").split("@")[0] || "O";
      avatar.textContent = accountInitials(seed);
    }
    const aiGlobal = $("toggle-ai-global");
    if (aiGlobal) aiGlobal.disabled = !state.canManageGlobal;
  }

  function renderWaUi() {
    const connected = state.wa.status === "connected";
    const needsConnect = !connected;
    const canLink = !!state.canConnectWa;
    const lock = state.wa.phone_lock || "";
    const lockHint = lock
      ? ` Solo con el número de la empresa <strong>${escapeHtml(lock)}</strong> — nunca el celular personal de un asesor.`
      : " Solo el dueño de la cuenta puede vincular; usa el WhatsApp del negocio, no el personal.";

    // Asesores no ven el flujo de vinculación (evita el cruce de celulares).
    $("wa-setup")?.classList.toggle("hidden", !needsConnect || !canLink);
    if (connected) $("wa-setup-error")?.classList.add("hidden");
    if (connected && currentTourStep()?.key === "wa") tourGo(tour.index + 1);
    const dropped = needsConnect && state.conversations.length > 0;
    waStatus.classList.toggle("wa-dropped", dropped);
    // Caído con chats: la franja de arriba y la tarjeta del centro ya llevan el botón para reconectar.
    const officialOnly = useOfficialConnect();
    const canMigrate = officialConnectReady() && legacyQrAllowed() && canLink;
    $("wa-connect-btn")?.classList.toggle("hidden", !needsConnect || dropped || !canLink || officialOnly);
    $("wa-setup")?.classList.toggle("is-dropped", dropped);
    const setupTitle = $("wa-setup-title");
    if (setupTitle) {
      const onPhone = preferredWaMode() === "code";
      setupTitle.textContent = dropped ? "WhatsApp se desconectó" : "Conecta tu WhatsApp";
      $("wa-setup-text").innerHTML = officialOnly
        ? "Conéctalo con WhatsApp Business, en la ventana de Meta. Ahí aceptas los términos de WhatsApp. Meta factura a tu negocio los mensajes que correspondan. Omitel cobra solo el software." +
          lockHint
        : dropped
        ? "Estamos intentando reconectar solos y tus chats se conservan. Si en un par de minutos no vuelve, vincúlalo otra vez." +
          lockHint
        : onPhone
          ? "Conéctalo desde este mismo celular con un código." + lockHint
          : "Escanea el código QR con el celular del negocio." + lockHint;
      $("wa-setup-btn").classList.toggle("hidden", officialOnly);
      $("wa-setup-alt-btn").classList.toggle("hidden", officialOnly);
      const migrateBtn = $("wa-migrate-official-btn");
      migrateBtn?.classList.toggle("hidden", !canMigrate || !needsConnect);
      if (canMigrate && !dropped) {
        $("wa-setup-text").innerHTML =
          (onPhone
            ? "Conéctalo desde este mismo celular con un código, o pásalo a WhatsApp oficial."
            : "Escanea el código QR, o pasa este mismo número a WhatsApp oficial.") +
          " WhatsApp Business sigue en el celular y los chats se conservan." +
          lockHint;
      }
      $("wa-setup-btn").textContent = onPhone ? "Conectar con código" : "Mostrar código QR";
      $("wa-setup-alt-btn").textContent = onPhone
        ? "Prefiero escanear un código QR"
        : "¿Solo tienes este celular? Conéctate con un código";
    }
    renderSetupGuide();
    if (connected && !diag.wasConnected) {
      diag.polls = 0;
      loadDiagnostic();
    }
    diag.wasConnected = connected;
    $("wa-migrate-menu-btn")?.classList.toggle("hidden", !canMigrate);
    $("wa-disconnect-btn")?.classList.toggle("hidden", !connected || !state.canManageGlobal);
    $("wa-unlink-ready-btn")?.classList.toggle("hidden", !connected || !state.canManageGlobal);
    $("wa-reset-chats-btn")?.classList.toggle("hidden", !connected || !state.canConnectWa);
    updateMetaSetupUI(needsConnect && canLink);
    updateMetaTemplateUI();
    const cwLink = $("wa-chatwoot-link");
    if (cwLink) {
      const showCw = connected && !!state.wa.chatwoot_inbox_url;
      cwLink.classList.toggle("hidden", !showCw);
      if (showCw) cwLink.href = state.wa.chatwoot_inbox_url;
    }
  }

  function planAllowsOfficialWhatsapp() {
    const features = state.subscription?.plan?.features;
    return !!(features && features.official_whatsapp_api);
  }

  function officialConnectReady() {
    return !!(embeddedConfig && embeddedConfig.enabled && embeddedConfig.allowed);
  }

  // El QR sigue solo en las cuentas que el servidor autoriza. Las nuevas usan WhatsApp Business.
  function legacyQrAllowed() {
    if (state.wa?.provider === "meta" && state.wa?.status === "connected") return false;
    if (!officialConnectReady()) return true;
    if (state.wa?.legacy_qr_allowed == null) return true;
    return !!state.wa.legacy_qr_allowed;
  }

  function useOfficialConnect() {
    return officialConnectReady() && !legacyQrAllowed();
  }

  // Plantillas de Meta: el dueño crea una plantilla desde el panel (permiso whatsapp_business_management).
  function updateMetaTemplateUI() {
    const show = state.wa.status === "connected" && state.wa.provider === "meta" && !!state.canConnectWa;
    $("wa-meta-template-btn")?.classList.toggle("hidden", !show);
  }

  async function submitMetaTemplate(e) {
    e.preventDefault();
    const err = $("mt-error");
    const result = $("mt-result");
    const submit = $("mt-submit");
    const body = {
      name: ($("mt-name")?.value || "").trim(),
      category: $("mt-category")?.value || "UTILITY",
      language: $("mt-language")?.value || "es",
      body_text: ($("mt-body")?.value || "").trim(),
    };
    if (err) err.classList.add("hidden");
    if (result) result.textContent = "";
    if (submit) submit.disabled = true;
    try {
      const tpl = await api("/whatsapp/meta/templates", { method: "POST", body: JSON.stringify(body) }, 60000);
      if (result) {
        result.textContent = `Plantilla enviada a Meta · ${tpl.name} · id ${tpl.id} · estado ${tpl.status}`;
      }
      toast("Plantilla enviada a Meta para revisión");
    } catch (ex) {
      if (err) {
        err.textContent = ex?.message || "No se pudo crear la plantilla";
        err.classList.remove("hidden");
      }
    } finally {
      if (submit) submit.disabled = false;
    }
  }

  function updateMetaSetupUI(showSlot) {
    const box = $("wa-meta-setup");
    if (!box) return;
    const official = showSlot && officialConnectReady();
    const manual = false;
    box.classList.toggle("hidden", !(official || manual));
    $("wa-meta-manual")?.classList.toggle("hidden", official || !manual);
    $("wa-meta-setup-label")?.classList.toggle("hidden", official);
    const embeddedBtn = $("wa-embedded-btn");
    const embeddedHint = $("wa-embedded-hint");
    embeddedBtn?.classList.toggle("hidden", !official);
    embeddedHint?.classList.toggle("hidden", !official);
    if (embeddedBtn && official && legacyQrAllowed()) embeddedBtn.classList.remove("primary");
    if (embeddedBtn && official && !legacyQrAllowed()) embeddedBtn.classList.add("primary");
  }

  async function connectMetaOfficial() {
    const phoneId = ($("wa-meta-phone-id")?.value || "").trim();
    const waba = ($("wa-meta-waba")?.value || "").trim();
    const token = ($("wa-meta-token")?.value || "").trim();
    const err = $("wa-setup-error");
    if (!phoneId || !token) {
      if (err) {
        err.textContent = "Faltan phone number ID o access token.";
        err.classList.remove("hidden");
      }
      return;
    }
    const btn = $("wa-meta-connect-btn");
    if (btn) btn.disabled = true;
    try {
      const body = {
        phone_number_id: phoneId,
        access_token: token,
      };
      if (waba) body.waba_id = waba;
      const wa = await api("/whatsapp/meta/connect", { method: "POST", body: JSON.stringify(body) }, 60000);
      state.wa = { ...state.wa, ...wa };
      if ($("wa-meta-token")) $("wa-meta-token").value = "";
      if (err) err.classList.add("hidden");
      renderWaStatus();
      toast("WhatsApp oficial (Meta) conectado");
    } catch (e) {
      if (err) {
        err.textContent = e?.message || "No se pudo conectar Meta";
        err.classList.remove("hidden");
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // Embedded Signup (Tech Provider): el cliente conecta desde el panel sin tokens ni IDs.
  let embeddedConfig = null;
  let embeddedSession = null; // { phone_number_id, waba_id } desde el evento de Meta
  let embeddedSignupAttempt = 0;
  let embeddedLoginCancel = null;

  function setEmbeddedButtonDisabled(disabled) {
    const btn = $("wa-embedded-btn");
    if (btn) btn.disabled = !!disabled;
  }

  function abandonEmbeddedLogin() {
    const cancel = embeddedLoginCancel;
    embeddedLoginCancel = null;
    cancel?.();
  }

  function loadFacebookSdk(appId, version) {
    return new Promise((resolve, reject) => {
      if (window.FB) return resolve(window.FB);
      window.fbAsyncInit = () => {
        window.FB.init({ appId, autoLogAppEvents: true, xfbml: false, version });
        resolve(window.FB);
      };
      const s = document.createElement("script");
      s.async = true;
      s.defer = true;
      s.crossOrigin = "anonymous";
      s.src = "https://connect.facebook.net/es_LA/sdk.js";
      s.onerror = () => reject(new Error("No se pudo cargar el SDK de Meta"));
      document.head.appendChild(s);
    });
  }

  function listenEmbeddedSessionEvents() {
    window.addEventListener("message", (event) => {
      let host = "";
      try { host = new URL(event.origin).hostname; } catch { return; }
      if (!/(^|\.)facebook\.com$/.test(host)) return;
      let data = event.data;
      if (typeof data === "string") {
        try { data = JSON.parse(data); } catch { return; }
      }
      if (!data || data.type !== "WA_EMBEDDED_SIGNUP") return;
      const finished = data.event === "FINISH" || data.event === "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING";
      if (finished && data.data) {
        const accounts = Array.isArray(data.data.messaging_account_ids) ? data.data.messaging_account_ids : [];
        embeddedSession = {
          phone_number_id: data.data.phone_number_id || "",
          waba_id: data.data.waba_id || accounts[0] || "",
          coexistence:
            data.event === "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING" || data.data.is_on_biz_app === true,
        };
      }
    });
  }

  async function initEmbeddedSignup() {
    const btn = $("wa-embedded-btn");
    const hint = $("wa-embedded-hint");
    if (!btn) return;
    try {
      embeddedConfig = await api("/whatsapp/meta/embedded/config", { method: "GET" });
    } catch {
      embeddedConfig = { enabled: false };
    }
    const show = officialConnectReady();
    btn.classList.toggle("hidden", !show);
    hint?.classList.toggle("hidden", !show);
    if (show) listenEmbeddedSessionEvents();
    renderWaUi();
  }

  function waitForEmbeddedLogin(FB, extras, attempt) {
    return new Promise((resolve, reject) => {
      let settled = false;
      let leftPanel = false;
      let popup = null;
      let closeHandled = false;
      let returnTimer = 0;
      let closePoll = 0;
      let blockedTimer = 0;
      const originalOpen = window.open;

      const cleanup = () => {
        window.clearTimeout(returnTimer);
        window.clearTimeout(blockedTimer);
        window.clearInterval(closePoll);
        window.removeEventListener("focus", onReturn);
        window.removeEventListener("blur", onLeave);
        document.removeEventListener("visibilitychange", onVisibility);
        if (window.open !== originalOpen) window.open = originalOpen;
        if (embeddedLoginCancel === cancelWait) embeddedLoginCancel = null;
      };

      const settle = (fn, value) => {
        if (settled || attempt !== embeddedSignupAttempt) return;
        settled = true;
        cleanup();
        fn(value);
      };

      const cancelWait = () => {
        settle(reject, Object.assign(new Error("abandoned"), { silent: true }));
      };
      embeddedLoginCancel = cancelWait;

      const releaseButton = () => {
        if (attempt === embeddedSignupAttempt) setEmbeddedButtonDisabled(false);
      };

      const finishIfClosed = () => {
        if (settled || attempt !== embeddedSignupAttempt) return;
        releaseButton();
        if (closeHandled) return;
        closeHandled = true;
        // Meta a veces avisa el cierre un momento después. Si no llega código, liberamos la espera.
        returnTimer = window.setTimeout(() => {
          if (settled || attempt !== embeddedSignupAttempt) return;
          settle(reject, new Error("Cerraste la ventana de Meta. Puedes intentarlo de nuevo."));
        }, 1500);
      };

      const onLeave = () => {
        leftPanel = true;
      };

      const onReturn = () => {
        if (settled || attempt !== embeddedSignupAttempt) return;
        if (document.visibilityState && document.visibilityState !== "visible") return;
        if (!leftPanel && !(popup && popup.closed)) return;
        releaseButton();
        if (popup && !popup.closed) return;
        if (popup && popup.closed) finishIfClosed();
        else if (leftPanel) finishIfClosed();
      };

      const onVisibility = () => {
        if (document.visibilityState === "hidden") onLeave();
        else onReturn();
      };

      window.open = function (...args) {
        const opened = originalOpen.apply(this, args);
        if (opened) popup = opened;
        return opened;
      };

      window.addEventListener("blur", onLeave);
      window.addEventListener("focus", onReturn);
      document.addEventListener("visibilitychange", onVisibility);
      closePoll = window.setInterval(() => {
        try {
          if (popup && popup.closed) finishIfClosed();
        } catch {
          /* la ventana de Meta ya no se puede consultar */
        }
      }, 300);
      blockedTimer = window.setTimeout(() => {
        if (settled || leftPanel || popup) return;
        releaseButton();
        settle(reject, new Error("No se abrió la ventana de Meta. Intenta de nuevo."));
      }, 8000);

      FB.login(
        (response) => {
          const code = response?.authResponse?.code;
          if (code) settle(resolve, code);
          else settle(reject, new Error("Cancelaste la conexión con Meta"));
        },
        {
          config_id: embeddedConfig.config_id,
          response_type: "code",
          override_default_response_type: true,
          extras,
        }
      );
    });
  }

  async function connectEmbeddedSignup() {
    if (!officialConnectReady()) {
      return connectWhatsApp();
    }
    const err = $("wa-setup-error");
    if (!embeddedConfig?.enabled) return;
    abandonEmbeddedLogin();
    const attempt = ++embeddedSignupAttempt;
    setEmbeddedButtonDisabled(true);
    err?.classList.add("hidden");
    try {
      const FB = await loadFacebookSdk(embeddedConfig.app_id, embeddedConfig.graph_api_version || "v21.0");
      if (attempt !== embeddedSignupAttempt) return;
      embeddedSession = null;
      const extras = { setup: {}, version: "v5" };
      if (embeddedConfig.feature_type && embeddedConfig.feature_type !== "whatsapp_business_app_onboarding") {
        extras.featureType = embeddedConfig.feature_type;
      }
      const code = await waitForEmbeddedLogin(FB, extras, attempt);
      if (attempt !== embeddedSignupAttempt) return;
      setEmbeddedButtonDisabled(true);
      // El evento FINISH de Meta llega poco antes o después del callback; esperamos un poco.
      for (let i = 0; i < 20 && !embeddedSession; i++) {
        await new Promise((r) => setTimeout(r, 250));
      }
      if (!embeddedSession?.waba_id || (!embeddedSession.coexistence && !embeddedSession.phone_number_id)) {
        throw new Error("Meta no devolvió el número o la cuenta de WhatsApp. Intenta de nuevo.");
      }
      const wa = await api(
        "/whatsapp/meta/embedded/complete",
        { method: "POST", body: { code, ...embeddedSession } },
        90000
      );
      state.wa = { ...state.wa, ...wa };
      if (err) err.classList.add("hidden");
      renderWaStatus();
      toast("WhatsApp Business conectado");
    } catch (e) {
      if (e?.silent || attempt !== embeddedSignupAttempt) return;
      if (err) {
        err.textContent = e?.message || "No se pudo conectar con Meta";
        err.classList.remove("hidden");
      }
    } finally {
      if (attempt === embeddedSignupAttempt) setEmbeddedButtonDisabled(false);
    }
  }

  async function startOfficialMigration() {
    if (!state.canConnectWa) {
      alert("Solo el dueño de la cuenta puede pasar el WhatsApp a la API oficial.");
      return;
    }
    const ok = await askConfirm({
      title: "¿Pasar a WhatsApp oficial?",
      text: "Se desvincula el QR de Omitel. WhatsApp Business sigue en el celular, los chats del panel se conservan y después conectas el mismo número en la ventana de Meta.",
      confirmLabel: "Continuar",
    });
    if (!ok) return;
    const buttons = ["wa-migrate-official-btn", "wa-migrate-menu-btn"].map((id) => $(id)).filter(Boolean);
    buttons.forEach((btn) => {
      btn.disabled = true;
    });
    try {
      if (state.wa.status === "connected") {
        await api("/whatsapp/disconnect", { method: "POST" }, 45000);
      }
      const wa = await api("/whatsapp/migrate-official", { method: "POST" });
      state.wa = { ...state.wa, ...wa };
      renderWaStatus();
      toast("Listo. Ahora conecta el mismo número con WhatsApp Business.");
    } catch (err) {
      alert(err?.message || "No se pudo iniciar el paso a WhatsApp oficial.");
      await refreshWaStatus();
    } finally {
      buttons.forEach((btn) => {
        btn.disabled = false;
      });
    }
  }

  function preferredWaMode() {
    return window.matchMedia("(pointer: coarse) and (max-width: 820px)").matches ? "code" : "qr";
  }

  const PHONE_LAYOUT = "(max-width: 768px), (max-height: 520px) and (max-width: 1100px)";

  function isPhoneLayout() {
    return window.matchMedia(PHONE_LAYOUT).matches;
  }

  function formatPairCode(code) {
    const clean = String(code || "").replace(/[^a-z0-9]/gi, "").toUpperCase();
    return clean.length === 8 ? `${clean.slice(0, 4)}-${clean.slice(4)}` : clean;
  }

  function setWaLinkMode(mode) {
    waLink.mode = mode;
    const code = mode === "code";
    $("qr-hint").classList.toggle("hidden", code);
    $("qr-image").classList.add("hidden");
    $("pair-form").classList.add("hidden");
    $("pair-result").classList.add("hidden");
    $("qr-mode-switch").textContent = code
      ? "Prefiero escanear un código QR"
      : "¿Solo tienes este celular? Conéctate con un código";
  }

  function showQrModal() {
    setWaLinkMode("qr");
    $("qr-modal").classList.remove("hidden");
    $("qr-loading").classList.remove("hidden");
    $("qr-error").classList.add("hidden");
    $("qr-phone").classList.add("hidden");
  }

  function hideQrModal() {
    $("qr-modal").classList.add("hidden");
  }

  function showQrImage(base64) {
    $("qr-loading").classList.add("hidden");
    $("qr-error").classList.add("hidden");
    const img = $("qr-image");
    img.src = qrSrc(base64);
    img.classList.remove("hidden");
  }

  function showQrError(msg) {
    $("qr-loading").classList.add("hidden");
    $("qr-image").classList.add("hidden");
    $("pair-result").classList.add("hidden");
    if (waLink.mode === "code") {
      waLink.editingPhone = true;
      $("pair-form").classList.remove("hidden");
    }
    const err = $("qr-error");
    err.textContent = msg;
    err.classList.remove("hidden");
  }

  function showPairForm() {
    setWaLinkMode("code");
    waLink.editingPhone = true;
    $("qr-modal").classList.remove("hidden");
    $("qr-loading").classList.add("hidden");
    $("qr-error").classList.add("hidden");
    $("qr-phone").classList.add("hidden");
    $("pair-form").classList.remove("hidden");
    const input = $("pair-phone");
    if (!input.value) input.value = localStorage.getItem(PAIR_PHONE_KEY) || "";
    input.focus();
  }

  function showPairCode(code) {
    $("qr-loading").classList.add("hidden");
    $("qr-error").classList.add("hidden");
    $("pair-form").classList.add("hidden");
    const btn = $("pair-code");
    const next = formatPairCode(code);
    if (btn.textContent !== next) {
      btn.textContent = next;
      $("pair-copied").textContent = "Toca el código para copiarlo";
    }
    $("pair-result").classList.remove("hidden");
  }

  async function copyPairCode() {
    const code = $("pair-code").textContent.replace(/-/g, "");
    if (!code) return;
    try {
      await navigator.clipboard.writeText(code);
      $("pair-copied").textContent = "¡Copiado! Pégalo en WhatsApp";
    } catch {
      $("pair-copied").textContent = "Escríbelo tal cual en WhatsApp";
    }
  }

  function connectWhatsApp(mode = preferredWaMode()) {
    if (useOfficialConnect()) {
      connectEmbeddedSignup();
      return Promise.resolve();
    }
    if (!state.canConnectWa) {
      alert("Solo el dueño de la cuenta puede vincular WhatsApp, y debe usar el número de la empresa.");
      return Promise.resolve();
    }
    if (waConnectInFlight) {
      $("qr-modal").classList.remove("hidden");
      return waConnectInFlight;
    }
    if (mode === "code") {
      showPairForm();
      return Promise.resolve();
    }
    waConnectInFlight = requestWhatsAppQr().finally(() => {
      waConnectInFlight = null;
    });
    return waConnectInFlight;
  }

  function requestPairCode(phone) {
    if (waConnectInFlight) return waConnectInFlight;
    waConnectInFlight = (async () => {
      setWaLinkMode("code");
      waLink.editingPhone = false;
      $("qr-error").classList.add("hidden");
      $("qr-loading").textContent = "Pidiendo el código a WhatsApp… puede tardar hasta 30 segundos";
      $("qr-loading").classList.remove("hidden");
      $("wa-setup-error").classList.add("hidden");
      try {
        const wa = await api(
          "/whatsapp/connect",
          { method: "POST", body: JSON.stringify({ phone }) },
          90000
        );
        localStorage.setItem(PAIR_PHONE_KEY, phone);
        applyWaSession(wa);
        if (wa.pairing_code) showPairCode(wa.pairing_code);
        else if (wa.status !== "connected") showQrError("WhatsApp no entregó el código. Intenta de nuevo en unos segundos.");
      } catch (err) {
        showQrError(humanizeWaError(err.message || "No pudimos pedir el código"));
      }
    })().finally(() => {
      waConnectInFlight = null;
    });
    return waConnectInFlight;
  }

  async function requestWhatsAppQr() {
    if (!state.user) {
      const check = await probeSession(5000);
      if (check.user) {
        state.user = check.user;
        applyUserFromMe(check.user);
      }
    }
    showQrModal();
    $("qr-loading").textContent = "Generando QR… puede tardar hasta 30 segundos";
    $("wa-setup-error").classList.add("hidden");
    if (!state.user) {
      showQrError("No hay sesión activa. Entra desde omitel y vuelve al panel.");
      return;
    }
    try {
      const ctrl = new AbortController();
      const t = setTimeout(() => ctrl.abort(), 4000);
      const health = await fetch(`${API}/auth/providers`, {
        credentials: "include",
        signal: ctrl.signal,
      });
      clearTimeout(t);
      if (!health.ok) throw new Error("Backend no responde");
    } catch (err) {
      const msg = humanizeWaError(
        err.message || "No pudimos contactar el servidor. Intenta de nuevo en unos segundos."
      );
      showQrError(msg);
      $("wa-setup-error").textContent = msg;
      $("wa-setup-error").classList.remove("hidden");
      return;
    }
    try {
      const wa = await api("/whatsapp/connect", { method: "POST" }, 90000);
      applyWaSession(wa);
      if (wa.qr_base64) showQrImage(wa.qr_base64);
      else showQrError("No se recibió el código QR. Intenta de nuevo en unos segundos.");
    } catch (err) {
      const msg = humanizeWaError(err.message || "Error al conectar WhatsApp");
      showQrError(msg);
      $("wa-setup-error").textContent = msg;
      $("wa-setup-error").classList.remove("hidden");
    }
  }

  function setWsBadge(online) {
    wsStatus.textContent = online ? "Tiempo real" : "Sin tiempo real";
    wsStatus.className = "badge " + (online ? "online" : "offline");
  }

  function convTitle(c) {
    const name = String(c.contact_name || "").trim();
    const phone = String(c.contact_phone || "").trim();
    const digits = name.replace(/\D/g, "");
    const looksLikePhone = digits.length >= 10 && digits.length <= 13 && /^\+?\d/.test(name);
    if (name && name !== phone && !looksLikePhone) return name;
    return c.display_name || c.contact_name || c.display_phone || c.contact_phone || "Contacto";
  }

  function applyChatContactPhone(conv) {
    const phoneEl = $("chat-phone");
    if (!phoneEl) return;
    phoneEl.textContent = convDisplayPhone(conv);
    phoneEl.title = "";
  }

  function refreshActiveChatHeader(conv) {
    if (!conv || conv.id !== state.activeId) return;
    $("chat-title").textContent = convTitle(conv);
    $("chat-avatar").outerHTML = avatarHtml(convTitle(conv), "avatar chat-avatar").replace("<span ", '<span id="chat-avatar" ');
    applyChatContactPhone(conv);
    applyChatAdOrigin(conv);
    syncChatToggles(conv);
    syncAssigneeUI(conv);
  }

  function applyChatAdOrigin(conv) {
    const el = $("chat-ad-origin");
    if (!el) return;
    if (!conv?.from_ad) {
      el.textContent = "";
      el.classList.add("hidden");
      return;
    }
    el.textContent = adCategoryLabel(conv);
    el.classList.remove("hidden");
  }

  function assigneeFirstName(name) {
    return String(name || "").trim().split(/\s+/)[0] || "";
  }

  function assigneeChipHtml(name, color) {
    const label = assigneeFirstName(name);
    if (!label) return "";
    const bg = color || "#6d7080";
    return `<span class="assignee-chip" style="--assignee-color:${escapeHtml(bg)}">${escapeHtml(label)}</span>`;
  }

  async function loadTeamUsers() {
    try {
      const rows = await api("/users");
      state.teamUsers = (rows || []).filter((u) => u.is_active);
    } catch {
      state.teamUsers = [];
    }
  }

  function syncAssigneeUI(conv) {
    const wrap = $("chat-assignee");
    const chip = $("chat-assignee-chip");
    const claimBtn = $("chat-claim-btn");
    const pick = $("chat-assignee-pick");
    const select = $("chat-assignee-select");
    if (!wrap || !chip || !claimBtn || !pick || !select) return;
    // Solo Costuras (u otro negocio con feature): resto = 1 dueño, sin marca de asesoras.
    if (!state.chatAssignees) {
      wrap.classList.add("hidden");
      return;
    }
    if (!conv) {
      wrap.classList.add("hidden");
      return;
    }
    wrap.classList.remove("hidden");
    const assignedId = conv.assigned_user_id || null;
    const name = conv.assignee_name || "";
    const color = conv.assignee_color || "";
    if (assignedId && name) {
      chip.className = "assignee-chip";
      chip.style.setProperty("--assignee-color", color || "#6d7080");
      chip.textContent = assigneeFirstName(name);
      chip.classList.remove("hidden");
    } else {
      chip.textContent = "Sin marcar";
      chip.className = "assignee-chip assignee-chip-empty";
      chip.style.removeProperty("--assignee-color");
      chip.classList.remove("hidden");
    }
    // Pegajoso: si ya hay marca, solo el chip. Libre: asesora «Es mío»; dueño elige Dayana/Milena.
    const isAgent = state.user?.role === "agent";
    const canClaimSelf = state.canWrite && !assignedId && isAgent;
    claimBtn.classList.toggle("hidden", !canClaimSelf);
    select.classList.add("hidden");
    select.innerHTML = "";
    if (state.canManageGlobal && !assignedId) {
      const agents = (state.teamUsers || []).filter((u) => u.role === "agent");
      pick.classList.toggle("hidden", !agents.length);
      pick.innerHTML = agents
        .map(
          (u) =>
            `<button type="button" class="assignee-pick-btn" data-user-id="${escapeHtml(u.id)}" style="--assignee-color:${escapeHtml(
              u.color || "#6d7080"
            )}">${escapeHtml(assigneeFirstName(u.full_name) || u.email)}</button>`
        )
        .join("");
    } else {
      pick.classList.add("hidden");
      pick.innerHTML = "";
    }
  }

  async function claimActiveChat() {
    if (!state.activeId || !state.user?.id || state.user.role !== "agent") return;
    await assignFreeChat(state.user.id);
  }

  async function assignFreeChat(userId) {
    if (!state.activeId || !userId) return;
    const current = state.conversations.find((c) => c.id === state.activeId);
    if (current?.assigned_user_id) {
      syncAssigneeUI(current);
      alert("Este chat ya está marcado y no se puede cambiar");
      return;
    }
    try {
      const updated = await api(`/conversations/${state.activeId}/assignee`, {
        method: "PATCH",
        body: JSON.stringify({ user_id: userId }),
      });
      upsertConversation(updated);
      if (updated.id === state.activeId) syncAssigneeUI(updated);
      renderConversationList();
    } catch (err) {
      alert(err.message || "No se pudo marcar el chat");
      const conv = state.conversations.find((c) => c.id === state.activeId);
      if (conv) syncAssigneeUI(conv);
    }
  }

  function convDisplayPhone(c) {
    if (c.display_phone) return c.display_phone;
    const phone = c.contact_phone || "";
    if (phone.startsWith("lid:")) {
      const tail = phone.slice(4);
      const ref = tail.length >= 5 ? tail.slice(-5) : tail;
      return ref ? `Sin número · ref ····${ref}` : "Sin número visible";
    }
    return phone;
  }

  function convSubtitle(c) {
    if (c.last_message_preview) return mediaPreview(c.last_message_preview);
    return c.display_phone || "";
  }

  function phoneTailDigits(phone) {
    const digits = String(phone || "").replace(/\D/g, "");
    if (!digits) return "";
    return digits.length >= 10 ? digits.slice(-10) : digits;
  }

  function convSamePerson(a, b) {
    if (!a || !b) return false;
    if (a.id === b.id) return true;
    const jidA = String(a.contact_jid || "");
    const jidB = String(b.contact_jid || "");
    if (jidA && jidB && jidA === jidB) return true;
    const tailA = phoneTailDigits(a.contact_phone);
    const tailB = phoneTailDigits(b.contact_phone);
    if (tailA && tailB && tailA === tailB) return true;
    return false;
  }

  function normalizeForSearch(str) {
    return String(str || "")
      .toLowerCase()
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "");
  }

  function matchesSearch(conv, query) {
    const hay = normalizeForSearch(`${conv.contact_name || ""} ${conv.contact_phone || ""} ${conv.display_phone || ""} ${conv.ad_headline || ""}`);
    const tokens = normalizeForSearch(query).split(/\s+/).filter(Boolean);
    if (!tokens.length) return true;
    const words = hay.split(/\s+/).filter(Boolean);
    return tokens.every((token) =>
      hay.includes(token) || words.some((w) => w.includes(token) || token.includes(w))
    );
  }

  function sortConversations(rows) {
    return [...(rows || [])].sort((a, b) => {
      const ta = a.last_message_at ? new Date(a.last_message_at).getTime() : 0;
      const tb = b.last_message_at ? new Date(b.last_message_at).getTime() : 0;
      return tb - ta;
    });
  }

  function recalculateInterestedCount(rows) {
    const list = rows || state.conversations;
    state.interestedCount = list.filter((c) => getConversationInterest(c) === "interested").length;
    state.paidCount = list.filter((c) => getConversationInterest(c) === "paid").length;
    if (rows) state.onboarding.totalChats = rows.length;
    updateInterestedBadge();
    updatePaidBadge();
  }

  function updateInterestedBadge() {
    const badge = $("interested-count-badge");
    if (!badge) return;
    const n = state.interestedCount || 0;
    badge.textContent = String(n);
    badge.classList.toggle("hidden", n < 1);
  }

  function updatePaidBadge() {
    const badge = $("paid-count-badge");
    if (!badge) return;
    const n = state.paidCount || 0;
    badge.textContent = String(n);
    badge.classList.toggle("hidden", n < 1);
  }

  function pulseInterestedTab() {
    const tab = $("tab-chats-interested");
    if (!tab) return;
    tab.classList.add("tab-pulse");
    setTimeout(() => tab.classList.remove("tab-pulse"), 2400);
  }

  function tourStorageKey() {
    return `omitel_tour_done:${state.tenant?.id || state.user?.tenant_id || ""}`;
  }

  function canSeeGuide() {
    return !!state.user && state.canManageGlobal && state.onboarding.alertCount !== null;
  }

  function setupIncomplete() {
    return !!setupSteps()?.some((s) => !s.done);
  }

  function renderOnboarding() {
    $("guide-btn")?.classList.toggle("hidden", !canSeeGuide());
    renderSetupGuide();
  }

  // —— Primeros pasos: lo que falta para que la IA venda, en orden y con un botón cada uno ——


  function setupSteps() {
    if (!state.user || !state.canManageGlobal || !state.aiProfile || state.onboarding.alertCount === null) return null;
    const onPhone = preferredWaMode() === "code";
    const readiness = state.aiProfile.readiness || { ready: true, total: 0, items: [] };
    const missing = readiness.items.filter((i) => !i.done);
    const started = missing.length < readiness.total;
    const tips = state.aiProfile.tips || [];
    return [
      {
        key: "wa",
        title: "Conecta tu WhatsApp",
        minutes: 1,
        text: useOfficialConnect()
          ? "Conectas WhatsApp Business en la ventana de Meta y aceptas sus términos."
          : onPhone
            ? "Desde este mismo celular, con un código. Tus chats siguen en tu WhatsApp."
            : "Escaneas un código con tu celular y listo. Tus chats siguen en tu WhatsApp.",
        done: state.wa.status === "connected",
        doneText: "WhatsApp conectado",
        cta: useOfficialConnect() ? "Conectar con WhatsApp Business" : onPhone ? "Conectar con código" : "Mostrar código QR",
        run: () => (useOfficialConnect() ? connectEmbeddedSignup() : connectWhatsApp()),
      },
      {
        key: "biz",
        title: "Cuéntale qué vendes",
        minutes: 3,
        text: started
          ? `Te falta: ${listEs(missing.map((i) => i.label.toLowerCase()))}.`
          : state.tenant?.ai_autostart_pending
            ? "Qué vendes, precios, cómo te pagan, envíos y horario. Al terminar, tu IA se enciende sola."
            : "Qué vendes, precios, cómo te pagan, envíos y horario. Así responde sin decir «te confirmo».",
        done: !!readiness.ready,
        doneText: state.tenant?.ai_global_enabled ? "Tu negocio quedó listo y tu IA está encendida" : "Tu negocio quedó listo",
        cta: started ? "Seguir" : "Empezar",
        run: () => goToReadinessField(missing[0]?.field || "biz-products"),
      },
      {
        key: "try",
        title: "Pruébala tú primero",
        minutes: 2,
        text: "Escríbele como si fueras un cliente. No se le envía nada a nadie.",
        done: !tips.some((t) => t.key === "try"),
        doneText: "Ya la probaste",
        cta: "Probar mi IA",
        run: () => goToReadinessField("try-ai-input"),
      },
    ];
  }

  function setupGuideActive(steps) {
    if (!steps || steps.every((s) => s.done)) return false;
    return !(state.wa.status !== "connected" && state.conversations.length > 0);
  }

  function announceSetupProgress(steps) {
    const doneKeys = steps.filter((s) => s.done).map((s) => s.key);
    const before = setupProgress.done;
    setupProgress.done = doneKeys;
    if (!before) return;
    const fresh = steps.find((s) => s.done && !before.includes(s.key));
    if (!fresh) return;
    const next = steps.find((s) => !s.done);
    if (next) {
      toast(`${fresh.doneText}. Sigue: «${next.title}».`, { duration: 6000 });
    } else {
      toast(
        state.tenant?.ai_global_enabled
          ? "¡Listo! Tu IA quedó lista para vender."
          : "¡Listo! Ya puedes encender tu IA arriba a la derecha.",
        { duration: 7000 }
      );
    }
  }

  function renderSetupGuide() {
    const guide = $("setup-guide");
    const waSetup = $("wa-setup");
    const list = $("setup-guide-steps");
    if (!guide || !waSetup) return;
    const steps = setupSteps();
    const active = setupGuideActive(steps);
    if (list.contains(waSetup)) guide.after(waSetup);
    guide.classList.toggle("hidden", !active);
    $("empty-ready")?.classList.toggle("hidden", active || state.wa.status !== "connected");
    if (steps) announceSetupProgress(steps);
    if (!active) {
      renderStatusStrip();
      return;
    }

    const doneCount = steps.filter((s) => s.done).length;
    const left = steps.length - doneCount;
    const current = steps.find((s) => !s.done);
    const first = firstName();
    const minutes = Math.max(1, Math.ceil(steps.filter((s) => !s.done).reduce((n, s) => n + s.minutes, 0)));
    $("setup-guide-hello").textContent = doneCount ? `Vas muy bien${first ? `, ${first}` : ""}` : `Hola${first ? `, ${first}` : ""}`;
    $("setup-guide-title").textContent = doneCount
      ? `Te ${left === 1 ? "falta 1 paso" : `faltan ${left} pasos`}`
      : `Tu IA lista en ${steps.length} pasos`;
    $("setup-guide-count").textContent = `${doneCount} de ${steps.length} listos · unos ${minutes} min`;
    $("setup-guide-bar").style.width = `${Math.max(4, Math.round((doneCount / steps.length) * 100))}%`;
    list.innerHTML = steps
      .map((s, i) => {
        const isCurrent = s === current;
        const cls = ["setup-step", s.done && "is-done", isCurrent && "is-current"].filter(Boolean).join(" ");
        return `<li class="${cls}" data-step="${s.key}">
          <span class="setup-step-mark" aria-hidden="true">${s.done ? CHECK_ICON : i + 1}</span>
          <div class="setup-step-body">
            <div class="setup-step-head">
              <strong>${escapeHtml(s.done ? s.doneText : s.title)}</strong>
              ${s.done ? '<span class="sr-only">(listo)</span>' : `<span class="setup-step-time">${s.minutes < 1 ? "30 seg" : `${s.minutes} min`}</span>`}
            </div>
            ${isCurrent ? `<p class="setup-step-text">${escapeHtml(s.text)}</p><div class="setup-step-action"></div>` : ""}
          </div>
          ${!s.done && !isCurrent ? `<button type="button" class="link-btn setup-step-go">${escapeHtml(s.cta)}</button>` : ""}
        </li>`;
      })
      .join("");
    const action = list.querySelector(".is-current .setup-step-action");
    if (current.key === "wa") {
      action.appendChild(waSetup);
    } else {
      action.innerHTML = `<button type="button" class="btn primary setup-step-cta">${escapeHtml(current.cta)}</button>`;
    }
    renderStatusStrip();
  }

  $("setup-guide-steps").addEventListener("click", (e) => {
    const btn = e.target.closest(".setup-step-cta, .setup-step-go");
    if (!btn) return;
    const key = btn.closest(".setup-step")?.dataset.step;
    setupSteps()?.find((s) => s.key === key)?.run();
  });

  // —— Por qué la IA no responde: siempre en palabras del negocio y con qué hacer ——

  const goToPlan = () => {
    location.href = siteUrl("/mi-plan");
  };
  function turnOnGlobalAi() {
    const input = $("toggle-ai-global");
    if (!input || input.checked) return;
    input.checked = true;
    input.dispatchEvent(new Event("change"));
  }

  function aiOffReason() {
    const sub = state.subscription;
    const ai = state.aiStatus;
    if (sub?.trial_expired || sub?.needs_payment || ai?.plan_required) {
      return {
        tone: "warn",
        icon: STRIP_ICONS.warn,
        title: sub?.needs_payment ? "Tu plan venció: la IA no está respondiendo" : "Tu prueba gratis terminó: la IA no está respondiendo",
        short: sub?.needs_payment ? "Plan vencido: la IA no responde." : "Prueba terminada: la IA no responde.",
        text: "Tus clientes no reciben respuesta automática hasta que actives tu plan.",
        action: { label: "Activar plan", run: goToPlan },
      };
    }
    if (ai && (ai.configured === false || ai.provider_ok === false)) {
      return {
        tone: "error",
        icon: STRIP_ICONS.warn,
        title: "La IA tiene una falla de nuestro lado",
        short: "Falla nuestra, no tuya: ya la revisamos.",
        text: ai.provider_error
          ? `El proveedor de IA falló: ${ai.provider_error}. Mientras tanto, responde tú desde aquí.`
          : "No es nada de tu configuración: ya lo estamos revisando. Mientras tanto, responde tú desde aquí.",
      };
    }
    if (ai?.credits?.exhausted) {
      return {
        tone: "warn",
        icon: STRIP_ICONS.warn,
        title: "IA en pausa segura: te quedaste sin respuestas",
        short: "Sin respuestas IA: panel humano activo.",
        text: "Tus asesores pueden responder normalmente desde el panel. Recarga un paquete para reactivar la IA al instante.",
        action: { label: "Recargar respuestas", run: () => { location.href = siteUrl("/mi-plan#recargas"); } },
      };
    }
    if (ai && !ai.daily_replies_unlimited && ai.daily_replies_remaining === 0) {
      return {
        tone: "warn",
        icon: STRIP_ICONS.warn,
        title: "La IA llegó al límite de respuestas de hoy",
        short: "Límite de hoy: mañana vuelve.",
        text: "Mañana vuelve a responder sola. Si te escriben mucho, mejora tu plan.",
        action: { label: "Ver planes", run: goToPlan },
      };
    }
    if (state.wa.status !== "connected" && state.conversations.length > 0) {
      return {
        tone: "danger",
        icon: STRIP_ICONS.wa,
        title: "WhatsApp desconectado",
        short: "WhatsApp desconectado.",
        text: "No llegan mensajes nuevos y la IA no puede responder. Tus chats están guardados.",
        action:
          state.canConnectWa && !$("wa-setup")?.getClientRects().length
            ? { label: "Reconectar", run: () => connectWhatsApp() }
            : null,
      };
    }
    if (state.tenant && !state.tenant.ai_global_enabled && state.canManageGlobal && state.aiProfile && !state.aiProfile.readiness?.ready) {
      return {
        tone: "pause",
        icon: STRIP_ICONS.pause,
        title: state.tenant.ai_autostart_pending ? "Tu IA se enciende sola al terminar" : "Tu IA está en pausa",
        text: state.tenant.ai_autostart_pending
          ? "Cuando le cuentes qué vendes, se enciende y empieza a responder. Mientras tanto contestas tú."
          : "Para encenderla, termina de contarle qué vendes. Mientras tanto contestas tú.",
        action: { label: "Completar", run: () => goToReadinessField(missingReadiness()[0]?.field || "biz-products") },
        readinessPause: true,
      };
    }
    if (state.tenant && !state.tenant.ai_global_enabled) {
      return {
        tone: "pause",
        icon: STRIP_ICONS.pause,
        title: waitingClients()
          ? `Tu IA está apagada · ${waitingClients()} ${waitingClients() === 1 ? "cliente espera" : "clientes esperan"} respuesta`
          : "Tu IA está apagada",
        text: state.canManageGlobal
          ? "No le responde a nadie: aquí contestas tú. Enciéndela y les responde sola."
          : "No le responde a nadie. El dueño de la cuenta la puede encender.",
        action: state.canManageGlobal ? { label: "Encender", run: turnOnGlobalAi } : null,
      };
    }
    return null;
  }

  function statusStripInfo() {
    if (state.aiNotice) {
      return {
        tone: state.aiNotice.isError ? "error" : "info",
        icon: STRIP_ICONS.warn,
        title: state.aiNotice.isError ? "La IA no pudo responder un mensaje" : "Aviso de tu IA",
        text: state.aiNotice.text,
      };
    }
    const guideOnScreen = $("setup-guide").getClientRects().length > 0;
    const steps = setupSteps();
    const setupPending = !!steps && !steps.every((s) => s.done);
    const off = aiOffReason();
    // La guía ya explica que la IA se enciende al completar el negocio: repetirlo arriba es ruido.
    if (off && !(off.readinessPause && (guideOnScreen || setupPending))) return off;
    if (!setupPending || guideOnScreen) return null;
    const done = steps.filter((s) => s.done).length;
    const next = steps.find((s) => !s.done);
    return {
      tone: "setup",
      icon: `<span class="status-strip-count">${done}/${steps.length}</span>`,
      title: "Primeros pasos",
      text: `Sigue: ${next.title}`,
      action: { label: next.cta, run: next.run },
    };
  }

  function syncAiSwitchLabel() {
    const on = !!$("toggle-ai-global")?.checked;
    const label = $("ai-switch-state");
    if (label) label.textContent = on ? "encendida" : "apagada";
    $("ai-switch")?.classList.toggle("is-off", !on && !!state.tenant);
  }

  function waitingClients() {
    return (state.conversations || []).filter((c) => c.unread_count > 0 && !c.is_archived).length;
  }

  function renderStatusStrip() {
    syncAiSwitchLabel();
    const strip = $("ai-alert-banner");
    if (!strip) return;
    const info = statusStripInfo();
    strip.classList.toggle("hidden", !info);
    stripAction = info?.action?.run || null;
    renderPlanStatus();
    if (!info) return;
    strip.dataset.tone = info.tone;    strip.querySelector(".status-strip-icon").innerHTML = info.icon;
    strip.querySelector(".status-strip-title").textContent = info.title;
    strip.querySelector(".status-strip-text").textContent = info.text || "";
    const btn = strip.querySelector(".status-strip-btn");
    btn.textContent = info.action?.label || "";
    btn.classList.toggle("hidden", !info.action);
  }

  $("ai-alert-banner").querySelector(".status-strip-btn").addEventListener("click", () => stripAction?.());

  function buildTourSteps() {
    const steps = [
      {
        key: "hello",
        title: "Hola, soy Omi",
        text: "En 10 minutos dejamos tu IA vendiendo: conectas WhatsApp, le cuentas qué vendes y cómo te pagan, subes tus productos con foto y la pruebas tú primero.",
        next: "Empezar",
      },
    ];
    if (state.wa.status !== "connected" && state.canConnectWa) {
      steps.push({
        key: "wa",
        mode: "chats",
        target: () => ($("wa-setup")?.getClientRects().length ? $("wa-setup") : $("wa-connect-btn")),
        title: "Conecta tu WhatsApp",
        text: useOfficialConnect()
          ? "Toca Conectar con WhatsApp Business. Se abre Meta: ahí eliges el número del negocio y aceptas los términos de WhatsApp."
          : preferredWaMode() === "code"
          ? "Toca el botón verde y escribe el número de este WhatsApp. Te damos un código para escribirlo en WhatsApp › Dispositivos vinculados."
          : "Toca el botón verde y escanea el código con tu celular: WhatsApp › Dispositivos vinculados › Vincular dispositivo.",
        hint: "Cuando quede conectado, sigo solo.",
      });
    }
    steps.push({
      key: "biz",
      mode: "ai",
      target: () => document.querySelector(".ai-list"),
      title: "Cuéntale de tu negocio",
      text: "Completa lo que tiene el punto naranja: qué vendes, cómo te pagan (con el número de la cuenta), si haces envíos y dónde estás. Sin eso la IA tiene que decir «te confirmo».",
      done: () => !!state.aiProfile?.readiness?.ready,
    });
    steps.push({
      key: "products",
      mode: "inventory",
      target: () => $("inventory-panel"),
      title: "Sube lo que vendes, con foto",
      text: "Un producto por cada cosa que vendes (no «Ropa» en general), con su precio y al menos una foto. Cuando un cliente pida verlo, la IA se la manda sola. Si solo das servicios, sigue.",
      done: () => (state.products || []).some((x) => (x.photos || []).length),
    });
    if (state.onboarding.bookingAllowed !== false) {
      steps.push({
        key: "citas-ask",
        mode: "ai",
        target: () => $("mode-appointments"),
        title: "¿Das citas?",
        text: "Solo si atiendes con turno o reserva (barbería, consultorio, spa…). Si vendes productos y los envías, no las necesitas: la IA ofrecería horarios a tus clientes.",
        next: "No doy citas",
        nextGoTo: "try",
        secondary: { label: "Sí, doy citas", goTo: "citas" },
        advanceOnClick: true,
      });
      steps.push({
        key: "citas",
        mode: "appointments",
        target: () => document.querySelector('#appointments-panel [data-ai-pane="horario"]'),
        title: "Horario y agenda",
        text: "Pon a qué hora abres y cierras. Activa «La IA agenda citas sola» y guarda. Listo.",
        done: () => !!state.onboarding.bookingEnabled,
      });
    }
    steps.push({
      key: "try",
      mode: "ai",
      target: () => $("try-ai-card"),
      focus: () => $("try-ai-input"),
      title: "Pruébala tú primero",
      text: "Escríbele como si fueras un cliente: pregunta precios, pide fotos y compra algo. No se le envía nada a nadie. Si algo no te gusta, ajústalo en «Tu negocio» y vuelve a probar.",
      done: () => tryAi.turns.some((t) => t.from === "ai"),
    });
    steps.push({
      key: "bye",
      mode: "chats",
      title: "Listo",
      text: "Aquí ves los chats; en «Interesados», a los que quieren comprar. Si usas este WhatsApp también para cosas personales, apaga «IA activa» en esos chats para que no les responda. Si te pierdes, toca tu inicial arriba a la derecha y «Ver la guía otra vez».",
      next: "Entendido",
    });
    return steps;
  }

  function ensureTourRoot() {
    if (tour.root) return tour.root;
    const root = document.createElement("div");
    root.className = "tour hidden";
    root.setAttribute("role", "dialog");
    root.setAttribute("aria-modal", "true");
    root.setAttribute("aria-labelledby", "tour-title");
    root.innerHTML = `
      <div class="tour-backdrop"></div>
      <div class="tour-ring" aria-hidden="true"></div>
      <div class="tour-pop">
        <div class="tour-pop-head">
          <span class="tour-avatar" aria-hidden="true">O</span>
          <span class="tour-who">Omi · tu guía</span>
          <span class="tour-count"></span>
        </div>
        <h3 id="tour-title" class="tour-title"></h3>
        <p class="tour-text"></p>
        <p class="tour-done hidden">✓ Ya está listo. Revísalo si quieres y sigue.</p>
        <p class="tour-hint"></p>
        <div class="tour-progress" aria-hidden="true"><span></span></div>
        <div class="tour-actions">
          <button type="button" class="tour-skip">Saltar guía</button>
          <span class="tour-spacer"></span>
          <button type="button" class="btn ghost small tour-back">Atrás</button>
          <button type="button" class="btn ghost small tour-secondary hidden"></button>
          <button type="button" class="btn primary small tour-next">Siguiente</button>
        </div>
      </div>`;
    document.body.appendChild(root);
    root.querySelector(".tour-skip").addEventListener("click", () => endTour());
    root.querySelector(".tour-back").addEventListener("click", () => tourGo(tour.index - 1));
    root.querySelector(".tour-next").addEventListener("click", () => {
      const goTo = tour.steps[tour.index]?.nextGoTo;
      const i = goTo ? tour.steps.findIndex((s) => s.key === goTo) : -1;
      tourGo(i >= 0 ? i : tour.index + 1);
    });
    root.querySelector(".tour-secondary").addEventListener("click", () => {
      const goTo = tour.steps[tour.index]?.secondary?.goTo;
      const i = tour.steps.findIndex((s) => s.key === goTo);
      tourGo(i >= 0 ? i : tour.index + 1);
    });
    root.querySelector(".tour-text").addEventListener("click", () => {
      if (!root.classList.contains("tour-docked")) return;
      root.querySelector(".tour-pop").classList.toggle("tour-expanded");
      scheduleTourLayout();
    });
    root.querySelector(".tour-backdrop").addEventListener("click", () => {
      const pop = root.querySelector(".tour-pop");
      pop.classList.remove("tour-nudge");
      void pop.offsetWidth;
      pop.classList.add("tour-nudge");
    });
    new ResizeObserver(scheduleTourLayout).observe(root.querySelector(".tour-pop"));
    tour.root = root;
    return root;
  }

  function startTour() {
    if (!canSeeGuide()) return;
    if (state.activeId) {
      state.activeId = null;
      renderConversationList();
    }
    tour.steps = buildTourSteps();
    tour.active = true;
    document.body.classList.add("tour-on");
    ensureTourRoot().classList.remove("hidden");
    document.addEventListener("keydown", onTourKey);
    window.addEventListener("resize", scheduleTourLayout);
    window.addEventListener("scroll", scheduleTourLayout, true);
    window.addEventListener("scrollend", scheduleTourLayout, true);
    tourGo(0);
  }

  function endTour({ remember = true } = {}) {
    if (!tour.active) return;
    tour.active = false;
    tour.cleanup?.();
    tour.cleanup = null;
    tour.target = null;
    tour.root?.classList.add("hidden");
    document.body.classList.remove("tour-on", "has-tour-dock");
    document.documentElement.style.removeProperty("--tour-dock-space");
    document.removeEventListener("keydown", onTourKey);
    window.removeEventListener("resize", scheduleTourLayout);
    window.removeEventListener("scroll", scheduleTourLayout, true);
    window.removeEventListener("scrollend", scheduleTourLayout, true);
    if (remember) localStorage.setItem(tourStorageKey(), "1");
    setTimeout(maybeShowDiagnostic, 500);
  }

  function onTourKey(e) {
    if (e.key === "Escape" && $("qr-modal")?.classList.contains("hidden")) endTour();
  }

  function currentTourStep() {
    return tour.active ? tour.steps[tour.index] : null;
  }

  function tourGo(index) {
    if (!tour.active) return;
    if (index >= tour.steps.length) {
      endTour();
      return;
    }
    tour.index = Math.max(0, index);
    const step = tour.steps[tour.index];
    tour.cleanup?.();
    tour.cleanup = null;

    if (step.mode && state.panelMode !== step.mode) switchPanelMode(step.mode);

    const root = tour.root;
    const total = tour.steps.length;
    root.querySelector(".tour-count").textContent = `${tour.index + 1} de ${total}`;
    root.querySelector(".tour-title").textContent = step.title;
    root.querySelector(".tour-text").textContent = step.text;
    const hint = root.querySelector(".tour-hint");
    hint.textContent = step.hint || "";
    hint.classList.toggle("hidden", !step.hint);
    root.querySelector(".tour-done").classList.toggle("hidden", !step.done?.());
    root.querySelector(".tour-progress span").style.width = `${Math.round(((tour.index + 1) / total) * 100)}%`;
    root.querySelector(".tour-back").classList.toggle("hidden", tour.index === 0);
    root.querySelector(".tour-skip").classList.toggle("hidden", tour.index === total - 1);
    root.querySelector(".tour-next").textContent = step.next || "Siguiente";
    const secondary = root.querySelector(".tour-secondary");
    secondary.textContent = step.secondary?.label || "";
    secondary.classList.toggle("hidden", !step.secondary);
    const pop = root.querySelector(".tour-pop");
    pop.classList.remove("tour-pop-in", "tour-expanded");
    void pop.offsetWidth;
    pop.classList.add("tour-pop-in");

    setTimeout(() => {
      if (!tour.active || tour.steps[tour.index] !== step) return;
      const el = step.target?.() || null;
      revealAiGroup(el);
      tour.target = el && el.getClientRects().length ? el : null;
      if (tour.target) {
        const r = tour.target.getBoundingClientRect();
        if (r.top < 70 || r.bottom > window.innerHeight - 40) {
          const tall = r.height > window.innerHeight * 0.5;
          tour.target.scrollIntoView({
            block: tall ? "start" : "center",
            behavior: prefersReducedMotion() ? "auto" : "smooth",
          });
        }
        if (step.advanceOnClick) {
          const target = tour.target;
          const onClick = () => setTimeout(() => {
            if (tour.active && tour.steps[tour.index] === step) tourGo(tour.index + 1);
          }, 120);
          target.addEventListener("click", onClick);
          tour.cleanup = () => target.removeEventListener("click", onClick);
        }
        const resize = new ResizeObserver(scheduleTourLayout);
        resize.observe(tour.target);
        const stopClick = tour.cleanup;
        tour.cleanup = () => {
          stopClick?.();
          resize.disconnect();
        };
        const input = step.focus?.();
        if (input) setTimeout(() => input.focus({ preventScroll: true }), 350);
      }
      layoutTour();
      setTimeout(() => {
        if (tour.steps[tour.index] !== step) return;
        root.querySelector(".tour-done").classList.toggle("hidden", !step.done?.());
        layoutTour();
      }, 450);
      if (!step.focus) root.querySelector(".tour-next").focus({ preventScroll: true });
    }, 30);
  }

  function prefersReducedMotion() {
    return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  }

  function scheduleTourLayout() {
    if (!tour.active || tour.raf) return;
    tour.raf = requestAnimationFrame(() => {
      tour.raf = 0;
      layoutTour();
    });
  }

  function visibleBox(el) {
    let top = 4;
    let bottom = window.innerHeight - 4;
    for (let p = el; p && p !== document.body; p = p.parentElement) {
      const cs = getComputedStyle(p);
      if (cs.position === "fixed") break;
      if (p === el || cs.overflowY === "visible") continue;
      const r = p.getBoundingClientRect();
      top = Math.max(top, r.top);
      bottom = Math.min(bottom, r.bottom);
    }
    return { top, bottom };
  }

  function bottomNavTop() {
    const nav = document.querySelector(".sidebar-mode-tabs");
    if (!nav || !nav.getClientRects().length || getComputedStyle(nav).position !== "fixed") return window.innerHeight;
    return nav.getBoundingClientRect().top;
  }

  function layoutTour() {
    if (!tour.active || !tour.root) return;
    const W = window.innerWidth;
    const H = window.innerHeight;
    const pad = 8;
    let hole = { x: W / 2, y: H / 2, w: 0, h: 0, r: 0 };
    let tall = false;
    if (tour.target) {
      const r = tour.target.getBoundingClientRect();
      const clip = visibleBox(tour.target);
      const top = Math.max(r.top - pad, clip.top);
      const bottom = Math.min(r.bottom + pad, clip.bottom);
      hole = { x: r.left - pad, y: top, w: r.width + pad * 2, h: Math.max(bottom - top, 0), r: 12 };
      tall = r.height > H * 0.5;
    }
    const { x, y, w, h } = hole;
    const rr = Math.min(hole.r, w / 2, h / 2);
    const path =
      `M0 0H${W}V${H}H0Z ` +
      `M${x + rr} ${y}H${x + w - rr}A${rr} ${rr} 0 0 1 ${x + w} ${y + rr}` +
      `V${y + h - rr}A${rr} ${rr} 0 0 1 ${x + w - rr} ${y + h}` +
      `H${x + rr}A${rr} ${rr} 0 0 1 ${x} ${y + h - rr}` +
      `V${y + rr}A${rr} ${rr} 0 0 1 ${x + rr} ${y}Z`;
    tour.root.querySelector(".tour-backdrop").style.clipPath = `path(evenodd, "${path}")`;

    const ring = tour.root.querySelector(".tour-ring");
    ring.classList.toggle("hidden", !tour.target);
    Object.assign(ring.style, { left: `${x}px`, top: `${y}px`, width: `${w}px`, height: `${h}px` });

    const pop = tour.root.querySelector(".tour-pop");
    const gap = 16;
    const margin = 12;
    const floor = bottomNavTop();
    tour.root.classList.remove("tour-docked");
    const pw = pop.offsetWidth;
    const fullH = pop.offsetHeight;
    const roomRight = x + w + gap + pw <= W - margin;
    const roomLeft = x - gap - pw >= margin;
    const roomBelow = y + h + gap + fullH <= floor - margin;
    const roomAbove = y - gap - fullH >= margin;
    const docked = Boolean(tour.target) && !roomRight && !roomLeft && (tall || (!roomBelow && !roomAbove));
    tour.root.classList.toggle("tour-docked", docked);
    if (!docked) pop.classList.remove("tour-expanded");
    const ph = docked ? pop.offsetHeight : fullH;
    document.body.classList.toggle("has-tour-dock", docked);
    document.documentElement.style.setProperty("--tour-dock-space", `${docked ? ph + margin * 2 : 0}px`);
    let left;
    let top;
    if (!tour.target) {
      left = (W - pw) / 2;
      top = (floor - ph) / 2;
    } else if (docked) {
      left = isPhoneLayout() ? (W - pw) / 2 : W - pw - margin * 2;
      top = floor - ph - margin * (isPhoneLayout() ? 1 : 2);
    } else if (tall) {
      left = roomRight ? x + w + gap : x - gap - pw;
      top = floor - ph - margin * 2;
    } else if (roomBelow) {
      left = x + w / 2 - pw / 2;
      top = y + h + gap;
    } else if (roomAbove) {
      left = x + w / 2 - pw / 2;
      top = y - gap - ph;
    } else {
      left = roomRight ? x + w + gap : x - gap - pw;
      top = y + h / 2 - ph / 2;
    }
    pop.style.left = `${Math.round(Math.min(Math.max(left, margin), W - pw - margin))}px`;
    pop.style.top = `${Math.round(Math.min(Math.max(top, margin), floor - ph - margin))}px`;
  }

  async function loadOnboardingStatus() {
    const [alerts, schedule] = await Promise.all([
      api("/tenants/me/interest-alert").catch(() => null),
      api("/appointments/schedule").catch(() => null),
    ]);
    state.onboarding.alertCount = alerts ? (alerts.recipients || []).length : 0;
    if (schedule) {
      state.onboarding.bookingEnabled = !!schedule.ai_booking_enabled;
      state.onboarding.bookingAllowed = schedule.ai_booking_allowed !== false;
      state.onboarding.openTime = schedule.open_time || "";
      state.onboarding.closeTime = schedule.close_time || "";
    }
    renderOnboarding();
    renderAvisosDot();
    loadDiagnostic();
  }

  // —— Diagnóstico: lo que el negocio se perdía en el chat antes de Omitel ——
  const DIAG_POLL_MS = 8000;
  const DIAG_MAX_POLLS = 60;
  // Supuesto explícito en el texto: de cada 4 clientes sin respuesta, 1 habría comprado.
  const DIAG_BUYERS_RATIO = 4;

  function diagSeenKey(res) {
    const tenantId = state.tenant?.id || state.user?.tenant_id || "";
    return `omitel_diag_seen:${tenantId}:${res?.diagnostic?.connection_id || ""}`;
  }

  function renderDiagEntry(analyzing) {
    $("diag-analyzing")?.classList.toggle("hidden", !analyzing);
    $("diag-open")?.classList.toggle("hidden", !diag.data);
  }

  async function loadDiagnostic() {
    if (diag.loading || !state.canManageGlobal || state.wa.status !== "connected") return;
    clearTimeout(diag.timer);
    diag.loading = true;
    let res;
    try {
      res = await api("/whatsapp/diagnostic");
    } catch {
      return;
    } finally {
      diag.loading = false;
    }
    if (res?.status === "analyzing") {
      renderDiagEntry(!diag.data);
      if (diag.polls++ < DIAG_MAX_POLLS) diag.timer = setTimeout(loadDiagnostic, DIAG_POLL_MS);
      return;
    }
    diag.data = res?.status === "ready" ? res : null;
    renderDiagEntry(false);
    maybeShowDiagnostic();
  }

  function maybeShowDiagnostic() {
    if (!diag.data || tour.active) return;
    if ([...document.querySelectorAll(".modal")].some((m) => !m.classList.contains("hidden"))) return;
    if (localStorage.getItem(diagSeenKey(diag.data)) === "1") return;
    openDiagnostic();
  }

  function formatWait(seconds) {
    const minutes = Math.round(seconds / 60);
    if (minutes < 1) return "menos de un minuto";
    if (minutes < 60) return pluralEs(minutes, "minuto", "minutos");
    const hours = Math.floor(minutes / 60);
    const rest = minutes % 60;
    if (hours < 24) return rest && hours < 10 ? `${hours} h ${rest} min` : pluralEs(hours, "hora", "horas");
    return pluralEs(Math.round(hours / 24), "día", "días");
  }

  /** Lo que más le duele al negocio va de titular; el resto, debajo sin repetirlo. */
  function diagHeadlineKind(d) {
    if (d.unanswered > 0) return "unanswered";
    if (d.median_reply_seconds >= 30 * 60) return "slow";
    if (d.after_hours > 0) return "after_hours";
    return "all_answered";
  }

  function diagHeadline(d, kind) {
    if (kind === "unanswered") {
      const one = d.unanswered === 1;
      return `<strong>${pluralEs(d.unanswered, "persona", "personas")}</strong> te ${one ? "preguntó" : "preguntaron"} por lo que vendes y ${one ? "se quedó" : "se quedaron"} sin respuesta`;
    }
    if (kind === "slow") return `Quien te pregunta por lo que vendes espera <strong>${formatWait(d.median_reply_seconds)}</strong> por una respuesta`;
    if (kind === "after_hours") {
      return `<strong>${pluralEs(d.after_hours, "persona", "personas")}</strong> te ${d.after_hours === 1 ? "escribió" : "escribieron"} fuera de tu horario`;
    }
    return "Le respondiste a todos los que te preguntaron.";
  }

  function diagMoneyHtml(d, ticket) {
    if (!(d.unanswered > 0)) return "";
    if (ticket) {
      const lost = Math.round((d.unanswered * ticket) / DIAG_BUYERS_RATIO);
      return `<p class="diag-money">Si solo 1 de cada ${DIAG_BUYERS_RATIO} te hubiera comprado, eran <strong>≈ ${formatCop(lost)}</strong> en ventas.</p>`;
    }
    return `<form class="diag-ticket">
      <label for="diag-ticket-input">¿Cuánto vale en promedio una venta o servicio tuyo?</label>
      <div class="diag-ticket-row">
        <input id="diag-ticket-input" name="ticket" inputmode="numeric" maxlength="12" placeholder="50.000" />
        <button type="submit" class="btn ghost small">Ver cuánto es</button>
      </div>
      <p class="diag-ticket-status"></p>
    </form>`;
  }

  function diagnosticHtml(res) {
    const d = res.diagnostic || {};
    const kind = diagHeadlineKind(d);
    const stats = [
      `<li><strong>${pluralEs(d.clients, "persona", "personas")}</strong> te ${d.clients === 1 ? "preguntó" : "preguntaron"} por precios, productos, envíos o citas</li>`,
    ];
    if (d.after_hours > 0 && kind !== "after_hours") {
      stats.push(`<li><strong>${pluralEs(d.after_hours, "persona", "personas")}</strong> te ${d.after_hours === 1 ? "escribió" : "escribieron"} fuera de tu horario</li>`);
    }
    if (d.median_reply_seconds != null && kind !== "slow") {
      stats.push(`<li>Normalmente tardas <strong>${formatWait(d.median_reply_seconds)}</strong> en contestarles</li>`);
    }
    const topics = (d.topics || []).slice(0, 3);
    const topicsHtml = topics.length
      ? `<p class="diag-topics-title">Lo que más te preguntan</p>
         <div class="diag-topics">${topics
           .map((t) => `<span>${escapeHtml(t.label)} <em>${pluralEs(t.chats, "chat", "chats")}</em></span>`)
           .join("")}</div>`
      : "";
    const cta = setupIncomplete() ? "Configurar mi IA (2 min)" : "¡Entendido!";
    return `<p class="diag-kicker">Tus clientes en WhatsApp, últimos ${d.window_days || 30} días</p>
      <h3 id="diag-title" class="diag-headline">${diagHeadline(d, kind)}</h3>
      <ul class="diag-stats">${stats.join("")}</ul>
      ${diagMoneyHtml(d, res.avg_ticket_cop)}
      ${topicsHtml}
      <p class="diag-omi">Desde hoy la IA les responde en segundos, de día y de noche, y te avisa cuando alguien quiere comprar.</p>
      <button type="button" class="btn primary diag-cta" data-diag-cta>${cta}</button>
      <p class="diag-fine">Contamos solo los chats donde te preguntaron por lo que vendes; dejamos por fuera grupos, conversaciones personales y notificaciones. Son chats de antes de conectar Omitel, por eso no aparecen en tu panel. No guardamos esos mensajes: solo estos números.</p>`;
  }

  function openDiagnostic() {
    if (!diag.data) return;
    localStorage.setItem(diagSeenKey(diag.data), "1");
    $("diag-body").innerHTML = diagnosticHtml(diag.data);
    $("diag-modal").classList.remove("hidden");
    $("diag-body").querySelector("[data-diag-cta]")?.focus();
  }

  function closeDiagnostic() {
    $("diag-modal").classList.add("hidden");
  }

  async function saveDiagTicket(form) {
    const status = form.querySelector(".diag-ticket-status");
    const digits = String(form.querySelector("input[name=ticket]")?.value || "").replace(/\D/g, "");
    if (!digits) {
      status.textContent = "Escribe el valor, por ejemplo 50.000";
      return;
    }
    status.textContent = "Calculando…";
    try {
      state.results = await api("/results/settings", {
        method: "PUT",
        body: JSON.stringify({ avg_ticket_cop: Number(digits) }),
      });
      resultsLoadedAt = Date.now();
      diag.data = { ...diag.data, avg_ticket_cop: state.results?.avg_ticket_cop ?? Number(digits) };
      $("diag-body").innerHTML = diagnosticHtml(diag.data);
    } catch (err) {
      status.textContent = err.message || "No se pudo guardar";
    }
  }

  $("diag-open")?.addEventListener("click", openDiagnostic);
  $("diag-modal-close")?.addEventListener("click", closeDiagnostic);
  $("diag-modal-backdrop")?.addEventListener("click", closeDiagnostic);
  $("diag-modal")?.addEventListener("submit", (e) => {
    const form = e.target.closest?.(".diag-ticket");
    if (!form) return;
    e.preventDefault();
    saveDiagTicket(form);
  });
  $("diag-modal")?.addEventListener("click", (e) => {
    if (!e.target.closest?.("[data-diag-cta]")) return;
    const configure = setupIncomplete();
    closeDiagnostic();
    if (configure) setupSteps()?.find((s) => !s.done)?.run();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("diag-modal")?.classList.contains("hidden")) closeDiagnostic();
  });

  function formatPlanDate(iso) {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleDateString("es-CO", { day: "numeric", month: "short", timeZone: "America/Bogota" });
  }

  function renderPlanStatus() {
    const bar = $("plan-status-bar");
    const label = $("plan-status-label");
    const cta = $("plan-status-cta");
    if (!bar || !label) return;

    const parts = [];
    const sub = state.subscription;
    if (sub) {
      if (sub.is_trial) {
        const left = sub.trial_days_left;
        parts.push(left ? `Prueba gratis: ${left === 1 ? "queda 1 día" : `quedan ${left} días`}` : "Periodo de prueba");
        if (cta) cta.textContent = "Activar plan";
        cta?.classList.remove("hidden");
      } else if (sub.trial_expired) {
        parts.push("Tu prueba gratis terminó: la IA no está respondiendo");
        if (cta) cta.textContent = "Activar plan";
        cta?.classList.remove("hidden");
      } else if (sub.needs_payment) {
        parts.push("Pago pendiente: tu plan venció");
        if (cta) cta.textContent = "Renovar plan";
        cta?.classList.remove("hidden");
      } else if (sub.is_paid && sub.plan?.name) {
        parts.push(/^plan\b/i.test(sub.plan.name) ? sub.plan.name : `Plan ${sub.plan.name}`);
        if (sub.cancel_at_period_end && sub.current_period_end) {
          parts.push(`Se cancela el ${formatPlanDate(sub.current_period_end)}`);
          if (cta) cta.textContent = "Reactivar";
          cta?.classList.remove("hidden");
        } else if (sub.renewal_failing) {
          parts.push("No pudimos cobrar la renovación");
          if (cta) cta.textContent = "Actualizar pago";
          cta?.classList.remove("hidden");
        } else if (sub.next_charge_at) {
          parts.push(`Cobro automático: ${formatPlanDate(sub.next_charge_at)}`);
          cta?.classList.add("hidden");
        } else {
          if (sub.current_period_end) parts.push(`Vence el ${formatPlanDate(sub.current_period_end)}`);
          if (cta) cta.textContent = sub.current_period_end ? "Renovar plan" : "Mi plan";
          cta?.classList.remove("hidden");
        }
      } else if (sub.plan?.name) {
        parts.push(sub.plan.name);
        cta?.classList.add("hidden");
      }
    }

    const ai = state.aiStatus;
    if (ai && !ai.plan_required && !ai.daily_replies_unlimited && !ai.daily_classifications_unlimited) {
      const left = ai.daily_classifications_remaining ?? ai.daily_replies_remaining;
      const cap = ai.daily_classifications_limit ?? ai.daily_replies_limit;
      if (typeof left === "number" && typeof cap === "number") {
        const kind = ai.ai_mode === "classify_only" ? "Clasificaciones" : "Respuestas IA";
        parts.push(`${kind} hoy: ${left}/${cap}`);
      }
    }

    if (!parts.length) {
      bar.classList.add("hidden");
      return;
    }
    label.textContent = parts.join(" · ");
    bar.classList.remove("hidden");
  }

  function setConversations(rows) {
    state.conversations = sortConversations(rows);
    if (state.activeId) {
      const active = state.conversations.find((c) => c.id === state.activeId);
      if (active) syncChatToggles(active);
    }
  }

  function getConversationInterest(conv) {
    if (conv.interest_status === "interested") return "interested";
    if (conv.interest_status === "paid") return "paid";
    if (conv.interest_status === "not_interested") return "not_interested";
    if (conv.status === "excluded") return "not_interested";
    return "cold";
  }

  function matchesInterestTab(conv, tab) {
    if (tab === "all") return true;
    const interest = getConversationInterest(conv);
    if (tab === "interested") return interest === "interested";
    if (tab === "paid") return interest === "paid";
    if (tab === "not_interested") return interest === "not_interested";
    return true;
  }

  function adCategoryLabel(conv) {
    const title = String(conv?.ad_headline || "").trim();
    return title ? `Anuncio · ${title}` : "Anuncio";
  }

  // Un negocio grande tiene miles de chats: bajar la lista entera en cada mensaje tumbaba la API.
  function upsertCachedConversation(conv) {
    if (!state.convCache) return;
    const rest = state.convCache.filter((c) => c.id !== conv.id);
    const prev = state.convCache.find((c) => c.id === conv.id);
    state.convCache = conv.is_archived ? rest : sortConversations([{ ...prev, ...conv }, ...rest]);
    recalculateInterestedCount(state.convCache);
  }

  async function fetchConversations() {
    const rows = sortConversations(await api("/conversations?archived=false"));
    state.convCache = rows;
    state.convFetchedAt = Date.now();
    if (state.chatListTab === "all") return rows;
    return rows.filter((c) => matchesInterestTab(c, state.chatListTab));
  }

  async function fetchAllConversationsForSearch() {
    return sortConversations(await api("/conversations?archived=false"));
  }

  function setChatListTab(tab) {
    state.chatListTab = tab;
    $("tab-chats-interested").classList.toggle("active", tab === "interested");
    $("tab-chats-paid")?.classList.toggle("active", tab === "paid");
    $("tab-chats-not-interested").classList.toggle("active", tab === "not_interested");
    $("tab-chats-all").classList.toggle("active", tab === "all");
  }

  function upsertConversation(conv) {
    if (state.convCache) {
      const cacheIdx = state.convCache.findIndex((c) => c.id === conv.id);
      if (cacheIdx >= 0) {
        const prev = state.convCache[cacheIdx];
        state.convCache[cacheIdx] = {
          ...prev,
          ...conv,
          last_message_preview: conv.last_message_preview || prev.last_message_preview,
        };
      } else state.convCache.push(conv);
      recalculateInterestedCount(state.convCache);
    }
    const belongsHere = matchesInterestTab(conv, state.chatListTab);
    const idx = state.conversations.findIndex((c) => c.id === conv.id);
    if (!belongsHere) {
      if (idx >= 0) {
        state.conversations.splice(idx, 1);
        if (state.activeId === conv.id) {
          state.activeId = null;
          emptyChat.classList.remove("hidden");
          activeChat.classList.add("hidden");
        }
        renderConversationList();
      }
      return;
    }
    if (idx >= 0) {
      const prev = state.conversations[idx];
      state.conversations[idx] = {
        ...prev,
        ...conv,
        last_message_preview: conv.last_message_preview || prev.last_message_preview,
      };
    } else state.conversations.push(conv);
    state.conversations = sortConversations(state.conversations);
    renderConversationList();
    refreshActiveChatHeader(conv);
  }

  function bindConversationListScroll() {
    if (listScrollBound || !conversationList) return;
    listScrollBound = true;
    conversationList.addEventListener("scroll", () => {
      if (listRendering || listRenderLimit >= listAvailable) return;
      const left = conversationList.scrollHeight - conversationList.scrollTop - conversationList.clientHeight;
      if (left > 280) return;
      listRenderLimit = Math.min(listAvailable, listRenderLimit + LIST_CHUNK);
      renderConversationList();
    });
  }

  function renderConversationList() {
    if (listRendering) return;
    listRendering = true;
    try {
      renderConversationListNow();
    } finally {
      listRendering = false;
    }
  }

  function renderConversationListNow() {
    bindConversationListScroll();
    const renderKey = `${state.chatListTab}|${state.searchQuery || ""}`;
    if (renderKey !== listRenderKey) {
      listRenderKey = renderKey;
      listRenderLimit = LIST_CHUNK;
    }
    const keepScroll = conversationList.scrollTop;
    conversationList.innerHTML = "";
    if (state.syncInProgress) {
      const syncLi = document.createElement("li");
      syncLi.className = "conversation-item sync-status";
      syncLi.innerHTML = state.wa.chatwoot_inbox_url
        ? '<span class="muted">Sincronizando chats desde Chatwoot…</span>'
        : '<span class="muted">Importando chats y contactos de tu celular…</span>';
      conversationList.appendChild(syncLi);
    }
    const emptyStates = {
      interested: state.tenant?.ai_global_enabled || !state.tenant
        ? ["Aún no hay interesados", "Cuando alguien pregunte precios o quiera comprar, la IA lo marca y aparece aquí."]
        : ["Aún no hay interesados", "Tu IA está apagada. Cuando la enciendas, marcará aquí a quien pregunte precios o quiera comprar."],
      paid: ["Nadie ha pagado todavía", "Cuando un pedido queda pagado, el chat pasa aquí. Si vuelve a cotizar, regresa a Interesados."],
      not_interested: ["Nadie descartado", "Aquí quedan los contactos que dijeron que no."],
      all: state.wa.status === "connected"
        ? ["Todo tranquilo por ahora", "Cuando te escriba un cliente, el chat aparece aquí y tu IA le responde."]
        : ["Tus chats aparecerán aquí", "Conecta tu WhatsApp y verás cada conversación con tus clientes."],
    };
    const emptyState = emptyStates[state.chatListTab] || emptyStates.all;

    let list = state.searchQuery && state.searchPool ? state.searchPool : state.conversations;
    if (state.searchQuery) {
      list = list.filter((c) => matchesSearch(c, state.searchQuery));
    } else if (state.chatListTab !== "all") {
      list = list.filter((c) => matchesInterestTab(c, state.chatListTab));
    } else {
      list = sortConversations(list);
    }

    if (!list.length) {
      listAvailable = 0;
      if (state.syncInProgress) return;
      const [title, hint] = state.searchQuery
        ? ["Sin resultados", `No encontramos chats con «${state.searchQuery}». Prueba con el nombre o el número.`]
        : emptyState;
      const fix = !state.searchQuery && state.chatListTab === "interested" ? aiOffReason()?.action : null;
      listEmptyAction = fix || null;
      conversationList.innerHTML = `
        <li class="list-empty">
          <span class="list-empty-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="${state.searchQuery ? "M11 18a7 7 0 1 1 0-14 7 7 0 0 1 0 14zM20 20l-4-4" : "M21 12a8 8 0 0 1-11.6 7.1L4 20.5l1.4-4.6A8 8 0 1 1 21 12z"}"/></svg></span>
          <strong>${escapeHtml(title)}</strong>
          <span>${escapeHtml(hint)}</span>
          ${listEmptyAction ? `<button type="button" class="btn primary list-empty-btn">${escapeHtml(listEmptyAction.label)}</button>` : ""}
        </li>`;
      animateIn(conversationList.firstElementChild, { y: 6, duration: 220 });
      return;
    }
    listAvailable = list.length;
    const visible = list.slice(0, listRenderLimit);
    if (state.activeId && !visible.some((c) => c.id === state.activeId)) {
      const active = list.find((c) => c.id === state.activeId);
      if (active) visible.push(active);
    }
    for (const c of visible) {
      const li = document.createElement("li");
      li.className = "conversation-item" + (c.id === state.activeId ? " active" : "");
      li.dataset.id = c.id;
      li.tabIndex = 0;
      li.setAttribute("role", "button");
      const tags = [];
      const stage = getConversationInterest(c);
      if (stage === "interested") tags.push('<span class="interest-tag interested">interesado</span>');
      else if (stage === "paid") tags.push('<span class="interest-tag paid">pagó</span>');
      else if (stage === "not_interested") tags.push('<span class="interest-tag not">no interesado</span>');
      else tags.push('<span class="interest-tag cold">frío</span>');
      if (c.from_ad) tags.push(`<span class="ad-tag" title="${escapeHtml(adCategoryLabel(c))}">Anuncio</span>`);
      if (c.imported_legacy && !c.bait_sent) tags.push('<span class="personal-tag">personal</span>');
      if (c.mode === "manual") tags.push('<span class="mode-tag">manual</span>');
      if (c.ai_active && aiAllowedInChat(c)) tags.push('<span class="ai-tag">IA</span>');
      if (state.chatAssignees && c.assigned_user_id && c.assignee_name) {
        tags.push(assigneeChipHtml(c.assignee_name, c.assignee_color));
      }
      const subtitle = convSubtitle(c);
      const title = convTitle(c);
      li.setAttribute("aria-label", `Abrir chat con ${title}`);
      li.classList.toggle("has-unread", Boolean(c.unread_count));
      li.innerHTML = `
        ${avatarHtml(title)}
        <div class="conv-body">
          <div class="row">
            <span class="name">${escapeHtml(title)}</span>
            <span class="conv-time">${escapeHtml(listTime(c.last_message_at))}</span>
          </div>
          <div class="meta">
            <span class="conv-preview">${subtitle ? escapeHtml(subtitle) : ""}</span>
            ${tags.join("")}
            ${c.unread_count ? `<span class="unread">${c.unread_count}</span>` : ""}
          </div>
        </div>
      `;
      li.addEventListener("click", () => selectConversation(c.id));
      li.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          selectConversation(c.id);
        }
      });
      conversationList.appendChild(li);
    }
    if (list.length > visible.length) {
      const more = document.createElement("li");
      more.className = "conversation-item list-more";
      more.textContent = `Desliza para ver más (${list.length - visible.length})`;
      conversationList.appendChild(more);
    }
    conversationList.insertAdjacentHTML("beforeend", listBrandHtml());
    conversationList.scrollTop = keepScroll;
  }

  function listBrandHtml() {
    const name = state.tenant?.business_name || $("business-name").textContent.trim();
    return `
      <li class="list-brand" aria-hidden="true">
        <svg class="list-brand-mark" viewBox="0 0 24 24"><path fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" d="M21 12a8 8 0 0 1-11.6 7.1L4 20.5l1.4-4.6A8 8 0 1 1 21 12z"/></svg>
        ${name && name !== "—" ? `<span class="list-brand-name">${escapeHtml(name)}</span>` : ""}
        <span class="list-brand-by">atendido con Omitel</span>
      </li>`;
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function askConfirm({ title, text = "", confirmLabel = "Aceptar", danger = false, href = "" }) {
    const modal = $("confirm-modal");
    // Un enlace real abre la página en otra pestaña sin que el navegador lo bloquee.
    const link = $("confirm-link");
    link.classList.toggle("hidden", !href);
    $("confirm-ok").classList.toggle("hidden", !!href);
    if (href) link.href = href;
    const ok = href ? link : $("confirm-ok");
    const cancel = $("confirm-cancel");
    const opener = document.activeElement;
    $("confirm-title").textContent = title;
    $("confirm-text").textContent = text;
    ok.textContent = confirmLabel;
    ok.classList.toggle("danger", danger);
    ok.classList.toggle("primary", !danger);
    modal.classList.remove("hidden");
    document.body.classList.add("confirm-modal-open");
    (danger ? cancel : ok).focus();
    return new Promise((resolve) => {
      const close = (answer) => {
        modal.classList.add("hidden");
        document.body.classList.remove("confirm-modal-open");
        modal.removeEventListener("click", onClick);
        document.removeEventListener("keydown", onKey, true);
        if (opener && typeof opener.focus === "function") opener.focus();
        resolve(answer);
      };
      const onClick = (e) => {
        const action = e.target.closest("[data-confirm]")?.dataset.confirm;
        if (action) close(action === "ok");
      };
      const onKey = (e) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          close(false);
        } else if (e.key === "Tab") {
          e.preventDefault();
          (document.activeElement === ok ? cancel : ok).focus();
        }
      };
      modal.addEventListener("click", onClick);
      document.addEventListener("keydown", onKey, true);
    });
  }

  function dedupeMessages(messages) {
    const seen = new Set();
    const out = [];
    for (const m of messages) {
      const key = m.id || `${m.body}|${m.created_at}|${m.direction}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(m);
    }
    return out;
  }

  const MEDIA_TYPES = ["image", "sticker", "video", "audio", "ptt", "document"];

  function detectMediaType(body) {
    const b = (body || "").trim().toLowerCase();
    for (const t of MEDIA_TYPES) {
      if (b.startsWith(`[${t}`)) return t;
    }
    return null;
  }

  function mediaCaption(body) {
    if (!detectMediaType(body)) return "";
    return (body || "").trim().split("\n").slice(1).join("\n").trim();
  }

  function mediaPreview(body) {
    const type = detectMediaType(body);
    if (!type) return body;
    const name = { image: "Foto", sticker: "Sticker", video: "Video", audio: "Audio", ptt: "Nota de voz", document: "Archivo" }[type];
    const caption = mediaCaption(body).replace(/\s+/g, " ");
    return caption ? `${name} · ${caption}` : name;
  }

  function mediaIcon(type) {
    const paths = {
      image: "M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M15 9.5h.01",
      sticker: "M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M15 9.5h.01",
      video: "M4 6h12v12H4zM16 10l4-2.5v9L16 14",
      audio: "M12 4a3 3 0 013 3v5a3 3 0 01-6 0V7a3 3 0 013-3zM6 11a6 6 0 0012 0M12 17v3",
      ptt: "M12 4a3 3 0 013 3v5a3 3 0 01-6 0V7a3 3 0 013-3zM6 11a6 6 0 0012 0M12 17v3",
    };
    const d = paths[type] || "M7 3h7l5 5v13H7zM14 3v5h5";
    return `<svg class="media-icon" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" d="${d}"/></svg>`;
  }

  function mediaLabel(type) {
    return {
      image: "Ver imagen", sticker: "Ver sticker", video: "Ver video",
      audio: "Escuchar audio", ptt: "Escuchar nota de voz", document: "Abrir archivo",
    }[type] || "Ver media";
  }

  const lightbox = { el: null, img: null, zoom: 1, x: 0, y: 0 };

  function ensureLightbox() {
    if (lightbox.el) return lightbox.el;
    const el = document.createElement("div");
    el.className = "lightbox";
    el.setAttribute("role", "dialog");
    el.setAttribute("aria-modal", "true");
    el.setAttribute("aria-label", "Foto");
    el.innerHTML = `
      <div class="lightbox-bar">
        <button type="button" class="lightbox-btn" data-lb-close aria-label="Cerrar">
          <svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" d="M6 6l12 12M18 6L6 18"/></svg>
        </button>
        <a class="lightbox-btn" data-lb-save download="foto.jpg" aria-label="Guardar foto">
          <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" d="M12 4v11m0 0l-4.5-4.5M12 15l4.5-4.5M5 19h14"/></svg>
        </a>
      </div>
      <img class="lightbox-img" alt="Foto" draggable="false" />`;
    document.body.appendChild(el);
    lightbox.el = el;
    lightbox.img = el.querySelector(".lightbox-img");
    el.querySelector("[data-lb-close]").addEventListener("click", () => closeLightbox());
    el.addEventListener("click", (e) => {
      if (e.target === el && lightbox.zoom === 1 && !lightbox.dragged) closeLightbox();
    });
    bindLightboxGestures(el, lightbox.img);
    return el;
  }

  function applyLightboxTransform(extraY = 0) {
    const { img, zoom, x, y } = lightbox;
    img.style.transform = `translate(${x}px, ${y + extraY}px) scale(${zoom})`;
  }

  function bindLightboxGestures(el, img) {
    let start = null;
    let lastTap = 0;
    el.addEventListener("pointerdown", (e) => {
      if (e.target.closest(".lightbox-bar")) return;
      start = { x: e.clientX, y: e.clientY, ox: lightbox.x, oy: lightbox.y, t: Date.now() };
      lightbox.dragged = false;
      img.classList.add("is-dragging");
    });
    el.addEventListener("pointermove", (e) => {
      if (!start) return;
      const dx = e.clientX - start.x;
      const dy = e.clientY - start.y;
      if (Math.abs(dx) + Math.abs(dy) > 6) lightbox.dragged = true;
      if (lightbox.zoom > 1) {
        lightbox.x = start.ox + dx;
        lightbox.y = start.oy + dy;
        applyLightboxTransform();
      } else if (dy > 0) {
        applyLightboxTransform(dy);
        el.style.setProperty("--lb-fade", String(Math.max(0.25, 1 - dy / 400)));
      }
    });
    const end = (e) => {
      if (!start) return;
      const dy = e.clientY - start.y;
      const quick = Date.now() - start.t < 250;
      img.classList.remove("is-dragging");
      el.style.removeProperty("--lb-fade");
      if (lightbox.zoom === 1 && dy > 110) {
        start = null;
        closeLightbox();
        return;
      }
      if (lightbox.zoom === 1) applyLightboxTransform();
      if (!lightbox.dragged && quick && e.target === img) {
        const now = Date.now();
        if (now - lastTap < 300) {
          toggleLightboxZoom(e.clientX, e.clientY);
          lastTap = 0;
        } else {
          lastTap = now;
        }
      }
      start = null;
    };
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", end);
    img.addEventListener("dblclick", (e) => e.preventDefault());
  }

  function toggleLightboxZoom(cx, cy) {
    if (lightbox.zoom > 1) {
      Object.assign(lightbox, { zoom: 1, x: 0, y: 0 });
    } else {
      const r = lightbox.img.getBoundingClientRect();
      const z = 2.4;
      lightbox.zoom = z;
      lightbox.x = (r.left + r.width / 2 - cx) * (z - 1);
      lightbox.y = (r.top + r.height / 2 - cy) * (z - 1);
    }
    lightbox.el.classList.toggle("is-zoomed", lightbox.zoom > 1);
    applyLightboxTransform();
  }

  function openLightbox(src, fromEl) {
    const el = ensureLightbox();
    Object.assign(lightbox, { zoom: 1, x: 0, y: 0, dragged: false });
    lightbox.img.src = src;
    lightbox.img.style.transform = "";
    el.querySelector("[data-lb-save]").href = src;
    el.classList.remove("is-zoomed");
    el.classList.add("is-open");
    document.body.classList.add("lightbox-open");
    if (!history.state?.omitelLightbox) history.pushState({ ...(history.state || {}), omitelLightbox: true }, "");
    if (fromEl && !reducedMotion.matches) {
      const a = fromEl.getBoundingClientRect();
      requestAnimationFrame(() => {
        const b = lightbox.img.getBoundingClientRect();
        if (!b.width) return;
        const sx = a.width / b.width;
        const dx = a.left + a.width / 2 - (b.left + b.width / 2);
        const dy = a.top + a.height / 2 - (b.top + b.height / 2);
        lightbox.img.animate(
          [{ transform: `translate(${dx}px, ${dy}px) scale(${sx})`, opacity: 0.6 }, { transform: "none", opacity: 1 }],
          { duration: 260, easing: EASE_DRAWER }
        );
      });
    }
    el.querySelector("[data-lb-close]").focus({ preventScroll: true });
  }

  function closeLightbox(fromHistory = false) {
    if (!lightbox.el?.classList.contains("is-open")) return;
    lightbox.el.classList.remove("is-open");
    document.body.classList.remove("lightbox-open");
    if (!fromHistory && history.state?.omitelLightbox) {
      lightbox.popping = true;
      history.back();
    }
  }

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && lightbox.el?.classList.contains("is-open")) closeLightbox();
  });

  const VOICE_BARS = 34;
  const VOICE_SPEEDS = [1, 1.5, 2];
  const PLAY_ICON = '<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path fill="currentColor" d="M8 5.5v13a1 1 0 001.5.86l10.4-6.5a1 1 0 000-1.72L9.5 4.64A1 1 0 008 5.5z"/></svg>';
  const PAUSE_ICON = '<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><rect x="6.5" y="5" width="4" height="14" rx="1.2" fill="currentColor"/><rect x="13.5" y="5" width="4" height="14" rx="1.2" fill="currentColor"/></svg>';
  let playingVoice = null;
  const voicePlayers = new Map();

  function placeholderPeaks(seed) {
    let h = 0;
    for (let i = 0; i < seed.length; i += 97) h = (h * 31 + seed.charCodeAt(i)) >>> 0;
    return Array.from({ length: VOICE_BARS }, (_, i) => {
      h = (h * 1103515245 + 12345) >>> 0;
      return 0.25 + ((h >>> 16) % 1000) / 1000 * 0.6 * Math.sin(Math.PI * (i + 1) / (VOICE_BARS + 1));
    });
  }

  async function decodeVoice(src) {
    const buf = await (await fetch(src)).arrayBuffer();
    const Ctx = window.OfflineAudioContext || window.webkitOfflineAudioContext;
    if (!Ctx) throw new Error("sin audio");
    const audio = await new Ctx(1, 1, 44100).decodeAudioData(buf);
    const data = audio.getChannelData(0);
    const step = Math.max(1, Math.floor(data.length / VOICE_BARS));
    const peaks = [];
    for (let b = 0; b < VOICE_BARS; b++) {
      let sum = 0;
      for (let i = b * step; i < Math.min(data.length, (b + 1) * step); i++) sum += data[i] * data[i];
      peaks.push(Math.sqrt(sum / step));
    }
    const max = Math.max(...peaks, 0.0001);
    return { peaks: peaks.map((p) => 0.14 + (p / max) * 0.86), duration: audio.duration };
  }

  function buildVoicePlayer(src) {
    const el = document.createElement("div");
    el.className = "voice-player";
    el.innerHTML = `<button type="button" class="vp-play" aria-label="Reproducir nota de voz">${PLAY_ICON}</button>
      <div class="vp-body">
        <div class="vp-wave" role="slider" aria-label="Avanzar en la nota de voz" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" tabindex="0">
          ${placeholderPeaks(src).map((p) => `<span style="--h:${p.toFixed(3)}"></span>`).join("")}
        </div>
        <div class="vp-meta"><span class="vp-time">0:00</span><button type="button" class="vp-speed" aria-label="Velocidad">1×</button></div>
      </div>`;
    const audio = new Audio();
    audio.preload = "metadata";
    audio.src = src;
    audio.playerEl = el;
    const playBtn = el.querySelector(".vp-play");
    const wave = el.querySelector(".vp-wave");
    const bars = [...wave.children];
    const timeEl = el.querySelector(".vp-time");
    const speedBtn = el.querySelector(".vp-speed");
    let duration = 0;
    let speedIdx = 0;
    let raf = 0;

    const knownDuration = () => (Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : duration);
    const paint = () => {
      const total = knownDuration();
      const ratio = total ? Math.min(1, audio.currentTime / total) : 0;
      const lit = Math.round(ratio * VOICE_BARS);
      bars.forEach((b, i) => b.classList.toggle("on", i < lit));
      wave.setAttribute("aria-valuenow", String(Math.round(ratio * 100)));
      const playing = !audio.paused;
      timeEl.textContent = formatDuration((playing || audio.currentTime ? audio.currentTime : total) * 1000);
    };
    const loop = () => {
      paint();
      if (!audio.paused) raf = requestAnimationFrame(loop);
    };
    const setPlaying = (on) => {
      el.classList.toggle("is-playing", on);
      playBtn.innerHTML = on ? PAUSE_ICON : PLAY_ICON;
      playBtn.setAttribute("aria-label", on ? "Pausar nota de voz" : "Reproducir nota de voz");
    };

    audio.addEventListener("loadedmetadata", paint);
    audio.addEventListener("play", () => {
      if (playingVoice && playingVoice !== audio) playingVoice.pause();
      playingVoice = audio;
      setPlaying(true);
      cancelAnimationFrame(raf);
      loop();
    });
    audio.addEventListener("pause", () => {
      setPlaying(false);
      paint();
    });
    audio.addEventListener("ended", () => {
      audio.currentTime = 0;
      setPlaying(false);
      paint();
    });
    playBtn.addEventListener("click", () => (audio.paused ? audio.play().catch(() => {}) : audio.pause()));
    speedBtn.addEventListener("click", () => {
      speedIdx = (speedIdx + 1) % VOICE_SPEEDS.length;
      audio.playbackRate = VOICE_SPEEDS[speedIdx];
      speedBtn.textContent = `${String(VOICE_SPEEDS[speedIdx]).replace(".", ",")}×`;
    });
    const seek = (clientX) => {
      const total = knownDuration();
      if (!total) return;
      const rect = wave.getBoundingClientRect();
      audio.currentTime = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width)) * total;
      paint();
    };
    wave.addEventListener("pointerdown", (e) => {
      seek(e.clientX);
      wave.setPointerCapture?.(e.pointerId);
    });
    wave.addEventListener("pointermove", (e) => {
      if (e.buttons) seek(e.clientX);
    });
    wave.addEventListener("keydown", (e) => {
      const total = knownDuration();
      if (!total || !["ArrowLeft", "ArrowRight"].includes(e.key)) return;
      e.preventDefault();
      audio.currentTime = Math.max(0, Math.min(total, audio.currentTime + (e.key === "ArrowRight" ? 5 : -5)));
      paint();
    });

    decodeVoice(src)
      .then(({ peaks, duration: d }) => {
        duration = d;
        bars.forEach((b, i) => b.style.setProperty("--h", peaks[i].toFixed(3)));
        paint();
      })
      .catch(() => {});
    return el;
  }

  function _renderMediaElement(type, base64, mimetype) {
    const src = `data:${mimetype};base64,${base64}`;
    const mt = type;
    let el;
    if (mt === "image" || mt === "sticker") {
      el = document.createElement("img");
      el.src = src;
      el.className = "media-img";
      el.alt = mt;
      el.addEventListener("click", () => openLightbox(src, el));
    } else if (mt === "video") {
      el = document.createElement("video");
      el.src = src;
      el.controls = true;
      el.className = "media-video";
    } else if (mt === "audio" || mt === "ptt") {
      el = buildVoicePlayer(src);
    } else {
      el = document.createElement("a");
      el.href = src;
      el.download = `archivo.${mimetype.split("/")[1] || "bin"}`;
      el.textContent = "Descargar archivo";
      el.className = "media-download";
    }
    return el;
  }

  function buildMediaBubble(m, type, timeHtml) {
    const wrap = document.createElement("div");
    wrap.className = "msg " + (m.direction === "in" ? "in" : "out");

    const inner = document.createElement("div");
    inner.className = "media-wrap";
    const caption = mediaCaption(m.body);
    if (caption) {
      timeHtml = `<p class="media-caption">${escapeHtml(caption)}</p>${timeHtml}`;
    }
    if (m.transcript) {
      const isVoice = type === "audio" || type === "ptt";
      const text = isVoice ? `“${escapeHtml(m.transcript)}”` : `La IA ve: ${escapeHtml(m.transcript)}`;
      const title = isVoice ? "Transcripción de la nota de voz" : "Lo que la IA entendió de la imagen";
      timeHtml = `<p class="media-transcript" title="${title}">${text}</p>${timeHtml}`;
    }

    // Si ya tenemos resultado en caché, mostrar directamente sin spinner
    const cached = mediaCache.get(m.id);
    if (cached) {
      if (cached.ok) {
        const mt = cached.media_type || type;
        const isVoice = mt === "audio" || mt === "ptt";
        const el = (isVoice && voicePlayers.get(m.id)) || _renderMediaElement(mt, cached.base64, cached.mimetype);
        if (isVoice) voicePlayers.set(m.id, el);
        inner.appendChild(el);
      } else {
        // Fallido: mostrar ícono discreto sin texto alarmante
        const ph = document.createElement("div");
        ph.className = "media-placeholder failed";
        ph.innerHTML = `${mediaIcon(type)} <span class="media-type-label">${mediaLabel(type)}</span>`;
        inner.appendChild(ph);
      }
      inner.insertAdjacentHTML("beforeend", timeHtml);
      wrap.appendChild(inner);
      return wrap;
    }

    inner.innerHTML = `<div class="media-placeholder loading">${mediaIcon(type)} <span>${mediaLabel(type)}…</span></div>${timeHtml}`;
    wrap.appendChild(inner);

    const placeholder = inner.querySelector(".media-placeholder");
    const mediaUrl = `${API}/conversations/${m.conversation_id}/messages/${m.id}/media`;

    fetch(mediaUrl, { credentials: "include", headers: headers(false) })
      .then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(({ base64, media_type, mimetype }) => {
        mediaCache.set(m.id, { ok: true, base64, media_type: media_type || type, mimetype });
        const el = _renderMediaElement(media_type || type, base64, mimetype);
        if (el.classList.contains("voice-player")) voicePlayers.set(m.id, el);
        placeholder.replaceWith(el);
        keepPinned();
      })
      .catch(() => {
        mediaCache.set(m.id, { ok: false });
        placeholder.classList.remove("loading");
        placeholder.classList.add("failed");
        // Mostrar solo el ícono y tipo, sin texto de error alarmante
        placeholder.innerHTML = `${mediaIcon(type)} <span class="media-type-label">${mediaLabel(type)}</span>`;
      });

    return wrap;
  }

  function outboundTicks(status) {
    if (status === "pending") {
      return '<span class="ticks pending" title="Enviando"><svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><circle cx="8" cy="8" r="6.2" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M8 4.6V8l2.2 1.5" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg></span>';
    }
    if (status === "read") return '<span class="ticks read" title="Leído">✓✓</span>';
    if (status === "delivered") return '<span class="ticks delivered" title="Entregado">✓✓</span>';
    if (status === "failed") return '<span class="ticks failed" title="No se envió">!</span>';
    return '<span class="ticks sent" title="Enviado">✓</span>';
  }

  let renderedMsgs = { convId: null, ids: new Set(), bodies: new Set() };
  const pendingOut = [];
  const docFiles = new Map();

  function fileSizeLabel(bytes) {
    const kb = (Number(bytes) || 0) / 1024;
    return kb > 1024 ? `${(kb / 1024).toFixed(1).replace(".", ",")} MB` : `${Math.max(1, Math.round(kb))} KB`;
  }

  function docExtension(name) {
    const match = /\.([a-z0-9]{1,5})$/i.exec(name || "");
    return match ? match[1].toUpperCase() : "DOC";
  }

  const DOC_DOWNLOAD_ICON = '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" d="M12 4v11M7 10.5l5 5 5-5M5 20h14"/></svg>';

  function buildDocBubble(m, timeHtml) {
    const legacy = (m.body || "").startsWith("📄 ");
    const lines = (legacy ? m.body.slice(2) : mediaCaption(m.body)).trim().split("\n");
    const name = (lines[0] || "").trim() || "Documento";
    const caption = lines.slice(1).join("\n").trim();
    const ext = docExtension(name);
    const local = m.file || docFiles.get(m.id);
    const wrap = document.createElement("div");
    wrap.className = "msg doc-msg " + (m.direction === "in" ? "in" : "out");
    wrap.innerHTML = `<button type="button" class="doc-card" title="Abrir ${escapeHtml(name)}">
        <span class="doc-badge" data-ext="${escapeHtml(ext)}">${escapeHtml(ext.slice(0, 4))}</span>
        <span class="doc-info"><strong>${escapeHtml(name)}</strong><small>${escapeHtml([ext, local && fileSizeLabel(local.size)].filter(Boolean).join(" · "))}</small></span>
        <span class="doc-get">${DOC_DOWNLOAD_ICON}</span>
      </button>${caption ? `<p class="media-caption">${escapeHtml(caption)}</p>` : ""}${timeHtml}`;
    const card = wrap.querySelector(".doc-card");
    card.addEventListener("click", () => openDocument(m, name, card));
    return wrap;
  }

  async function openDocument(m, name, card) {
    let blob = m.file || docFiles.get(m.id);
    if (!blob) {
      if (!m.id || m.pending || card.classList.contains("is-loading")) return;
      card.classList.add("is-loading");
      try {
        const r = await fetch(`${API}/conversations/${m.conversation_id}/messages/${m.id}/media`, { credentials: "include", headers: headers(false) });
        if (!r.ok) throw new Error(String(r.status));
        const { base64, mimetype } = await r.json();
        const bin = atob(base64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        blob = new Blob([bytes], { type: mimetype || "application/octet-stream" });
        docFiles.set(m.id, blob);
        const small = card.querySelector("small");
        if (small) small.textContent = `${docExtension(name)} · ${fileSizeLabel(blob.size)}`;
      } catch {
        toast("No se pudo abrir el archivo. Pídele al cliente que lo vuelva a enviar.", { tone: "error" });
        return;
      } finally {
        card.classList.remove("is-loading");
      }
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  }

  function visiblePending(shown) {
    return pendingOut.filter((p) => {
      if (p.conversation_id !== state.activeId) return false;
      const since = new Date(p.created_at).getTime() - 15_000;
      return !shown.some((m) => m.direction === "out" && m.body === p.body && new Date(m.created_at).getTime() >= since);
    });
  }

  function keepPinned() {
    if (pinnedToBottom) messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function waStem(id) {
    return String(id || "").split(":", 1)[0];
  }

  const QUOTE_LABELS = { image: "📷 Foto", video: "🎥 Video", audio: "🎤 Nota de voz", ptt: "🎤 Nota de voz", sticker: "Sticker" };

  function quotePreview(body) {
    const text = (body || "").trim();
    if (text.startsWith("📄 ")) return text.split("\n")[0];
    const type = detectMediaType(text);
    if (!type) return text;
    const caption = mediaCaption(text);
    if (type === "document") return `📄 ${caption.split("\n")[0] || "Documento"}`;
    return [QUOTE_LABELS[type] || "Archivo", caption].filter(Boolean).join(" · ");
  }

  function quoteAuthor(m) {
    if (m.direction === "out") return "Tú";
    const conv = state.conversations.find((c) => c.id === m.conversation_id);
    return conv ? convTitle(conv) : "Cliente";
  }

  function buildQuote(m, byWid) {
    const qid = waStem(m.quoted_evolution_id);
    const orig = byWid.get(qid);
    const el = document.createElement("button");
    el.type = "button";
    el.className = `msg-quote${orig?.direction === "out" ? " is-mine" : ""}`;
    el.dataset.quote = qid;
    el.title = "Ir al mensaje";
    const who = orig ? quoteAuthor(orig) : "";
    const text = quotePreview(orig ? orig.body : m.quoted_body) || "Mensaje";
    el.innerHTML = `${who ? `<strong>${escapeHtml(who)}</strong>` : ""}<span>${escapeHtml(text)}</span>`;
    return el;
  }

  function canReplyTo(m) {
    return !!(state.canWrite && !m.pending && m.id && m.evolution_message_id);
  }

  function jumpToMessage(wid) {
    const target = [...messagesEl.querySelectorAll(".msg[data-wid]")].find((el) => el.dataset.wid === wid);
    if (!target) {
      toast("Ese mensaje es más antiguo y ya no está en este chat.", { tone: "info" });
      return;
    }
    target.scrollIntoView({ block: "center", behavior: prefersReducedMotion() ? "auto" : "smooth" });
    target.classList.remove("is-flash");
    void target.offsetWidth;
    target.classList.add("is-flash");
    setTimeout(() => target.classList.remove("is-flash"), 1600);
  }

  let replyTo = null;

  function startReply(m) {
    if (!canReplyTo(m)) return;
    replyTo = m;
    $("reply-bar-who").textContent = quoteAuthor(m);
    $("reply-bar-text").textContent = quotePreview(m.body) || "Mensaje";
    $("reply-bar").classList.toggle("is-mine", m.direction === "out");
    const bar = $("reply-bar");
    const wasHidden = bar.classList.contains("hidden");
    bar.classList.remove("hidden");
    if (wasHidden) animateIn(bar, { y: 8, duration: 180 });
    messageInput.focus();
  }

  function clearReply() {
    replyTo = null;
    $("reply-bar")?.classList.add("hidden");
  }

  let bubbleCache = { convId: null, map: new Map() };

  function renderMessages({ toBottom = false } = {}) {
    const sameChat = renderedMsgs.convId === state.activeId && renderedMsgs.ids.size > 0;
    const stick = toBottom || !sameChat || pinnedToBottom;
    const prevTop = messagesEl.scrollTop;
    const oldCache = bubbleCache.convId === state.activeId ? bubbleCache.map : new Map();
    const newCache = new Map();
    const nodes = [];
    const ids = new Set();
    const bodies = new Set();
    const arrived = [];
    let prevDay = "";
    let prevDir = "";
    const shown = dedupeMessages(state.messages);
    const byWid = new Map();
    for (const m of shown) if (m.evolution_message_id) byWid.set(waStem(m.evolution_message_id), m);
    const list = shown.slice();
    for (const p of visiblePending(shown)) {
      const at = Date.parse(p.created_at);
      const i = list.findIndex((m) => !m.pending && Date.parse(m.created_at) > at);
      list.splice(i < 0 ? list.length : i, 0, p);
    }
    for (const m of list) {
      const day = m.created_at ? new Date(m.created_at).toDateString() : prevDay;
      if (day && day !== prevDay) {
        const label = dayLabel(m.created_at);
        const sepKey = `sep|${day}`;
        let sep = oldCache.get(sepKey)?.sig === label ? oldCache.get(sepKey).el : null;
        if (!sep) {
          sep = document.createElement("div");
          sep.className = "day-sep";
          sep.innerHTML = `<span>${escapeHtml(label)}</span>`;
        }
        newCache.set(sepKey, { sig: label, el: sep });
        nodes.push(sep);
        prevDir = "";
      }
      prevDay = day;
      const idKey = m.id || `${m.body}|${m.created_at}`;
      const bodyKey = `${m.direction}|${m.body}`;
      const isNew = sameChat && !renderedMsgs.ids.has(idKey) && !renderedMsgs.bodies.has(bodyKey);
      ids.add(idKey);
      bodies.add(bodyKey);
      const dir = m.direction === "in" ? "in" : "out";
      const orig = m.quoted_evolution_id ? byWid.get(waStem(m.quoted_evolution_id)) : null;
      const sig = JSON.stringify([
        m.direction, m.source, m.body, m.transcript, m.status, m.created_at, !!m.pending,
        m.evolution_message_id, m.quoted_evolution_id, m.quoted_body, orig?.direction, orig?.body, canReplyTo(m),
      ]);
      const cached = oldCache.get(idKey);
      if (cached && cached.sig === sig) {
        cached.el.classList.toggle("tail", dir !== prevDir);
        prevDir = dir;
        newCache.set(idKey, cached);
        nodes.push(cached.el);
        continue;
      }
      const ticks = m.direction === "out" ? outboundTicks(m.status) : "";
      const byAi = m.direction === "out" && (m.source === "ai" || m.source === "bot");
      const timeHtml = `<span class="time" title="${escapeHtml(formatTime(m.created_at))}">${byAi ? '<span class="msg-ai">IA</span>' : ""}${formatClock(m.created_at)}${ticks}</span>`;
      const mediaType = detectMediaType(m.body);

      let div;
      if (mediaType === "document" || (m.body || "").startsWith("📄 ")) {
        div = buildDocBubble(m, timeHtml);
      } else if (mediaType && m.id) {
        div = buildMediaBubble(m, mediaType, timeHtml);
      } else {
        div = document.createElement("div");
        div.className = "msg " + (m.direction === "in" ? "in" : "out");
        const caption = m.body && !detectMediaType(m.body) ? escapeHtml(m.body) : escapeHtml(m.body);
        div.innerHTML = `<span class="msg-text">${caption}</span>${timeHtml}`;
      }
      if (m.evolution_message_id) div.dataset.wid = waStem(m.evolution_message_id);
      if (m.quoted_evolution_id) div.prepend(buildQuote(m, byWid));
      if (canReplyTo(m)) {
        div.dataset.mid = m.id;
        div.insertAdjacentHTML(
          "beforeend",
          '<button type="button" class="msg-reply-btn" aria-label="Responder" title="Responder"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M10 7 5 12l5 5M5 12h9a5 5 0 0 1 5 5v1"/></svg></button>',
        );
      }
      if (m.pending) {
        div.classList.add(m.status === "failed" ? "is-failed" : "is-pending");
        div.dataset.pending = m.id;
        if (m.status === "failed") div.title = "No se envió. Toca para reintentar.";
      }
      if (dir !== prevDir) div.classList.add("tail");
      prevDir = dir;
      newCache.set(idKey, { sig, el: div });
      nodes.push(div);
      if (isNew) arrived.push({ div, inbound: m.direction === "in" });
    }
    nodes.forEach((node, i) => {
      if (messagesEl.children[i] !== node) messagesEl.insertBefore(node, messagesEl.children[i] || null);
    });
    while (messagesEl.children.length > nodes.length) messagesEl.lastElementChild.remove();
    bubbleCache = { convId: state.activeId, map: newCache };
    renderedMsgs = { convId: state.activeId, ids, bodies };
    if (playingVoice && !messagesEl.contains(playingVoice.playerEl)) playingVoice.pause();
    pinnedToBottom = stick;
    messagesEl.scrollTop = stick ? messagesEl.scrollHeight : prevTop;
    if (arrived.length <= 4) {
      arrived.forEach(({ div, inbound }, i) =>
        animateIn(div, {
          y: 10,
          scale: 0.96,
          duration: 260,
          delay: i * 50,
          origin: inbound ? "bottom left" : "bottom right",
        })
      );
    }
  }

  // —— Resultados: lo que la IA le generó al negocio ——

  const RESULTS_REFRESH_MS = 60_000;
  let resultsLoadedAt = 0;
  let resultsEditingTicket = false;

  function formatCop(amount) {
    return "$" + Math.round(Number(amount) || 0).toLocaleString("es-CO");
  }

  function pluralEs(n, one, many) {
    return `${Number(n || 0).toLocaleString("es-CO")} ${n === 1 ? one : many}`;
  }

  function formatMultiple(value) {
    return String(value).replace(".", ",").replace(/,0$/, "");
  }

  function resultsHeadlineHtml(month, ticket, hasActivity) {
    if (month.revenue_cop) {
      return `<strong class="results-money">${formatCop(month.revenue_cop)}</strong>
        <span class="results-note">en citas que agendó la IA (${pluralEs(month.ai_appointments, "cita", "citas")} × ${formatCop(ticket)})</span>`;
    }
    if (month.ai_appointments) {
      return `<strong class="results-money">${pluralEs(month.ai_appointments, "cita", "citas")}</strong>
        <span class="results-note">agendadas por la IA este mes</span>`;
    }
    if (hasActivity) {
      return `<strong class="results-money">${pluralEs(month.ai_replies, "mensaje", "mensajes")}</strong>
        <span class="results-note">respondidos por la IA este mes</span>`;
    }
    return `<strong class="results-money results-money-empty">Aquí verás lo que la IA hace por ti</strong>
      <span class="results-note">Citas que agenda, mensajes que responde y cuánta plata te genera, mes a mes.</span>`;
  }

  function resultsHasActivity(data) {
    const month = data?.month || {};
    const total = data?.all_time || {};
    return !!(month.ai_appointments || month.ai_replies || total.ai_appointments || total.ai_replies);
  }

  function resultsTicketHtml(ticket, hasAppointments) {
    const isOwner = state.canManageGlobal;
    if (!hasAppointments && !ticket) return "";
    if (isOwner && (!ticket || resultsEditingTicket)) {
      return `<form class="results-ticket">
        <label>
          <span>¿Cuánto vale en promedio un servicio?</span>
          <span class="results-ticket-hint">Así convertimos las citas de la IA en plata.</span>
          <input name="ticket" inputmode="numeric" maxlength="12" placeholder="30.000" value="${ticket ? escapeHtml(Number(ticket).toLocaleString("es-CO")) : ""}" />
        </label>
        <button type="submit" class="btn primary small">Guardar</button>
        ${resultsEditingTicket ? '<button type="button" class="btn ghost small" data-results-cancel>Cancelar</button>' : ""}
        <p class="results-ticket-status"></p>
      </form>`;
    }
    if (isOwner) {
      return `<button type="button" class="results-link" data-results-edit>Valor promedio del servicio: ${formatCop(ticket)} · Cambiar</button>`;
    }
    if (!ticket) {
      return '<p class="results-fine">El dueño puede poner el valor promedio del servicio para ver la plata generada.</p>';
    }
    return "";
  }

  function resultsCardHtml(data) {
    const month = data.month || {};
    const total = data.all_time || {};
    const ticket = data.avg_ticket_cop;
    const hasActivity = resultsHasActivity(data);
    const hasAppointments = !!(month.ai_appointments || total.ai_appointments);
    const roi = month.roi_multiple >= 1 ? `<span class="results-roi">${formatMultiple(month.roi_multiple)}× tu plan</span>` : "";

    let totalLine = "";
    const sameAsMonth =
      (total.ai_appointments || 0) <= (month.ai_appointments || 0) && (total.ai_replies || 0) <= (month.ai_replies || 0);
    if (sameAsMonth) {
      totalLine = "";
    } else if (total.revenue_cop) {
      totalLine = `Desde que usas Omitel: <strong>${formatCop(total.revenue_cop)}</strong> en ${pluralEs(data.months_active, "mes", "meses")}`;
      if (data.plan_price_cop && data.months_active) {
        const perMonth = total.revenue_cop / data.months_active / data.plan_price_cop;
        if (perMonth >= 1) totalLine += ` · ${formatMultiple(perMonth.toFixed(1))} veces lo que pagas al mes`;
      }
    } else if (total.ai_appointments) {
      totalLine = `Desde que usas Omitel: <strong>${pluralEs(total.ai_appointments, "cita agendada", "citas agendadas")}</strong> por la IA`;
    }
    const hours = month.hours_saved >= 1 ? ` · ≈ ${pluralEs(month.hours_saved, "hora", "horas")} de trabajo ahorradas` : "";

    return `<section class="results-card" aria-label="Resultados de Omitel">
      <div class="results-head">
        <span class="results-kicker">Lo que Omitel hizo por ti en ${escapeHtml(data.month_name || "este mes")}</span>
        ${roi}
      </div>
      <div class="results-headline">${resultsHeadlineHtml(month, ticket, hasActivity)}</div>
      ${hasActivity ? `<div class="results-stats">
        <div><strong>${Number(month.ai_appointments || 0).toLocaleString("es-CO")}</strong><span>citas agendadas por la IA</span></div>
        <div><strong>${Number(month.after_hours_appointments || 0).toLocaleString("es-CO")}</strong><span>fuera de tu horario</span></div>
        <div><strong>${Number(month.ai_replies || 0).toLocaleString("es-CO")}</strong><span>mensajes respondidos</span></div>
        <div><strong>${Number(month.clients_attended || 0).toLocaleString("es-CO")}</strong><span>clientes atendidos</span></div>
      </div>` : ""}
      ${totalLine || hours ? `<p class="results-total">${totalLine}${totalLine ? hours : hours.replace(/^ · /, "")}</p>` : ""}
      ${resultsTicketHtml(ticket, hasAppointments)}
      ${hasActivity ? '<p class="results-fine">Solo contamos las citas que agendó la IA y siguen en tu agenda.</p>' : ""}
    </section>`;
  }

  function renderResults() {
    const data = state.results;
    const show = !!(data && resultsHasActivity(data));
    document.querySelectorAll("#appointments-panel .results-slot").forEach((slot) => {
      slot.classList.toggle("hidden", !show);
      slot.innerHTML = show ? resultsCardHtml(data) : "";
    });
  }

  async function loadResults(force = false) {
    if (!force && state.results && Date.now() - resultsLoadedAt < RESULTS_REFRESH_MS) {
      renderResults();
      return;
    }
    try {
      state.results = await api("/results");
      resultsLoadedAt = Date.now();
    } catch (err) {
      devWarn("No se pudieron cargar los resultados", err);
    }
    renderResults();
  }

  async function saveResultsTicket(form) {
    const status = form.querySelector(".results-ticket-status");
    const digits = String(form.querySelector("input[name=ticket]")?.value || "").replace(/\D/g, "");
    if (!digits) {
      status.textContent = "Escribe el valor, por ejemplo 30.000";
      return;
    }
    status.textContent = "Guardando…";
    try {
      state.results = await api("/results/settings", {
        method: "PUT",
        body: JSON.stringify({ avg_ticket_cop: Number(digits) }),
      });
      resultsLoadedAt = Date.now();
      resultsEditingTicket = false;
      renderResults();
    } catch (err) {
      status.textContent = err.message || "No se pudo guardar";
    }
  }

  document.addEventListener("submit", (e) => {
    const form = e.target.closest?.(".results-ticket");
    if (!form) return;
    e.preventDefault();
    saveResultsTicket(form);
  });

  document.addEventListener("click", (e) => {
    if (e.target.closest?.("[data-results-edit]")) {
      const slot = e.target.closest(".results-slot");
      resultsEditingTicket = true;
      renderResults();
      slot?.querySelector(".results-ticket input")?.focus();
    } else if (e.target.closest?.("[data-results-cancel]")) {
      resultsEditingTicket = false;
      renderResults();
    }
  });

  const MODE_PANELS = {
    ai: "ai-setup-panel",
    appointments: "appointments-panel",
    inventory: "inventory-panel",
    orders: "orders-panel",
    quotes: "quotes-panel",
  };

  function switchPanelMode(mode) {
    const changed = state.panelMode !== mode;
    state.panelMode = mode;
    const isChats = mode === "chats";
    const isAppointments = mode === "appointments";
    const isInventory = mode === "inventory";
    const isOrders = mode === "orders";
    const isQuotes = mode === "quotes";
    const isAi = mode === "ai";

    $("mode-chats").classList.toggle("active", isChats);
    $("mode-orders").classList.toggle("active", isOrders);
    $("mode-quotes").classList.toggle("active", isQuotes);
    $("mode-appointments").classList.toggle("active", isAppointments);
    $("mode-inventory").classList.toggle("active", isInventory);
    $("mode-ai").classList.toggle("active", isAi);
    $("sidebar-chats").classList.toggle("hidden", !isChats);
    $("chat-area").classList.toggle("ai-setup-mode", isAi);
    $("chat-area").classList.toggle("appointments-mode", isAppointments || isInventory || isOrders || isQuotes);
    $("ai-setup-panel").classList.toggle("hidden", !isAi);
    $("appointments-panel").classList.toggle("hidden", !isAppointments);
    $("inventory-panel").classList.toggle("hidden", !isInventory);
    $("orders-panel").classList.toggle("hidden", !isOrders);
    $("quotes-panel").classList.toggle("hidden", !isQuotes);

    if (isChats) {
      if (state.activeId) {
        emptyChat.classList.add("hidden");
        activeChat.classList.remove("hidden");
      } else {
        emptyChat.classList.remove("hidden");
        activeChat.classList.add("hidden");
      }
    } else {
      emptyChat.classList.add("hidden");
      activeChat.classList.add("hidden");
      if (isAi) {
        if (changed && isPhoneLayout()) closeAiPane();
        loadAiSetupPanel();
      }
      if (isInventory) loadInventoryPanel();
      if (isOrders) {
        if (changed) {
          ordersAutoPane = true;
          if (!state.orders) openSplitPane($("orders-panel"), "ready", { animate: false });
          else pickOrdersPane();
        }
        loadOrders();
      }
      if (isAppointments) {
        if (changed) openSplitPane($("appointments-panel"), "agenda", { animate: false });
        loadAppointmentsPanel();
        loadResults();
      }
      if (isQuotes) {
        if (changed) openSplitPane($("quotes-panel"), quotesAllowed() ? "nueva" : "locked", { animate: false });
        loadQuotesPanel();
      }
    }
    renderQuickShortcuts();
    renderStatusStrip();
    if (changed) {
      if (isChats) {
        animateIn($("sidebar-chats"), { y: 6, duration: 220 });
        if (!isPhoneLayout()) animateIn(state.activeId ? activeChat : emptyChat, { y: 6, duration: 220 });
      } else {
        animateIn($(MODE_PANELS[mode]), { y: 8, duration: 240 });
      }
    }
  }

  function isoToTimeInput(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    const h = String(d.getHours()).padStart(2, "0");
    const m = String(d.getMinutes()).padStart(2, "0");
    return `${h}:${m}`;
  }

  function formatDateISO(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function parseDateISO(value) {
    const [y, m, d] = String(value || "").split("-").map(Number);
    if (!y || !m || !d) return new Date();
    return new Date(y, m - 1, d);
  }

  function shiftDateISO(iso, days) {
    const d = parseDateISO(iso);
    d.setDate(d.getDate() + days);
    return formatDateISO(d);
  }

  function formatDayLabel(iso) {
    return parseDateISO(iso).toLocaleDateString("es-CO", {
      weekday: "long",
      day: "numeric",
      month: "long",
    });
  }

  function setAppointmentsStatus(msg, isError = false) {
    const el = $("appointments-load-status");
    if (!el) return;
    el.textContent = msg || "";
    el.classList.toggle("error", Boolean(isError && msg));
  }

  function setScheduleStatus(text) {
    setStatusText("schedule-save-status", text);
  }

  function hideAppointmentModal() {
    $("appointment-modal")?.classList.add("hidden");
    $("appointment-form-error")?.classList.add("hidden");
    state.appointmentModalConversationId = null;
  }

  function showCalendarModal() {
    $("calendar-modal")?.classList.remove("hidden");
  }

  function hideCalendarModal() {
    $("calendar-modal")?.classList.add("hidden");
  }

  function showAppointmentFormError(msg) {
    const el = $("appointment-form-error");
    if (!el) return;
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  function fillScheduleForm(schedule) {
    if (!schedule) return;
    if ($("schedule-open")) $("schedule-open").value = schedule.open_time || "08:00";
    if ($("schedule-close")) $("schedule-close").value = schedule.close_time || "18:00";
    if ($("schedule-slot-minutes")) {
      $("schedule-slot-minutes").value = String(schedule.slot_minutes || 60);
    }
    if ($("schedule-break-start")) $("schedule-break-start").value = schedule.break_start || "";
    if ($("schedule-break-end")) $("schedule-break-end").value = schedule.break_end || "";
    state.onboarding.bookingEnabled = !!schedule.ai_booking_enabled;
    state.onboarding.bookingAllowed = schedule.ai_booking_allowed !== false;
    renderOnboarding();
    const bookingBox = $("schedule-ai-booking");
    if (bookingBox) {
      const allowed = schedule.ai_booking_allowed !== false;
      bookingBox.checked = allowed && !!schedule.ai_booking_enabled;
      bookingBox.disabled = !allowed;
      bookingBox.title = allowed ? "" : "Tu plan no incluye que la IA agende citas. Escríbenos para activarlo.";
    }
    if ($("schedule-staff-label") && schedule.staff_label !== undefined) {
      $("schedule-staff-label").value = schedule.staff_label || "";
    }
    renderBookingOffHint();
  }

  function renderBookingOffHint() {
    const box = $("schedule-ai-booking");
    const off = !!box && !box.disabled && !box.checked && (state.staff || []).length > 0;
    $("schedule-ai-off")?.classList.toggle("hidden", !off);
    renderAppointmentsRows();
  }

  function renderAppointmentsRows() {
    const panel = $("appointments-panel");
    const open = $("schedule-open")?.value;
    const close = $("schedule-close")?.value;
    const minutes = $("schedule-slot-minutes")?.value;
    const breakStart = $("schedule-break-start")?.value;
    const breakEnd = $("schedule-break-end")?.value;
    const lunch = breakStart && breakEnd ? ` · almuerzo ${breakStart}–${breakEnd}` : "";
    const booking = $("schedule-ai-booking");
    const aiBooks = !!booking?.checked;
    setSplitRow(
      panel,
      "horario",
      `${open}–${close}${lunch} · citas de ${minutes} min${aiBooks ? " · la IA agenda" : ""}`,
      aiBooks ? "ok" : "",
    );
    const team = state.staff || [];
    setSplitRow(panel, "equipo", team.length ? `${team.length} ${team.length === 1 ? "persona" : "personas"}` : "Una sola agenda");
    const day = state.appointmentsDay;
    if (day && state.appointmentsDate) {
      const busy = (day.appointments || []).length;
      const upcoming = state.appointmentsScope === "upcoming";
      const isToday = state.appointmentsDate === formatDateISO(new Date());
      const when = upcoming ? "Próximas" : isToday ? "Hoy" : formatDayLabel(state.appointmentsDate);
      setSplitRow(panel, "agenda", `${when} · ${busy ? `${busy} ${busy === 1 ? "cita" : "citas"}` : "sin citas"}`, busy ? "count" : "", busy);
    }
  }

  const WEEKDAY_SHORT = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"];

  function describeWorkDays(days) {
    const sorted = [...(days || [])].sort((a, b) => a - b);
    if (sorted.length === 7) return "Todos los días";
    const runs = [];
    sorted.forEach((d) => {
      const last = runs[runs.length - 1];
      if (last && d === last[1] + 1) last[1] = d;
      else runs.push([d, d]);
    });
    return runs
      .map(([a, b]) => {
        if (a === b) return WEEKDAY_SHORT[a];
        if (b === a + 1) return `${WEEKDAY_SHORT[a]}, ${WEEKDAY_SHORT[b]}`;
        return `${WEEKDAY_SHORT[a]}–${WEEKDAY_SHORT[b]}`;
      })
      .join(", ");
  }

  function describeStaffHours(member) {
    if (!member.start_time && !member.end_time) return "horario del negocio";
    return `${member.start_time || "apertura"}–${member.end_time || "cierre"}`;
  }

  function renderStaffList() {
    const list = $("staff-list");
    if (!list) return;
    const canEdit = !!state.canManageGlobal;
    $("staff-add-btn")?.classList.toggle("hidden", !canEdit);
    if (!state.staff.length) {
      list.innerHTML =
        '<li class="muted staff-empty">Sin equipo: todas las citas van a una sola agenda.</li>';
      return;
    }
    list.innerHTML = state.staff
      .map((m) => {
        const tags = [
          !m.is_active ? '<span class="staff-tag staff-tag-off">No disponible</span>' : "",
          m.phone ? '<span class="staff-tag" title="Recibe aviso de sus citas por WhatsApp">Aviso</span>' : "",
          m.meeting_url ? '<span class="staff-tag" title="Sus citas reciben este enlace">Enlace</span>' : "",
          m.upcoming_count
            ? `<span class="staff-tag">${m.upcoming_count} cita${m.upcoming_count === 1 ? "" : "s"}</span>`
            : "",
        ].join("");
        return `<li class="staff-item${m.is_active ? "" : " staff-item-off"}" data-staff-id="${escapeHtml(m.id)}"
            ${canEdit ? 'role="button" tabindex="0"' : ""}>
          <span class="staff-avatar" aria-hidden="true">${escapeHtml((m.name || "?").charAt(0).toUpperCase())}</span>
          <span class="staff-info">
            <strong>${escapeHtml(m.name)}</strong>
            <span class="muted small">${escapeHtml(describeWorkDays(m.work_days))} · ${escapeHtml(describeStaffHours(m))}</span>
          </span>
          <span class="staff-tags">${tags}</span>
        </li>`;
      })
      .join("");
    if (!canEdit) return;
    list.querySelectorAll(".staff-item").forEach((el) => {
      const open = () => openStaffModal(state.staff.find((m) => m.id === el.getAttribute("data-staff-id")));
      el.addEventListener("click", open);
      el.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          open();
        }
      });
    });
  }

  async function loadStaff() {
    try {
      state.staff = await api("/appointments/staff");
    } catch (err) {
      state.staff = [];
      setScheduleStatus(err.message);
    }
    renderStaffList();
    renderBookingOffHint();
  }

  function renderScopeTabs() {
    document.querySelectorAll("#appointments-scope [data-scope]").forEach((btn) => {
      const active = btn.getAttribute("data-scope") === state.appointmentsScope;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelector(".appointments-day-head")?.classList.toggle(
      "is-upcoming",
      state.appointmentsScope === "upcoming",
    );
  }

  function renderStaffChips(dayPayload) {
    const box = $("appointments-staff-chips");
    if (!box) return;
    const team = dayPayload?.staff || [];
    box.classList.toggle("hidden", !team.length);
    if (!team.length) {
      box.innerHTML = "";
      return;
    }
    const allActive = !state.appointmentsStaffId;
    const chips = [
      `<button type="button" role="tab" aria-selected="${allActive}" data-staff-id=""
        class="appointments-staff-chip${allActive ? " active" : ""}">Todas</button>`,
      ...team.map((m) => {
        const active = m.id === state.appointmentsStaffId;
        return `<button type="button" role="tab" aria-selected="${active}" data-staff-id="${escapeHtml(m.id)}"
          class="appointments-staff-chip${active ? " active" : ""}${m.is_active ? "" : " off"}"
          title="${m.is_active ? "" : "No disponible para citas nuevas"}">${escapeHtml(m.name)}</button>`;
      }),
    ];
    box.innerHTML = chips.join("");
    box.querySelectorAll(".appointments-staff-chip").forEach((el) => {
      el.addEventListener("click", () => {
        const nextId = el.getAttribute("data-staff-id") || null;
        if (nextId === (state.appointmentsStaffId || null)) return;
        state.appointmentsStaffId = nextId;
        paintStaffChipSelection();
        loadAppointmentsAgenda();
      });
    });
  }

  function paintStaffChipSelection() {
    const box = $("appointments-staff-chips");
    if (!box) return;
    box.querySelectorAll(".appointments-staff-chip").forEach((el) => {
      const active = (el.getAttribute("data-staff-id") || null) === (state.appointmentsStaffId || null);
      el.classList.toggle("active", active);
      el.setAttribute("aria-selected", active ? "true" : "false");
    });
  }

  let stopAgendaSkeleton = () => {};

  function startAgendaSkeleton(list) {
    stopAgendaSkeleton();
    const stop = showSkeleton(list, "list", 5);
    stopAgendaSkeleton = stop;
    return () => {
      stop();
      if (stopAgendaSkeleton === stop) stopAgendaSkeleton = () => {};
    };
  }

  function agendaLoadCurrent(seq, scope, iso) {
    if (state.appointmentsLoadSeq !== seq || state.appointmentsScope !== scope) return false;
    return scope !== "day" || state.appointmentsDate === iso;
  }

  async function apiAgenda(path) {
    try {
      return await api(path);
    } catch (err) {
      if (!(err.status >= 500)) throw err;
      await new Promise((resolve) => setTimeout(resolve, 400));
      return api(path);
    }
  }

  function showAgendaLoadError() {
    const list = $("appointments-slot-list");
    if (list) {
      list.innerHTML = `<li class="appointments-empty-state appointments-load-error">
        <strong>No se pudo cargar la agenda</strong>
        <span class="muted">Intenta de nuevo en unos segundos.</span>
        <button type="button" class="btn ghost small" data-appointments-retry>Reintentar</button>
      </li>`;
    }
    setAppointmentsStatus("");
  }

  function meetingLinkHtml(url) {
    const href = String(url || "").trim();
    if (!/^https?:\/\//i.test(href)) return "";
    return `<a class="appointments-join" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">Unirse</a>`;
  }

  function meetingRowHtml(appointment, { showDate = false } = {}) {
    const time = `${escapeHtml(appointment.start || "")} – ${escapeHtml(appointment.end || "")}`;
    const who = escapeHtml(appointment.client_name || "Cliente");
    const host = appointment.staff_name ? `Con ${escapeHtml(appointment.staff_name)}` : "";
    const date = showDate && appointment.date ? formatDayLabel(appointment.date) : "";
    const meta = [date, host].filter(Boolean).join(" · ");
    const notes = appointment.notes
      ? `<span class="appointments-meeting-notes">${escapeHtml(appointment.notes)}</span>`
      : "";
    return `<li class="appointments-meeting" data-appointment-id="${escapeHtml(appointment.id)}" role="button" tabindex="0">
      <span class="appointments-slot-time">${time}</span>
      <div>
        <span class="appointments-meeting-who">${who}</span>
        ${meta ? `<span class="appointments-meeting-meta">${meta}</span>` : ""}
        ${notes}
      </div>
      ${meetingLinkHtml(appointment.meeting_url)}
    </li>`;
  }

  function freeSlotHtml(slot) {
    const time = `${escapeHtml(slot.start)} – ${escapeHtml(slot.end)}`;
    const free = Number(slot.free_count || 0);
    const people = free > 1 ? `Libre · ${free} personas` : "Libre";
    return `<li class="appointments-slot appointments-slot-free" data-slot-start="${escapeHtml(slot.start)}" data-slot-end="${escapeHtml(slot.end)}" role="button" tabindex="0">
      <span class="appointments-slot-time">${time}</span>
      <div class="appointments-slot-meta"><span class="appointments-slot-status">${people}<span class="appointments-slot-add" aria-hidden="true">+ Agendar</span></span></div>
    </li>`;
  }

  function bindAgendaRows(list, appointments) {
    const openRow = (el) => {
      const appointmentId = el.getAttribute("data-appointment-id");
      if (appointmentId) {
        const appt = appointments.find((a) => a && a.id === appointmentId);
        openAppointmentModal({ appointment: appt });
        return;
      }
      openAppointmentModal({
        start: el.getAttribute("data-slot-start"),
        end: el.getAttribute("data-slot-end"),
        staffId: state.appointmentsStaffId || "",
      });
    };
    list.querySelectorAll(".appointments-meeting, .appointments-slot").forEach((el) => {
      el.addEventListener("click", (event) => {
        if (event.target.closest(".appointments-join")) return;
        openRow(el);
      });
      el.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          openRow(el);
        }
      });
    });
  }

  function renderAppointmentsAgenda(payload) {
    const list = $("appointments-slot-list");
    if (!list) return;
    const appointments = payload?.appointments || [];
    const upcoming = state.appointmentsScope === "upcoming";
    const who = (payload?.staff || []).find((m) => m.id === state.appointmentsStaffId);
    const parts = [];

    if (!appointments.length) {
      const title = upcoming
        ? "No hay citas próximas"
        : state.appointmentsDate === formatDateISO(new Date())
          ? "Hoy no hay citas"
          : "Este día no hay citas";
      const detail = who
        ? `${who.name} no tiene citas en esta vista.`
        : "Cuando se agende una, aparece aquí y queda asignada sola.";
      parts.push(`<li class="appointments-empty-state"><strong>${escapeHtml(title)}</strong><span class="muted">${escapeHtml(detail)}</span></li>`);
    } else if (upcoming) {
      let lastDate = "";
      appointments.forEach((appointment) => {
        if (appointment.date && appointment.date !== lastDate) {
          lastDate = appointment.date;
          parts.push(`<li class="appointments-day-group">${escapeHtml(formatDayLabel(appointment.date))}</li>`);
        }
        parts.push(meetingRowHtml(appointment));
      });
    } else {
      parts.push('<li class="appointments-section-label">Citas</li>');
      appointments.forEach((appointment) => parts.push(meetingRowHtml(appointment)));
    }

    if (!upcoming) {
      const free = (payload?.slots || []).filter((slot) => slot.status === "free");
      if (payload?.off_day && who) {
        parts.push(`<li class="muted appointments-empty">${escapeHtml(who.name)} no trabaja este día.</li>`);
      } else if (free.length) {
        parts.push('<li class="appointments-section-label">Horarios libres</li>');
        free.forEach((slot) => parts.push(freeSlotHtml(slot)));
      } else if (!appointments.length) {
        parts.push('<li class="muted appointments-empty">No hay bloques libres este día. Ajusta el horario del negocio.</li>');
      }
    }

    list.innerHTML = parts.join("");
    bindAgendaRows(list, appointments);
  }

  async function loadAppointmentsDay(iso) {
    state.appointmentsScope = "day";
    state.appointmentsDate = iso;
    renderScopeTabs();
    const label = $("appointments-today-label");
    const heading = $("appointments-day-heading");
    if (label) label.textContent = formatDayLabel(iso);
    if (heading) {
      const todayIso = formatDateISO(new Date());
      heading.textContent = iso === todayIso ? "Hoy" : "Agenda";
    }
    if ($("appointment-date")) $("appointment-date").value = iso;

    const list = $("appointments-slot-list");
    const seq = ++state.appointmentsLoadSeq;
    const staffId = state.appointmentsStaffId;
    const stopSkel = startAgendaSkeleton(list);
    setAppointmentsStatus("");

    try {
      const staffParam = staffId ? `&staff_id=${encodeURIComponent(staffId)}` : "";
      const day = await apiAgenda(`/appointments/day?day=${encodeURIComponent(iso)}${staffParam}`);
      stopSkel();
      if (!agendaLoadCurrent(seq, "day", iso)) return;
      state.appointmentsDay = day;
      state.appointmentsStaffId = day.staff_id || null;
      renderStaffChips(day);
      renderAppointmentsAgenda(day);
      renderAppointmentsRows();
    } catch (err) {
      stopSkel();
      if (!agendaLoadCurrent(seq, "day", iso)) return;
      showAgendaLoadError();
    }
  }

  async function loadUpcomingAppointments() {
    state.appointmentsScope = "upcoming";
    renderScopeTabs();
    const label = $("appointments-today-label");
    const heading = $("appointments-day-heading");
    if (heading) heading.textContent = "Próximas";
    if (label) label.textContent = "Las que siguen, asignadas a quien las atiende.";

    const list = $("appointments-slot-list");
    const seq = ++state.appointmentsLoadSeq;
    const staffId = state.appointmentsStaffId;
    const stopSkel = startAgendaSkeleton(list);
    setAppointmentsStatus("");
    try {
      const staffParam = staffId ? `?staff_id=${encodeURIComponent(staffId)}` : "";
      const upcoming = await apiAgenda(`/appointments/upcoming${staffParam}`);
      stopSkel();
      if (!agendaLoadCurrent(seq, "upcoming")) return;
      state.appointmentsDay = { ...(state.appointmentsDay || {}), ...upcoming, slots: [] };
      state.appointmentsStaffId = upcoming.staff_id || null;
      renderStaffChips(upcoming);
      renderAppointmentsAgenda(upcoming);
      renderAppointmentsRows();
    } catch (err) {
      stopSkel();
      if (!agendaLoadCurrent(seq, "upcoming")) return;
      showAgendaLoadError();
    }
  }

  function loadAppointmentsAgenda() {
    if (state.appointmentsScope === "upcoming") return loadUpcomingAppointments();
    return loadAppointmentsDay(state.appointmentsDate || formatDateISO(new Date()));
  }

  async function loadAppointmentsPanel() {
    setScheduleStatus("");
    if (!state.appointmentsDate) {
      state.appointmentsDate = formatDateISO(new Date());
    }
    try {
      const schedule = await api("/appointments/schedule");
      fillScheduleForm(schedule);
    } catch (err) {
      setScheduleStatus(err.message);
    }
    await Promise.all([loadStaff(), loadAppointmentsAgenda(), loadAppointmentCalendar()]);
  }

  function renderAppointmentCalendar() {
    const calendar = state.appointmentCalendar || {};
    const connected = !!calendar.connected;
    const allowed = calendar.allowed !== false && state.subscription?.google_calendar_allowed !== false;
    const account = $("calendar-account");
    if (account) {
      account.textContent = !allowed
        ? "Conectar Google va en el plan Pro."
        : connected
          ? `Conectado como ${calendar.email || "tu cuenta de Google"}. Las citas quedan en el calendario Citas de tu Google.`
          : calendar.available === false
            ? "Google no está configurado en este servidor."
            : "Todavía no está conectado.";
    }
    $("calendar-intro")?.classList.toggle("hidden", !allowed);
    $("calendar-connect-btn")?.classList.toggle("hidden", !allowed || connected || calendar.available === false);
    $("calendar-plan-btn")?.classList.toggle("hidden", allowed);
    $("calendar-disconnect-btn")?.classList.toggle("hidden", !connected);
    $("calendar-meet-row")?.classList.toggle("hidden", !connected);
    if ($("calendar-meet")) $("calendar-meet").checked = !!calendar.meet;
    const ownerOnly = !state.canManageGlobal;
    if ($("calendar-connect-btn")) $("calendar-connect-btn").disabled = ownerOnly;
    if ($("calendar-disconnect-btn")) $("calendar-disconnect-btn").disabled = ownerOnly;
    if ($("calendar-meet")) $("calendar-meet").disabled = ownerOnly || !connected;
    const googleBtn = $("agenda-google-btn");
    if (googleBtn) {
      googleBtn.classList.toggle("is-on", connected);
      const googleLabel = googleBtn.querySelector("[data-google-label]");
      if (googleLabel) googleLabel.textContent = connected ? "Google · listo" : "Google";
      const googleHint = !allowed
        ? "Conectar Google va en el plan Pro"
        : connected
          ? `Conectado como ${calendar.email || "tu cuenta de Google"}`
          : "Poner las citas en tu Google";
      googleBtn.title = googleHint;
      googleBtn.setAttribute("aria-label", googleHint);
    }
    renderAppointmentsRows();
  }

  async function loadAppointmentCalendar() {
    try {
      state.appointmentCalendar = await api("/appointments/calendar");
    } catch (err) {
      state.appointmentCalendar = { available: false, connected: false, email: "", meet: false };
      if ($("calendar-status")) $("calendar-status").textContent = err.message;
    }
    renderAppointmentCalendar();
  }

  async function connectAppointmentCalendar() {
    if (state.appointmentCalendar?.allowed === false || state.subscription?.google_calendar_allowed === false) {
      $("calendar-status").textContent = "Conectar Google va en el plan Pro.";
      return;
    }
    if (!state.canManageGlobal) {
      $("calendar-status").textContent = "Solo el dueño puede conectar el calendario";
      return;
    }
    const btn = $("calendar-connect-btn");
    if (btn) btn.disabled = true;
    $("calendar-status").textContent = "Abriendo Google…";
    try {
      const started = await api("/appointments/calendar/connect", { method: "POST" });
      if (!started?.url) throw new Error("Google no devolvió el enlace para conectar");
      location.href = started.url;
    } catch (err) {
      $("calendar-status").textContent = err.message;
      if (btn) btn.disabled = false;
    }
  }

  async function disconnectAppointmentCalendar() {
    if (!state.canManageGlobal) return;
    if (!confirm("¿Desconectar Google Calendar? Las citas que ya están allá se quedan. Las nuevas dejan de copiarse.")) return;
    try {
      state.appointmentCalendar = await api("/appointments/calendar", { method: "DELETE" });
      $("calendar-status").textContent = "Calendario desconectado.";
      renderAppointmentCalendar();
    } catch (err) {
      $("calendar-status").textContent = err.message;
    }
  }

  async function saveAppointmentCalendarMeet() {
    if (!state.canManageGlobal) return;
    const meet = !!$("calendar-meet")?.checked;
    try {
      state.appointmentCalendar = await api("/appointments/calendar", {
        method: "PUT",
        body: JSON.stringify({ meet }),
      });
      $("calendar-status").textContent = meet
        ? "Listo. Cada cita nueva sale con su enlace de Meet."
        : "Las citas siguen en el calendario, sin enlace nuevo.";
      renderAppointmentCalendar();
      await loadAppointmentsAgenda();
    } catch (err) {
      if ($("calendar-meet")) $("calendar-meet").checked = !meet;
      $("calendar-status").textContent = err.message;
    }
  }

  async function openSheetsConnectionResult() {
    const params = new URLSearchParams(location.search);
    const result = params.get("sheets");
    if (!result) return;
    const msg = params.get("msg") || "";
    params.delete("sheets");
    params.delete("msg");
    const rest = params.toString();
    history.replaceState(history.state, "", `${location.pathname}${rest ? `?${rest}` : ""}${location.hash}`);
    switchPanelMode("orders");
    ordersAutoPane = false;
    openSplitPane($("orders-panel"), "sheets");
    await loadOrders();
    ordersAutoPane = false;
    openSplitPane($("orders-panel"), "sheets");
    $("sheets-status").textContent = result === "ok"
      ? "Listo. Los pedidos pagados quedan en tu hoja de Google."
      : msg || "No se pudo conectar la hoja.";
  }

  async function openCalendarConnectionResult() {
    const params = new URLSearchParams(location.search);
    const result = params.get("calendar");
    if (!result) return;
    const msg = params.get("msg") || "";
    params.delete("calendar");
    params.delete("msg");
    const rest = params.toString();
    history.replaceState(history.state, "", `${location.pathname}${rest ? `?${rest}` : ""}${location.hash}`);
    switchPanelMode("appointments");
    openSplitPane($("appointments-panel"), "agenda");
    await loadAppointmentCalendar();
    showCalendarModal();
    $("calendar-status").textContent = result === "ok"
      ? "Listo. Las próximas citas quedan en tu calendario."
      : msg || "No se pudo conectar el calendario.";
  }

  function fillAppointmentStaffSelect(appointment) {
    const field = $("appointment-staff-field");
    const select = $("appointment-staff");
    if (!field || !select) return;
    const team = state.appointmentsDay?.staff || [];
    field.classList.toggle("hidden", !team.length);
    if (!team.length) {
      select.innerHTML = "";
      return;
    }
    const isEdit = Boolean(appointment?.id);
    const options = team
      .filter((m) => m.is_active || m.id === appointment?.staff_id)
      .map((m) => `<option value="${escapeHtml(m.id)}">${escapeHtml(m.name)}</option>`);
    if (!isEdit) options.unshift('<option value="">Quien esté libre</option>');
    select.innerHTML = options.join("");
    select.value = isEdit ? appointment.staff_id || "" : state.appointmentsBookStaffId || "";
    if (select.selectedIndex < 0) select.selectedIndex = 0;
    $("appointment-staff-hint")?.classList.toggle("hidden", isEdit);
  }

  function hideStaffModal() {
    $("staff-modal")?.classList.add("hidden");
    $("staff-form-error")?.classList.add("hidden");
  }

  function showStaffFormError(msg) {
    const el = $("staff-form-error");
    if (!el) return;
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  const WEEKDAY_LONG = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"];

  function businessHours() {
    const schedule = state.appointmentsDay?.schedule || {};
    return { open: schedule.open_time || "08:00", close: schedule.close_time || "18:00" };
  }

  function selectedStaffDays() {
    return [...document.querySelectorAll("#staff-days input:checked")].map((b) => Number(b.value));
  }

  function updateStaffDaysSummary() {
    const el = $("staff-days-summary");
    if (!el) return;
    const days = selectedStaffDays().sort((a, b) => a - b);
    let text = "Ningún día";
    if (days.length === 7) text = "Todos los días";
    else if (days.length && days[days.length - 1] - days[0] === days.length - 1 && days.length > 2) {
      text = `De ${WEEKDAY_LONG[days[0]]} a ${WEEKDAY_LONG[days[days.length - 1]]}`;
    } else if (days.length) {
      text = describeWorkDays(days);
    }
    el.textContent = text;
    el.classList.toggle("warn", !days.length);
  }

  function staffHoursMode() {
    return document.querySelector('input[name="staff-hours-mode"]:checked')?.value || "business";
  }

  function setStaffHoursMode(mode) {
    document.querySelectorAll('input[name="staff-hours-mode"]').forEach((r) => {
      r.checked = r.value === mode;
    });
    const custom = mode === "custom";
    $("staff-custom-hours")?.classList.toggle("hidden", !custom);
    if (custom) {
      const { open, close } = businessHours();
      if (!$("staff-start").value) $("staff-start").value = open;
      if (!$("staff-end").value) $("staff-end").value = close;
    }
  }

  function updateStaffActiveHint() {
    const on = !!$("staff-active")?.checked;
    $("staff-active-title").textContent = on ? "Recibe citas" : "En pausa";
    $("staff-active-hint").textContent = on
      ? "La IA y tu equipo le pueden agendar."
      : "No se le agendan citas nuevas (vacaciones, incapacidad). Sus citas actuales se mantienen.";
  }

  function openStaffModal(member = null) {
    const isEdit = Boolean(member?.id);
    $("staff-modal-title").textContent = isEdit ? `Editar a ${member.name}` : "Agregar al equipo";
    $("staff-id").value = member?.id || "";
    $("staff-name").value = member?.name || "";
    enhancePhoneInput($("staff-phone"));
    setPhoneValue($("staff-phone"), member?.phone || "");
    if ($("staff-meeting")) $("staff-meeting").value = member?.meeting_url || "";
    $("staff-start").value = member?.start_time || "";
    $("staff-end").value = member?.end_time || "";
    const { open, close } = businessHours();
    $("staff-business-hours").textContent = `${open}–${close}`;
    setStaffHoursMode(member?.start_time || member?.end_time ? "custom" : "business");
    $("staff-active").checked = member ? !!member.is_active : true;
    updateStaffActiveHint();
    const days = member?.work_days || [0, 1, 2, 3, 4, 5];
    document.querySelectorAll("#staff-days input").forEach((box) => {
      box.checked = days.includes(Number(box.value));
    });
    updateStaffDaysSummary();
    $("staff-delete-btn")?.classList.toggle("hidden", !isEdit);
    $("staff-form-error")?.classList.add("hidden");
    $("staff-modal")?.classList.remove("hidden");
    $("staff-name")?.focus();
  }

  async function refreshAfterStaffChange() {
    await loadStaff();
    await loadAppointmentsAgenda();
  }

  async function submitStaffForm(event) {
    event.preventDefault();
    const id = $("staff-id")?.value?.trim();
    const custom = staffHoursMode() === "custom";
    const payload = {
      name: $("staff-name")?.value?.trim(),
      phone: getPhoneValue($("staff-phone")) || null,
      work_days: selectedStaffDays(),
      start_time: custom ? $("staff-start")?.value || null : null,
      end_time: custom ? $("staff-end")?.value || null : null,
      meeting_url: $("staff-meeting")?.value?.trim() || null,
      is_active: !!$("staff-active")?.checked,
    };
    if (!payload.work_days.length) {
      showStaffFormError("Elige al menos un día de trabajo");
      return;
    }
    if (custom && payload.start_time && payload.end_time && payload.end_time <= payload.start_time) {
      showStaffFormError("La hora de salida debe ser después de la de entrada");
      return;
    }
    const btn = $("staff-save-btn");
    btn.disabled = true;
    try {
      const saved = id
        ? await api(`/appointments/staff/${id}`, { method: "PATCH", body: JSON.stringify(payload) })
        : await api("/appointments/staff", { method: "POST", body: JSON.stringify(payload) });
      hideStaffModal();
      const bookingWasOn = !!state.onboarding.bookingEnabled;
      if (!id) fillScheduleForm(await api("/appointments/schedule").catch(() => null));
      await refreshAfterStaffChange();
      const bookingTurnedOn = !id && !bookingWasOn && !!state.onboarding.bookingEnabled;
      if (bookingTurnedOn) refreshReadinessSoon();
      setScheduleStatus(
        id
          ? `✓ ${saved.name} actualizado`
          : bookingTurnedOn
            ? `✓ ${saved.name} agregado · la IA ya agenda citas con tu equipo`
            : `✓ ${saved.name} agregado al equipo`
      );
    } catch (err) {
      showStaffFormError(err.message);
    } finally {
      btn.disabled = false;
    }
  }

  async function deleteCurrentStaff() {
    const id = $("staff-id")?.value?.trim();
    const member = state.staff.find((m) => m.id === id);
    if (!id) return;
    const okToRemove = await askConfirm({
      title: `¿Quitar a ${member?.name || "esta persona"} del equipo?`,
      text: "La IA dejará de ofrecer citas con esta persona.",
      confirmLabel: "Quitar",
      danger: true,
    });
    if (!okToRemove) return;
    try {
      await api(`/appointments/staff/${id}`, { method: "DELETE" });
      hideStaffModal();
      if (state.appointmentsStaffId === id) state.appointmentsStaffId = null;
      await refreshAfterStaffChange();
    } catch (err) {
      showStaffFormError(err.message);
    }
  }

  function openAppointmentModal({ appointment = null, start = "", end = "", staffId = "" } = {}) {
    const isEdit = Boolean(appointment?.id);
    $("appointment-modal-title").textContent = isEdit ? "Editar cita" : "Nueva cita";
    $("appointment-id").value = appointment?.id || "";
    if (appointment?.starts_at) {
      $("appointment-date").value = appointment.date || formatDateISO(new Date(appointment.starts_at));
    } else {
      $("appointment-date").value = state.appointmentsDate || formatDateISO(new Date());
    }
    $("appointment-start").value = start || appointment?.start || isoToTimeInput(appointment?.starts_at) || "09:00";
    $("appointment-end").value = end || appointment?.end || isoToTimeInput(appointment?.ends_at) || "10:00";
    $("appointment-client").value = appointment?.client_name || "";
    enhancePhoneInput($("appointment-phone"));
    setPhoneValue($("appointment-phone"), appointment?.client_phone || "");
    if ($("appointment-meeting")) $("appointment-meeting").value = appointment?.meeting_url || "";
    $("appointment-notes").value = appointment?.notes || "";
    state.appointmentsBookStaffId = isEdit ? null : staffId || null;
    fillAppointmentStaffSelect(appointment);
    state.appointmentModalConversationId = appointment?.conversation_id || null;

    $("appointment-delete-btn")?.classList.toggle("hidden", !isEdit);
    const chatBtn = $("appointment-open-chat-btn");
    if (chatBtn) {
      const showChat = Boolean(appointment?.conversation_id);
      chatBtn.classList.toggle("hidden", !showChat);
    }
    $("appointment-form-error")?.classList.add("hidden");
    $("appointment-modal")?.classList.remove("hidden");
    $("appointment-client")?.focus();
  }

  async function saveAppointmentSchedule() {
    if (!state.canManageGlobal) {
      setScheduleStatus("Solo el dueño puede cambiar el horario");
      return;
    }
    const btn = $("schedule-save-btn");
    btn.disabled = true;
    setScheduleStatus("Guardando…");
    try {
      const payload = {
        open_time: $("schedule-open")?.value || "08:00",
        close_time: $("schedule-close")?.value || "18:00",
        slot_minutes: Number($("schedule-slot-minutes")?.value || 60),
        break_start: $("schedule-break-start")?.value || "",
        break_end: $("schedule-break-end")?.value || "",
        ai_booking_enabled: !!$("schedule-ai-booking")?.checked,
        staff_label: $("schedule-staff-label")?.value?.trim() || "",
      };
      const saved = await api("/appointments/schedule", { method: "PUT", body: JSON.stringify(payload) });
      fillScheduleForm(saved);
      setScheduleStatus(saved.ai_booking_enabled ? "✓ Guardado · la IA agenda citas" : "✓ Horario guardado");
      refreshReadinessSoon();
      await loadAppointmentsAgenda();
    } catch (err) {
      setScheduleStatus(err.message);
    } finally {
    btn.disabled = false;
    }
  }

  async function submitAppointmentForm(event) {
    event.preventDefault();
    const id = $("appointment-id")?.value?.trim();
    const payload = {
      date: $("appointment-date")?.value,
      start_time: $("appointment-start")?.value,
      end_time: $("appointment-end")?.value,
      client_name: $("appointment-client")?.value?.trim(),
      client_phone: getPhoneValue($("appointment-phone")) || null,
      notes: $("appointment-notes")?.value?.trim() || null,
      meeting_url: $("appointment-meeting")?.value?.trim() || null,
    };
    if (!$("appointment-staff-field")?.classList.contains("hidden")) {
      const staffId = $("appointment-staff")?.value || null;
      if (staffId || !id) payload.staff_id = staffId;
    }
    const btn = $("appointment-save-btn");
    btn.disabled = true;
    $("appointment-form-error")?.classList.add("hidden");
    try {
      const saved = id
        ? await api(`/appointments/${id}`, { method: "PATCH", body: JSON.stringify(payload) })
        : await api("/appointments", { method: "POST", body: JSON.stringify(payload) });
      hideAppointmentModal();
      const dayIso = payload.date || state.appointmentsDate;
      if (dayIso !== state.appointmentsDate) {
        state.appointmentsDate = dayIso;
      }
      await loadAppointmentsAgenda();
      const who = saved?.staff_name ? ` · quedó con ${saved.staff_name}` : "";
      const link = !id && saved?.meeting_url ? " · con enlace" : "";
      setAppointmentsStatus(id ? "Cita actualizada" : `Cita creada${who}${link}`);
    } catch (err) {
      if (err.status === 409) {
        showAppointmentFormError(`Espacio tomado. ${err.message}. Elige otra hora.`);
        loadAppointmentsAgenda().catch(() => {});
        return;
      }
      showAppointmentFormError(err.message);
    } finally {
      btn.disabled = false;
    }
  }

  async function deleteCurrentAppointment() {
    const id = $("appointment-id")?.value?.trim();
    if (!id) return;
    const okToDelete = await askConfirm({
      title: "¿Eliminar esta cita?",
      text: "Se borra de tu agenda. Si quieres avisarle al cliente, escríbele desde el chat.",
      confirmLabel: "Eliminar",
      danger: true,
    });
    if (!okToDelete) return;
    try {
      await api(`/appointments/${id}`, { method: "DELETE" });
      hideAppointmentModal();
      await loadAppointmentsAgenda();
      setAppointmentsStatus("Cita eliminada");
    } catch (err) {
      showAppointmentFormError(err.message);
    }
  }

  async function openAppointmentChat() {
    const convId = state.appointmentModalConversationId;
    if (!convId) return;
    hideAppointmentModal();
    switchPanelMode("chats");
    await selectConversation(convId);
  }

  const BIZ_FIELD_IDS = [
    "biz-name",
    "biz-industry",
    "biz-products",
    "biz-target",
    "biz-prices",
    "biz-payments",
    "biz-delivery",
    "biz-hours",
    "biz-tone",
    "biz-restrictions",
    "biz-promotions",
    "biz-seasonal",
  ];

  function readBizForm() {
    return {
      business_name: $("biz-name")?.value.trim() || undefined,
      industry: $("biz-industry")?.value.trim() || "",
      products_services: $("biz-products")?.value.trim() || "",
      target_customer: $("biz-target")?.value.trim() || "",
      price_range: $("biz-prices")?.value.trim() || "",
      payment_methods: $("biz-payments")?.value.trim() || "",
      delivery_info: $("biz-delivery")?.value.trim() || "",
      location_hours: $("biz-hours")?.value.trim() || "",
      tone: $("biz-tone")?.value.trim() || "",
      restrictions: $("biz-restrictions")?.value.trim() || "",
      promotions: $("biz-promotions")?.value.trim() || "",
      seasonal_rules: $("biz-seasonal")?.value.trim() || "",
    };
  }

  function setBusinessName(name, isPlaceholder) {
    if (!name) return;
    $("business-name").textContent = name;
    if (state.tenant) state.tenant.business_name = name;
    $("business-name-cta").classList.toggle("hidden", !isPlaceholder || !state.canManageGlobal);
    document.querySelector(".topbar")?.classList.toggle("has-placeholder-name", !!isPlaceholder && state.canManageGlobal);
    if (state.user) applyUserFromMe(state.user);
  }

  function openBusinessNameSetup() {
    switchPanelMode("ai");
    $("biz-name")?.focus();
  }

  function fillBizForm(profile) {
    $("biz-name").value = profile && !profile.business_name_is_placeholder ? profile.business_name : "";
    $("biz-industry").value = profile?.industry || "";
    $("biz-products").value = profile?.products_services || "";
    $("biz-target").value = profile?.target_customer || "";
    $("biz-prices").value = profile?.price_range || "";
    $("biz-payments").value = profile?.payment_methods || "";
    $("biz-delivery").value = profile?.delivery_info || "";
    $("biz-hours").value = profile?.location_hours || "";
    $("biz-tone").value = profile?.tone || "";
    $("biz-restrictions").value = profile?.restrictions || "";
    $("biz-promotions").value = profile?.promotions || "";
    $("biz-seasonal").value = profile?.seasonal_rules || "";
    if (["biz-target", "biz-prices", "biz-tone", "biz-restrictions"].some((id) => $(id).value.trim())) $("biz-more").open = true;
    renderBizSummary(profile);
    renderReadiness();
    updateAiSetupControls();
  }

  function listEs(items) {
    if (items.length < 2) return items.join("");
    return `${items.slice(0, -1).join(", ")} y ${items[items.length - 1]}`;
  }

  function missingReadiness() {
    const r = state.aiProfile?.readiness;
    return r ? r.items.filter((i) => !i.done) : [];
  }

  function renderReadiness() {
    syncOrdersTab();
    syncAutostart();
    const r = state.aiProfile?.readiness;
    const card = $("ai-ready-card");
    card.classList.toggle("hidden", !r);
    if (r) {
      card.classList.toggle("is-ready", r.ready);
      $("ai-ready-title").textContent = r.ready ? "Tu IA está lista para vender" : "¿Tu IA está lista para vender?";
      $("ai-ready-count").textContent = `${r.done} de ${r.total}`;
      $("ai-ready-note").textContent = r.ready
        ? "Tiene lo que necesita para responder y cerrar sin dejar a nadie esperando. Si te preguntan algo nuevo, te lo anotamos abajo para que se lo enseñes."
        : state.tenant?.ai_autostart_pending
          ? "Al completarlos, tu IA se enciende sola y empieza a vender."
          : "Con estos datos tu IA cotiza mejor. Puedes encenderla ya; lo que falte se completa cuando puedas.";
      const nextItem = r.items.find((i) => !i.done);
      $("ai-ready-list").innerHTML = r.items
        .map(
          (i) => `
          <li class="ai-ready-item${i.done ? " is-done" : ""}${i === nextItem ? " is-next" : ""}">
            <span class="ai-ready-mark" aria-hidden="true">${i.done ? "✓" : ""}</span>
            <span class="ai-ready-text"><strong>${escapeHtml(i.label)}</strong>${i.done ? "" : `<span>${escapeHtml(i.hint)}</span>`}</span>
            ${i.done ? "" : i.action === "import-catalog"
              ? '<button type="button" class="link-btn ai-ready-import">Importar mi catálogo</button>'
              : `<button type="button" class="link-btn ai-ready-go" data-field="${escapeHtml(i.field)}">Completar</button>`}
          </li>`
        )
        .join("");
    }
    renderSalesTips();
    renderReadyBanner();
    renderAiList();
  }

  const TIP_ACTIONS = {
    alerts: "Poner mi número",
    inventory: "Ir a Inventario",
    "booking-off": "Apagar citas",
    "try-ai": "Probar ahora",
  };

  function renderSalesTips() {
    const tips = state.canManageGlobal ? state.aiProfile?.tips || [] : [];
    $("ai-tips").classList.toggle("hidden", !tips.length);
    $("ai-tips-list").innerHTML = tips
      .map(
        (t) => `
        <li class="ai-ready-item is-tip">
          <span class="ai-ready-mark" aria-hidden="true">!</span>
          <span class="ai-ready-text"><strong>${escapeHtml(t.label)}</strong><span>${escapeHtml(t.hint)}</span></span>
          <button type="button" class="link-btn ai-tip-go" data-action="${escapeHtml(t.action)}">${escapeHtml(TIP_ACTIONS[t.action] || "Revisar")}</button>
        </li>`
      )
      .join("");
  }

  async function onSalesTip(action, btn) {
    if (action === "alerts") return goToReadinessField("alerts-card");
    if (action === "inventory") return switchPanelMode("inventory");
    if (action === "try-ai") return goToReadinessField("try-ai-input");
    if (action !== "booking-off") return;
    const okToStop = await askConfirm({
      title: "¿Apagar las citas?",
      text: "La IA dejará de ofrecer horarios. Puedes volver a prenderlas en Citas cuando quieras.",
      confirmLabel: "Apagar citas",
    });
    if (!okToStop) return;
    btn.disabled = true;
    try {
      const s = await api("/appointments/schedule");
      const saved = await api("/appointments/schedule", {
        method: "PUT",
        body: JSON.stringify({
          open_time: s.open_time,
          close_time: s.close_time,
          slot_minutes: s.slot_minutes,
          ai_booking_enabled: false,
        }),
      });
      fillScheduleForm(saved);
      refreshReadinessSoon();
    } catch (err) {
      btn.disabled = false;
      alert(err.message);
    }
  }

  const tryAi = { turns: [], busy: false, file: null, previewUrl: "", kind: "" };
  const tryAiVoice = { rec: null, stream: null, chunks: [], startedAt: 0, timer: null, send: false };
  const TRY_AI_VOICE_MAX_MS = 5 * 60 * 1000;

  function tryAiAttachmentHtml(a) {
    if (!a) return "";
    if (a.type === "image") return `<div class="try-ai-photos"><img src="${escapeHtml(a.url)}" alt="${escapeHtml(a.label)}" loading="lazy" /></div>`;
    if (a.type === "text") return `<div class="msg in try-ai-msg">${escapeHtml(a.text)}</div>`;
    return `<div class="msg in try-ai-msg">📄 ${escapeHtml(a.file_name || a.label)}</div>`;
  }

  function tryAiTurnText(t) {
    const flowTexts = (t.flow || []).filter((step) => step.type === "text").map((step) => step.text);
    return [...flowTexts, t.heard || t.text].filter(Boolean).join("\n").slice(0, 1000);
  }

  function tryAiClientHtml(t) {
    const media = t.media;
    let body = "";
    if (media?.kind === "image" && media.url) body += `<img class="try-ai-client-photo" src="${escapeHtml(media.url)}" alt="" />`;
    else if (media?.kind === "video" && media.url) body += `<video class="try-ai-client-video" src="${escapeHtml(media.url)}" controls playsinline></video>`;
    else if (media?.kind === "audio" && media.url) body += `<audio class="try-ai-client-audio" src="${escapeHtml(media.url)}" controls></audio>`;
    else if (media) body += `<span class="try-ai-client-file">📄 ${escapeHtml(media.name || "Archivo")}</span>`;
    const caption = t.caption || (!media ? t.text : "");
    if (caption) body += `<span>${escapeHtml(caption)}</span>`;
    return `<div class="msg out try-ai-msg try-ai-client">${body}</div>`;
  }

  function syncTryAiComposer() {
    const form = $("try-ai-form");
    const hasContent = Boolean($("try-ai-input")?.value.trim() || tryAi.file);
    form?.classList.toggle("has-content", hasContent || !canRecordVoice);
    $("try-ai-send").disabled = tryAi.busy;
  }

  function clearTryAiFile() {
    if (tryAi.previewUrl) URL.revokeObjectURL(tryAi.previewUrl);
    tryAi.file = null;
    tryAi.previewUrl = "";
    tryAi.kind = "";
    ["try-ai-gallery", "try-ai-camera-input", "try-ai-file"].forEach((id) => {
      if ($(id)) $(id).value = "";
    });
    renderTryAiAttachment();
    syncTryAiComposer();
  }

  function tryAiKind(file) {
    const type = (file.type || "").toLowerCase();
    const name = (file.name || "").toLowerCase();
    if (type.startsWith("image/") || /\.(jpe?g|png|webp|heic)$/.test(name)) return "image";
    if (type.startsWith("audio/") || /\.(mp3|m4a|ogg|aac)$/.test(name)) return "audio";
    if (type.startsWith("video/") || /\.(mp4|mov|webm)$/.test(name)) return "video";
    if (name.endsWith(".webm")) return "audio";
    return "document";
  }

  function setTryAiFile(file) {
    if (!file) return;
    clearTryAiFile();
    tryAi.file = file;
    tryAi.kind = tryAiKind(file);
    tryAi.previewUrl = URL.createObjectURL(file);
    renderTryAiAttachment();
    syncTryAiComposer();
    $("try-ai-input")?.focus({ preventScroll: true });
  }

  function renderTryAiAttachment() {
    const box = $("try-ai-attachment");
    if (!box) return;
    const img = $("try-ai-attachment-img");
    const video = $("try-ai-attachment-video");
    const name = $("try-ai-attachment-name");
    box.classList.toggle("hidden", !tryAi.file);
    img.hidden = tryAi.kind !== "image";
    video.hidden = tryAi.kind !== "video";
    if (tryAi.kind === "image") img.src = tryAi.previewUrl;
    else img.removeAttribute("src");
    if (tryAi.kind === "video") video.src = tryAi.previewUrl;
    else video.removeAttribute("src");
    name.textContent = tryAi.file
      ? tryAi.kind === "audio"
        ? "Nota de voz lista"
        : tryAi.file.name || "Archivo listo"
      : "";
  }

  function renderTryAi() {
    const box = $("try-ai-messages");
    box.innerHTML =
      tryAi.turns
        .map((t) => {
          if (t.from === "client") return tryAiClientHtml(t);
          const photos = (t.photos || []).map((u) => `<img src="${escapeHtml(u)}" alt="" loading="lazy" />`).join("");
          return (
            (t.flow || []).map(tryAiAttachmentHtml).join("") +
            (t.text ? `<div class="msg in try-ai-msg">${escapeHtml(t.text)}</div>` : "") +
            (photos ? `<div class="try-ai-photos">${photos}</div>` : "") +
            tryAiAttachmentHtml(t.attachment) +
            (t.notes || []).map((n) => `<p class="try-ai-note">${escapeHtml(n)}</p>`).join("")
          );
        })
        .join("") + (tryAi.busy ? '<div class="msg in try-ai-msg try-ai-typing">Escribiendo…</div>' : "");
    box.classList.toggle("hidden", !box.innerHTML);
    box.scrollTop = box.scrollHeight;
    $("try-ai-reset").classList.toggle("hidden", !tryAi.turns.length || tryAi.busy);
    syncTryAiComposer();
  }

  function rememberTryAiReply(res) {
    tryAi.turns.push({
      from: "ai",
      text: res.reply,
      photos: res.photos,
      attachment: res.attachment,
      notes: res.notes,
      flow: res.flow,
      flowId: res.flow_id,
    });
    if ((state.aiProfile?.tips || []).some((t) => t.key === "try")) refreshReadinessSoon();
  }

  async function sendTryAi(raw) {
    const text = (raw || "").trim();
    if (tryAi.busy) return;
    if (tryAi.file) return sendTryAiMedia(text);
    if (!text) return;
    const input = $("try-ai-input");
    tryAi.turns.push({ from: "client", text });
    tryAi.busy = true;
    input.value = "";
    $("try-ai-status").textContent = "";
    renderTryAi();
    try {
      const res = await api(
        "/outbound/try-ai",
        {
          method: "POST",
          body: JSON.stringify({
            turns: tryAi.turns.slice(-20).map((t) => ({ from: t.from, text: tryAiTurnText(t) })),
            sent_flows: tryAi.turns.map((t) => t.flowId).filter(Boolean).slice(0, 20),
            sent_files: [...new Set(tryAi.turns.flatMap((t) => [t.attachment, ...(t.flow || [])]).map((a) => a?.id).filter(Boolean))].slice(0, 40),
          }),
        },
        60000
      );
      rememberTryAiReply(res);
    } catch (err) {
      tryAi.turns.pop();
      input.value = text;
      $("try-ai-status").textContent = err.message || "No se pudo probar. Intenta otra vez.";
    } finally {
      tryAi.busy = false;
      renderTryAi();
      input.focus({ preventScroll: true });
    }
  }

  async function sendTryAiMedia(caption) {
    const file = tryAi.file;
    if (!file || tryAi.busy) return;
    const input = $("try-ai-input");
    const preview = tryAi.previewUrl;
    const kind = tryAi.kind;
    const prior = tryAi.turns.slice(-19).map((t) => ({ from: t.from, text: tryAiTurnText(t) }));
    tryAi.turns.push({
      from: "client",
      text: caption,
      caption,
      media: { kind, url: preview, name: file.name || "Archivo" },
    });
    tryAi.file = null;
    tryAi.previewUrl = "";
    tryAi.kind = "";
    tryAi.busy = true;
    input.value = "";
    $("try-ai-status").textContent = kind === "audio" ? "Escuchando…" : "Leyendo…";
    renderTryAiAttachment();
    renderTryAi();
    const body = new FormData();
    body.append("file", file, file.name || "archivo");
    body.append("caption", caption || "");
    body.append("kind", kind || "");
    body.append("turns", JSON.stringify(prior));
    body.append("sent_flows", JSON.stringify(tryAi.turns.map((t) => t.flowId).filter(Boolean).slice(0, 20)));
    body.append(
      "sent_files",
      JSON.stringify([...new Set(tryAi.turns.flatMap((t) => [t.attachment, ...(t.flow || [])]).map((a) => a?.id).filter(Boolean))].slice(0, 40))
    );
    try {
      const res = await api("/outbound/try-ai/media", { method: "POST", body }, 120000);
      const clientTurn = tryAi.turns[tryAi.turns.length - 1];
      if (clientTurn?.from === "client") clientTurn.heard = res.heard || caption;
      rememberTryAiReply(res);
      $("try-ai-status").textContent = "";
    } catch (err) {
      const failed = tryAi.turns.pop();
      if (failed?.media?.url) URL.revokeObjectURL(failed.media.url);
      tryAi.file = file;
      tryAi.previewUrl = preview;
      tryAi.kind = kind;
      input.value = caption || "";
      renderTryAiAttachment();
      $("try-ai-status").textContent = err.message || "No se pudo leer el archivo. Intenta otra vez.";
    } finally {
      tryAi.busy = false;
      renderTryAi();
      input.focus({ preventScroll: true });
    }
  }

  function setTryAiVoiceUi(recording) {
    $("try-ai-form")?.classList.toggle("is-recording", recording);
    $("try-ai-voice")?.classList.toggle("hidden", !recording);
  }

  async function startTryAiVoice() {
    if (tryAi.busy || tryAiVoice.rec) return;
    if (!canRecordVoice) {
      $("try-ai-status").textContent = "Este navegador no puede grabar audio. Sube un archivo de voz.";
      return;
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      $("try-ai-status").textContent = "Permite el micrófono para grabar una nota de voz.";
      return;
    }
    const mimeType = voiceMimeType();
    const rec = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
    Object.assign(tryAiVoice, { rec, stream, chunks: [], startedAt: Date.now(), send: false });
    rec.ondataavailable = (e) => e.data?.size && tryAiVoice.chunks.push(e.data);
    rec.onstop = () => finishTryAiVoice(rec.mimeType || mimeType || "audio/webm");
    rec.start(250);
    $("try-ai-voice-time").textContent = "0:00";
    tryAiVoice.timer = setInterval(() => {
      const elapsed = Date.now() - tryAiVoice.startedAt;
      $("try-ai-voice-time").textContent = formatDuration(elapsed);
      if (elapsed >= TRY_AI_VOICE_MAX_MS) stopTryAiVoice(true);
    }, 250);
    setTryAiVoiceUi(true);
  }

  function stopTryAiVoice(send) {
    if (!tryAiVoice.rec) return;
    tryAiVoice.send = send;
    clearInterval(tryAiVoice.timer);
    if (tryAiVoice.rec.state !== "inactive") tryAiVoice.rec.stop();
    setTryAiVoiceUi(false);
  }

  function finishTryAiVoice(mimetype) {
    const { stream, chunks, send, startedAt } = tryAiVoice;
    stream?.getTracks().forEach((t) => t.stop());
    Object.assign(tryAiVoice, { rec: null, stream: null, chunks: [] });
    if (!send) return;
    if (Date.now() - startedAt < 900) {
      $("try-ai-status").textContent = "La nota quedó muy corta. Graba otra vez.";
      return;
    }
    const blob = new Blob(chunks, { type: mimetype });
    const ext = mimetype.includes("mp4") ? "m4a" : mimetype.includes("ogg") ? "ogg" : "webm";
    setTryAiFile(new File([blob], `nota.${ext}`, { type: mimetype }));
    sendTryAiMedia("");
  }

  function renderReadyBanner() {
    renderAvisosDot();
    renderSetupGuide();
  }

  function goToReadinessField(fieldId) {
    if (fieldId === "inventory") {
      switchPanelMode("inventory");
      return;
    }
    if (state.panelMode !== "ai") switchPanelMode("ai");
    const target = fieldId && $(fieldId);
    if (!target?.closest(".ai-pane")) {
      openAiPane(defaultAiPane());
      return;
    }
    const folded = target.closest("details");
    if (folded) folded.open = true;
    revealAiGroup(target);
    target.scrollIntoView({ behavior: "smooth", block: "center" });
    if (target.focus) target.focus({ preventScroll: true });
  }

  let readinessTimer = null;
  function refreshReadinessSoon() {
    clearTimeout(readinessTimer);
    readinessTimer = setTimeout(async () => {
      try {
        state.aiProfile = await api("/outbound/business-profile");
        renderReadiness();
      } catch (_) {
        /* se vuelve a revisar al abrir Personalizar IA */
      }
    }, 600);
  }

  const ownerCoach = { proposalId: null, undoId: null, file: null, previewUrl: "", busy: false, priorMessage: "", priorReply: "", next: "" };
  const OWNER_COACH_PLACEHOLDER = "Ejemplo: la IA les ofrece domicilio y aquí solo se recoge. También puedes pegar el pantallazo.";

  function setOwnerCoachStatus(text) {
    setStatusText("owner-coach-status", text);
  }

  function setOwnerCoachReviewing(reviewing) {
    $("owner-coach-compose")?.classList.toggle("hidden", reviewing);
    $("owner-coach-field")?.classList.toggle("hidden", reviewing);
    $("owner-coach-file-btn")?.classList.toggle("hidden", reviewing);
    if (reviewing) $("owner-coach-file-name")?.classList.add("hidden");
    else renderOwnerCoachFile();
    document.querySelector(".owner-coach")?.classList.toggle("is-reviewing", reviewing);
    $("owner-coach-input").readOnly = reviewing;
  }

  function hideOwnerCoachNext() {
    ownerCoach.next = "";
    $("owner-coach-go")?.classList.add("hidden");
  }

  function showOwnerCoachNext(next) {
    ownerCoach.next = next || "";
    const go = $("owner-coach-go");
    if (!go) return;
    const label = next === "whatsapp" ? "Ver conexión" : next === "plan" ? "Ver mi plan" : "";
    go.textContent = label;
    go.classList.toggle("hidden", !label);
  }

  function clearOwnerCoachFile() {
    ownerCoach.file = null;
    if (ownerCoach.previewUrl) URL.revokeObjectURL(ownerCoach.previewUrl);
    ownerCoach.previewUrl = "";
    $("owner-coach-file").value = "";
    $("owner-coach-file-name").classList.add("hidden");
    const preview = $("owner-coach-preview");
    if (preview) {
      preview.hidden = true;
      preview.removeAttribute("src");
    }
  }

  function setOwnerCoachFile(file) {
    ownerCoach.file = file || null;
    renderOwnerCoachFile();
  }

  function renderOwnerCoachFile() {
    const row = $("owner-coach-file-name");
    const preview = $("owner-coach-preview");
    if (ownerCoach.previewUrl) URL.revokeObjectURL(ownerCoach.previewUrl);
    ownerCoach.previewUrl = "";
    row.querySelector("span").textContent = ownerCoach.file ? ownerCoach.file.name : "";
    row.classList.toggle("hidden", !ownerCoach.file);
    if (!preview) return;
    if (ownerCoach.file && ownerCoach.file.type.startsWith("image/")) {
      ownerCoach.previewUrl = URL.createObjectURL(ownerCoach.file);
      preview.src = ownerCoach.previewUrl;
      preview.hidden = false;
    } else {
      preview.hidden = true;
      preview.removeAttribute("src");
    }
  }

  function clearOwnerCoachThread() {
    ownerCoach.priorMessage = "";
    ownerCoach.priorReply = "";
    $("owner-coach-heard")?.classList.add("hidden");
    if ($("owner-coach-heard")) $("owner-coach-heard").textContent = "";
    $("owner-coach-restart")?.classList.add("hidden");
    hideOwnerCoachNext();
    const input = $("owner-coach-input");
    if (input) input.placeholder = OWNER_COACH_PLACEHOLDER;
  }

  function resetOwnerCoachPreview() {
    ownerCoach.proposalId = null;
    $("owner-coach-heard").classList.add("hidden");
    $("owner-coach-reply").classList.add("hidden");
    $("owner-coach-restart")?.classList.add("hidden");
    hideOwnerCoachNext();
    $("owner-coach-note").classList.add("hidden");
    $("owner-coach-note").textContent = "";
    $("owner-coach-changes").classList.add("hidden");
    $("owner-coach-changes").innerHTML = "";
    $("owner-coach-confirm").classList.add("hidden");
    setOwnerCoachReviewing(false);
  }

  function showOwnerCoachThread() {
    if (!ownerCoach.priorReply) return;
    $("owner-coach-heard").textContent = `Me dijiste: ${ownerCoach.priorMessage}`;
    $("owner-coach-heard").classList.remove("hidden");
    $("owner-coach-reply").textContent = ownerCoach.priorReply;
    $("owner-coach-reply").classList.remove("hidden");
    $("owner-coach-restart").classList.remove("hidden");
  }

  function renderOwnerCoachPreview(result) {
    ownerCoach.proposalId = result.proposal_id || null;
    if (ownerCoach.priorMessage) {
      $("owner-coach-heard").textContent = `Me dijiste: ${ownerCoach.priorMessage}`;
      $("owner-coach-heard").classList.remove("hidden");
    }
    $("owner-coach-reply").textContent = result.reply || "";
    $("owner-coach-reply").classList.toggle("hidden", !result.reply);
    $("owner-coach-restart").classList.toggle("hidden", !result.reply || Boolean(result.proposal_id));
    showOwnerCoachNext(result.proposal_id ? "" : result.next);
    $("owner-coach-note").textContent = result.note || "";
    $("owner-coach-note").classList.toggle("hidden", !result.note);
    const changes = result.changes || [];
    $("owner-coach-changes").innerHTML = changes.map((change) => {
      const before = change.before
        ? `<p class="owner-coach-before">Ahora: ${escapeHtml(change.before)}</p>`
        : change.kept
          ? `<p class="owner-coach-before">Lo demás se queda igual.</p>`
          : "";
      const afterLabel = change.before ? "Queda" : "";
      const after = afterLabel
        ? `<p><span class="owner-coach-after-label">${afterLabel}</span>${escapeHtml(change.after || "")}</p>`
        : `<p>${escapeHtml(change.after || "")}</p>`;
      return `<li><strong>${escapeHtml(change.label)}</strong>${before}${after}</li>`;
    }).join("");
    $("owner-coach-changes").classList.toggle("hidden", !changes.length);
    const reviewing = Boolean(ownerCoach.proposalId);
    $("owner-coach-confirm").classList.toggle("hidden", !reviewing);
    setOwnerCoachReviewing(reviewing);
    if (reviewing) $("owner-coach-confirm").scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  async function sendOwnerCoach() {
    if (ownerCoach.busy) return;
    const message = $("owner-coach-input").value.trim();
    if (!message && !ownerCoach.file) {
      setOwnerCoachStatus(ownerCoach.priorReply ? "Escribe lo que falta." : "Escribe el cambio o lo que te pasa, o sube el pantallazo.");
      $("owner-coach-input").focus();
      return;
    }
    ownerCoach.busy = true;
    ownerCoach.undoId = null;
    $("owner-coach-undo").classList.add("hidden");
    $("owner-coach-try")?.classList.add("hidden");
    if (ownerCoach.priorReply) {
      ownerCoach.proposalId = null;
      $("owner-coach-note").classList.add("hidden");
      $("owner-coach-changes").classList.add("hidden");
      $("owner-coach-confirm").classList.add("hidden");
      setOwnerCoachReviewing(false);
      showOwnerCoachThread();
    } else {
      resetOwnerCoachPreview();
    }
    setOwnerCoachStatus("Revisando…");
    $("owner-coach-send").disabled = true;
    $("owner-coach-send").textContent = "Revisando…";
    const body = new FormData();
    body.append("message", message);
    if (ownerCoach.priorMessage && ownerCoach.priorReply) {
      body.append("prior_message", ownerCoach.priorMessage);
      body.append("prior_reply", ownerCoach.priorReply);
    }
    if (ownerCoach.file) body.append("file", ownerCoach.file);
    try {
      const result = await api("/outbound/owner-coach", { method: "POST", body }, 120000);
      renderOwnerCoachPreview(result);
      if (!result.proposal_id && result.reply && result.next === "ask") {
        const said = message || "Subí un pantallazo.";
        ownerCoach.priorMessage = ownerCoach.priorMessage
          ? `${ownerCoach.priorMessage}\n${said}`.slice(0, 2000)
          : said;
        ownerCoach.priorReply = result.reply;
        $("owner-coach-heard").textContent = `Me dijiste: ${ownerCoach.priorMessage}`;
        $("owner-coach-heard").classList.remove("hidden");
        $("owner-coach-input").value = "";
        $("owner-coach-input").placeholder = "Escribe lo que falta";
        $("owner-coach-input").focus();
      } else if (!result.proposal_id && result.reply) {
        $("owner-coach-heard").classList.add("hidden");
        $("owner-coach-restart").classList.remove("hidden");
      }
      setOwnerCoachStatus("");
    } catch (err) {
      if (ownerCoach.priorReply) showOwnerCoachThread();
      setOwnerCoachStatus(err.message || "No se pudo revisar.");
    } finally {
      ownerCoach.busy = false;
      $("owner-coach-send").disabled = false;
      $("owner-coach-send").textContent = "Revisar";
    }
  }

  async function applyOwnerCoach() {
    if (!ownerCoach.proposalId || ownerCoach.busy) return;
    ownerCoach.busy = true;
    $("owner-coach-apply").disabled = true;
    $("owner-coach-cancel").disabled = true;
    setOwnerCoachStatus("Guardando…");
    try {
      const result = await api("/outbound/owner-coach/apply", {
        method: "POST",
        body: JSON.stringify({ proposal_id: ownerCoach.proposalId }),
      }, 30000);
      resetOwnerCoachPreview();
      clearOwnerCoachThread();
      clearOwnerCoachFile();
      $("owner-coach-input").value = "";
      await loadAiSetupPanel();
      await loadAiQuestions();
      openAiPane("cambio", { animate: false });
      ownerCoach.undoId = result.undo_id || null;
      $("owner-coach-undo").classList.toggle("hidden", !ownerCoach.undoId);
      $("owner-coach-try")?.classList.remove("hidden");
      setOwnerCoachStatus("Guardado. La IA ya lo usa.");
    } catch (err) {
      setOwnerCoachStatus(err.message || "No se pudo guardar.");
    } finally {
      ownerCoach.busy = false;
      $("owner-coach-apply").disabled = false;
      $("owner-coach-cancel").disabled = false;
    }
  }

  async function undoOwnerCoach() {
    if (!ownerCoach.undoId || ownerCoach.busy) return;
    ownerCoach.busy = true;
    $("owner-coach-undo").disabled = true;
    setOwnerCoachStatus("Deshaciendo…");
    try {
      await api("/outbound/owner-coach/undo", {
        method: "POST",
        body: JSON.stringify({ undo_id: ownerCoach.undoId }),
      }, 15000);
      ownerCoach.undoId = null;
      $("owner-coach-undo").classList.add("hidden");
      $("owner-coach-try")?.classList.add("hidden");
      await loadAiSetupPanel();
      await loadAiQuestions();
      openAiPane("cambio", { animate: false });
      setOwnerCoachStatus("Listo. Quedó como estaba.");
    } catch (err) {
      setOwnerCoachStatus(err.message || "No se pudo deshacer.");
    } finally {
      ownerCoach.busy = false;
      $("owner-coach-undo").disabled = false;
    }
  }

  function setAiQuestionsStatus(text) {
    setStatusText("ai-questions-status", text);
  }

  function renderAiQuestionsBadge() {
    const open = (state.aiQuestions || []).filter((q) => q.status === "open").length;
    const badge = $("ai-questions-badge");
    badge.textContent = String(open);
    badge.classList.toggle("hidden", !open || !state.canManageGlobal);
    $("ai-respuestas-badge").textContent = String(open);
    $("ai-respuestas-badge").classList.toggle("hidden", !open);
    renderAiList();
  }

  function renderAvisosDot() {
    $("ai-avisos-dot")?.classList.add("hidden");
    renderAiList();
  }

  function openSplitPane(panel, name, { animate = true } = {}) {
    const pane = panel?.querySelector(`.ai-pane[data-ai-pane="${name}"]`);
    if (!pane) return null;
    const changed = panel.dataset.pane !== name || !panel.classList.contains("is-open");
    panel.dataset.pane = name;
    panel.classList.add("is-open");
    panel.querySelectorAll(".ai-row").forEach((r) => r.classList.toggle("active", r.dataset.aiOpen === name));
    panel.querySelectorAll(".ai-pane").forEach((p) => p.classList.toggle("active", p === pane));
    if (changed) {
      pane.closest(".ai-detail").scrollTop = 0;
      if (animate) animateIn(pane, { x: isPhoneLayout() ? 24 : 0, y: isPhoneLayout() ? 0 : 6, duration: 220 });
    }
    return pane;
  }

  function openAiPane(name, opts) {
    const pane = openSplitPane($("ai-setup-panel"), name, opts);
    if (!pane) return;
    const status = $("biz-save-status");
    const actions = pane.querySelector(".ai-pane-save")?.closest(".ai-pane-actions");
    if (actions) {
      if (status.previousElementSibling !== actions) setBizSaveStatus("");
      actions.after(status);
    }
    status.classList.toggle("hidden", !actions);
    fitBizTextareas(pane);
  }

  function closeAiPane() {
    $("ai-setup-panel").classList.remove("is-open");
  }

  function setSplitRow(panel, name, sub, mark = "", count = 0) {
    const subEl = panel.querySelector(`[data-ai-sub="${name}"]`);
    const markEl = panel.querySelector(`[data-ai-mark="${name}"]`);
    if (subEl && sub != null) {
      subEl.textContent = sub;
      subEl.classList.toggle("is-missing", mark === "todo");
    }
    if (markEl) {
      markEl.dataset.state = mark;
      markEl.textContent = mark === "count" ? String(count) : "";
    }
  }

  function defaultAiPane() {
    const missing = missingReadiness()[0];
    const field = missing && missing.key !== "prices" ? $(missing.field) : null;
    return field?.closest(".ai-pane")?.dataset.aiPane || (missing ? "productos" : "probar");
  }

  function showAiSection(name, opts) {
    openAiPane(name, opts);
  }

  function revealAiGroup(el) {
    const pane = el?.closest?.(".ai-pane");
    if (!pane) return;
    if (pane.closest("#ai-setup-panel")) openAiPane(pane.dataset.aiPane, { animate: false });
    else openSplitPane(pane.closest(".split-view"), pane.dataset.aiPane, { animate: false });
  }

  function aiRowText(value, max = 64) {
    const line = (value || "").trim().split("\n")[0];
    return line.length > max ? `${line.slice(0, max - 1)}…` : line;
  }

  function textHasHours(value) {
    return /(?:\d{1,2}(?::\d{2})?\s*(?:a\.?\s*m\.?|p\.?\s*m\.?)|\d{1,2}:\d{2}|\b(?:lun(?:es)?|mar(?:tes)?|mi[eé]r(?:coles)?|jue(?:ves)?|vie(?:rnes)?|s[aá]b(?:ado)?s?|dom(?:ingo)?s?)\b)/i.test(value || "");
  }

  function renderProductsPriceNote() {
    const note = $("biz-products-price-note");
    const text = $("biz-products-price-text");
    const go = $("biz-products-inventory");
    const lead = $("biz-products-lead");
    if (!note || !text || !go) return;
    const prices = state.aiProfile?.readiness?.items?.find((i) => i.key === "prices");
    const servicePrices = prices?.field === "biz-products";
    if (lead) {
      lead.textContent = servicePrices
        ? "Cada servicio con su precio. Con eso la IA puede cotizar."
        : "Lo principal que tus clientes te piden.";
    }
    const show = !!prices && !prices.done;
    note.classList.toggle("hidden", !show);
    go.classList.toggle("hidden", servicePrices || !show);
    if (!show) return;
    text.textContent = servicePrices
      ? "Falta el precio de cada servicio, por ejemplo «Corte $25.000»."
      : "Los precios exactos van en Inventario. Con esos cotiza la IA.";
  }

  function renderHoursNote() {
    const note = $("biz-hours-note");
    if (!note) return;
    const hours = $("biz-hours")?.value.trim() || "";
    const booking = !!state.onboarding?.bookingEnabled;
    const open = state.onboarding?.openTime;
    const close = state.onboarding?.closeTime;
    if (booking && open && close) {
      note.textContent = `El horario de citas ya está en Citas: ${open} a ${close}. Aquí basta la dirección.`;
      note.classList.remove("hidden");
      return;
    }
    if (hours && !textHasHours(hours)) {
      note.textContent = "Falta el horario, por ejemplo «lun a sáb 9am-7pm».";
      note.classList.remove("hidden");
      return;
    }
    note.textContent = "";
    note.classList.add("hidden");
  }

  function fitBizTextareas(root = $("ai-setup-panel")) {
    root?.querySelectorAll("textarea").forEach((el) => {
      if (!el.getClientRects().length) return;
      el.style.height = "auto";
      el.style.height = `${Math.min(Math.max(el.scrollHeight, 72), 320)}px`;
    });
  }

  function renderAiList() {
    const panel = $("ai-setup-panel");
    if (!panel) return;
    const r = state.aiProfile?.readiness;
    const item = (key) => r?.items?.find((i) => i.key === key);
    const val = (id) => $(id)?.value.trim() || "";
    const tips = state.aiProfile?.tips || [];
    const openQ = (state.aiQuestions || []).filter((q) => q.status === "open").length;
    const shortcuts = (state.quickShortcuts || []).length;
    const activeFlows = (state.aiFlows || []).filter((f) => f.active !== false).length;
    const calendars = (state.availability || []).length;
    const hours = Number($("followup-hours")?.value || 0);
    const alertCount = state.onboarding?.alertCount;
    const required = (key, id) => {
      const it = item(key);
      if (!it) return { sub: val(id) ? "Listo" : "Opcional", mark: val(id) ? "ok" : "" };
      if (it.done) return { sub: "Listo", mark: "ok" };
      if (key === "payments" && val(id)) return { sub: "Falta el número o la cuenta", mark: "todo" };
      return { sub: "Falta", mark: "todo" };
    };
    const products = required("products", "biz-products");
    const prices = item("prices");
    const invTip = tips.find((t) => t.action === "inventory");
    if (prices && !prices.done && products.mark === "ok") Object.assign(products, { sub: "Faltan los precios", mark: "todo" });
    else if (invTip && products.mark === "ok") Object.assign(products, { sub: invTip.label, mark: "tip" });
    const location = required("location", "biz-hours");
    const hoursText = val("biz-hours");
    const bookingHours = !!state.onboarding?.bookingEnabled && state.onboarding?.openTime && state.onboarding?.closeTime;
    if (hoursText && !textHasHours(hoursText) && !bookingHours) {
      location.sub = "Falta el horario";
      location.mark = "todo";
    } else if (location.mark === "ok" && bookingHours && !textHasHours(hoursText)) {
      location.sub = "Listo";
    }
    const priceField = $("biz-prices-field");
    if (priceField) priceField.classList.toggle("hidden", !val("biz-prices"));
    renderProductsPriceNote();
    renderHoursNote();
    const rows = {
      negocio: {
        sub: val("biz-name") || "Ponle nombre",
        mark: val("biz-name") ? "ok" : "todo",
      },
      productos: products,
      pagos: required("payments", "biz-payments"),
      envios: required("delivery", "biz-delivery"),
      horario: location,
      estilo: { sub: val("biz-tone") || val("biz-restrictions") ? "Listo" : "Tono y lo que no debe decir", mark: val("biz-tone") || val("biz-restrictions") ? "ok" : "" },
      promociones: { sub: val("biz-promotions") ? "Listo" : "Para negociar mejor", mark: val("biz-promotions") ? "ok" : "" },
      temporada: { sub: val("biz-seasonal") ? "Listo" : "Qué ofrecer según la fecha", mark: val("biz-seasonal") ? "ok" : "" },
      disponibilidad: {
        sub: calendars ? `${calendars} ${calendars === 1 ? "calendario" : "calendarios"}` : "Booking, Airbnb o Google",
        mark: calendars ? "ok" : "",
      },
      pagina: {
        sub: state.siteConnection?.allowed === false
          ? "Va en el plan Pro"
          : state.siteConnection?.connected
            ? "Tu página conectada"
            : "La IA ve los cambios de tu página",
        mark: state.siteConnection?.connected ? "ok" : "",
      },
      cambio: { sub: "El cambio o lo que te pasa", mark: "" },
      probar: { sub: "Escríbele como si fueras un cliente", mark: tips.some((t) => t.action === "try-ai") ? "tip" : "" },
      respuestas: { sub: openQ ? `${openQ} por responder` : "Nada pendiente", mark: openQ ? "count" : "", count: openQ },
      flujos: {
        sub: activeFlows ? `La IA los envía sola · ${activeFlows} ${activeFlows === 1 ? "activo" : "activos"}` : "La IA los envía sola, en orden",
        mark: activeFlows ? "ok" : "",
      },
      atajos: { sub: shortcuts ? `Los envías tú con un clic · ${shortcuts}` : "Los envías tú con un clic", mark: "" },
      oficiales: {
        sub: state.answerRules?.count ? `${state.answerRules.count} preguntas con su respuesta` : "Sube tus preguntas y respuestas",
        mark: state.answerRules?.count ? "ok" : "",
      },
      avisos: {
        sub: alertCount ? `${alertCount} ${alertCount === 1 ? "número recibe" : "números reciben"} los avisos` : "Nadie recibe los avisos",
        mark: tips.some((t) => t.action === "alerts") || alertCount === 0 ? "tip" : alertCount ? "ok" : "",
      },
      seguimiento: { sub: hours ? `Después de ${hours} ${hours === 1 ? "hora" : "horas"} sin respuesta` : "Apagado", mark: hours ? "ok" : "" },
    };
    const deliveryRow = panel.querySelector('[data-ai-open="envios"]');
    if (r && !item("delivery")) $("ai-optional-group")?.after(deliveryRow);
    else panel.querySelector('[data-ai-open="horario"]')?.before(deliveryRow);
    panel.querySelector('[data-ai-open="cambio"]')?.classList.toggle("hidden", !state.canManageGlobal);
    for (const [name, row] of Object.entries(rows)) setSplitRow(panel, name, row.sub, row.mark, row.count);
    const ready = !r || r.ready;
    const status = $("ai-list-status");
    if (r) {
      status.textContent = ready
        ? "Lista para vender"
        : `${r.done} de ${r.total} listos · ${state.tenant?.ai_autostart_pending ? "se enciende sola al terminar" : "complétala para encenderla"}`;
      $("ai-list-bar").style.width = `${Math.round((r.done / Math.max(1, r.total)) * 100)}%`;
    }
    panel.classList.toggle("is-ready", ready);
    fitBizTextareas(panel);
  }

  const PHOTO_WORDS = /fot|imag|pic|se ve|luce/i;

  function asksForPhotos(q) {
    return PHOTO_WORDS.test(`${q.topic} ${q.question || ""}`);
  }

  function plainWords(text) {
    return (text || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().match(/\w{3,}/g) || [];
  }

  function guessProductFor(q) {
    const said = new Set(plainWords(`${q.topic} ${q.question || ""}`));
    let best = null;
    let bestScore = 0;
    for (const p of state.products || []) {
      const score = plainWords(p.name).filter((w) => said.has(w)).length;
      if (score > bestScore) [best, bestScore] = [p, score];
    }
    return best;
  }

  function aiQuestionPhotoBlock(q) {
    const products = state.products || [];
    if (!products.length) {
      return `<p class="ai-question-photo muted small">¿Pidió fotos? Agrega ese producto en <button type="button" class="link-btn ai-question-inventory">Inventario</button> y súbelas ahí: la IA las mandará sola.</p>`;
    }
    const guess = guessProductFor(q);
    const options = products
      .map((p) => `<option value="${escapeHtml(p.id)}"${guess?.id === p.id ? " selected" : ""}>${escapeHtml(p.name)}</option>`)
      .join("");
    return `
      <div class="ai-question-photo">
        <span class="small">Responde con fotos: quedan guardadas en</span>
        <select class="ai-question-product" aria-label="Producto de la foto">${options}</select>
        <label class="btn ghost small ai-question-photo-btn">Subir foto
          <input type="file" class="ai-question-photo-input" accept="image/jpeg,image/png,image/webp" hidden />
        </label>
      </div>`;
  }

  async function answerQuestionWithPhoto(item, file) {
    const productId = item.querySelector(".ai-question-product")?.value;
    if (!file || !productId) return;
    const fd = new FormData();
    fd.append("file", file);
    fd.append("product_id", productId);
    item.querySelectorAll("button, select, input").forEach((el) => { el.disabled = true; });
    setAiQuestionsStatus("Subiendo foto…");
    try {
      await api(`/ai-questions/${item.dataset.id}/photo`, { method: "POST", body: fd }, 30000);
      setAiQuestionsStatus("✓ Listo — la próxima vez que la pidan, la IA manda la foto sola");
      state.products = await api("/products").catch(() => state.products);
      await loadAiQuestions();
    } catch (err) {
      setAiQuestionsStatus(err.message);
      item.querySelectorAll("button, select, input").forEach((el) => { el.disabled = false; });
    }
  }

  function aiQuestionRow(q) {
    const ro = !state.canManageGlobal;
    const learned = q.status === "answered";
    const times = q.times_asked > 1 ? `Te lo han preguntado ${q.times_asked} veces` : "";
    return `
      <li class="ai-question${learned ? " is-learned" : ""}" data-id="${escapeHtml(q.id)}">
        <div class="ai-question-head">
          <strong>${escapeHtml(q.topic)}</strong>
          ${times ? `<span class="ai-question-times">${times}</span>` : ""}
        </div>
        ${q.question ? `<p class="ai-question-quote">«${escapeHtml(q.question)}»</p>` : ""}
        ${!learned && !ro && asksForPhotos(q) ? aiQuestionPhotoBlock(q) : ""}
        <textarea rows="2" maxlength="1000" placeholder="Escribe la respuesta como se la darías a un cliente" ${ro ? "disabled" : ""}>${escapeHtml(q.answer || "")}</textarea>
        <div class="ai-question-actions">
          <button type="button" class="btn primary small ai-question-save" ${ro ? "disabled" : ""}>${learned ? "Actualizar" : "Enseñar a la IA"}</button>
          <button type="button" class="btn ghost small ai-question-delete" ${ro ? "disabled" : ""}>${learned ? "Olvidar" : "Descartar"}</button>
          ${!learned && q.conversation_id
            ? `<button type="button" class="btn-link ai-question-chat" data-chat-id="${escapeHtml(q.conversation_id)}">Ver el chat</button>`
            : ""}
        </div>
      </li>`;
  }

  function renderAiQuestions() {
    renderAiQuestionsBadge();
    const rows = state.aiQuestions || [];
    const open = rows.filter((q) => q.status === "open");
    const learned = rows.filter((q) => q.status === "answered");
    $("ai-questions-list").innerHTML = open.length
      ? open.map(aiQuestionRow).join("")
      : '<li class="muted">Por ahora la IA ha podido responder todo lo que le preguntan.</li>';
    $("ai-learned-wrap").classList.toggle("hidden", !learned.length);
    $("ai-learned-summary").textContent = `Lo que la IA ya aprendió (${learned.length})`;
    $("ai-learned-list").innerHTML = learned.map(aiQuestionRow).join("");
  }

  async function loadAiQuestions({ badgeOnly = false } = {}) {
    try {
      state.aiQuestions = await api("/ai-questions");
    } catch (err) {
      if (!badgeOnly) setAiQuestionsStatus(err.message);
      return;
    }
    const needsProducts = state.aiQuestions.some((q) => q.status === "open" && asksForPhotos(q));
    if (!badgeOnly && needsProducts && !state.products && state.canManageGlobal) {
      state.products = await api("/products").catch(() => []);
    }
    if (badgeOnly) renderAiQuestionsBadge();
    else renderAiQuestions();
  }

  async function saveAiQuestion(item) {
    const input = item.querySelector("textarea");
    const answer = input.value.trim();
    if (!answer) {
      input.focus();
      setAiQuestionsStatus("Escribe la respuesta para que la IA la aprenda");
      return;
    }
    item.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    setAiQuestionsStatus("Guardando…");
    try {
      const res = await api(`/ai-questions/${item.dataset.id}`, { method: "PUT", body: JSON.stringify({ answer }) });
      setAiQuestionsStatus(
        res.client_notified
          ? "✓ Listo — la IA ya lo sabe y le está confirmando al cliente que preguntó"
          : "✓ Listo — la IA ya lo sabe y lo usará en todos tus chats",
      );
      await loadAiQuestions();
    } catch (err) {
      setAiQuestionsStatus(err.message);
      item.querySelectorAll("button").forEach((b) => { b.disabled = false; });
    }
  }

  async function deleteAiQuestion(item) {
    const learned = item.classList.contains("is-learned");
    try {
      await api(`/ai-questions/${item.dataset.id}`, { method: "DELETE" });
      setAiQuestionsStatus(learned ? "La IA olvidó esa respuesta" : "Pregunta descartada");
      await loadAiQuestions();
    } catch (err) {
      setAiQuestionsStatus(err.message);
    }
  }

  function renderBizSummary(profile) {
    const list = $("biz-summary-list");
    if (!list) return;
    const sells = Boolean(profile?.payment_methods);
    $("biz-preview-title").textContent = sells ? "Tu IA venderá sola sabiendo esto" : "Tu IA atenderá sabiendo esto";
    $("biz-preview-note").textContent = sells
      ? "Responde, envía tu catálogo, toma el pedido con la dirección y comparte cómo pagarte. Te avisa a los números de «Alertas por WhatsApp» (abajo) cuando entra un pedido y cuando llega el comprobante."
      : "Saluda, responde preguntas, envía atajos (menú, fotos…) y te pasa el chat cuando quieran comprar. Cuéntale cómo te pagan y cerrará la venta sola.";
    const lines = profile?.ai_summary || [];
    if (!lines.length) {
      list.innerHTML = '<li class="muted">Completa las preguntas y guarda.</li>';
      return;
    }
    list.innerHTML = lines.map((line) => `<li><span class="biz-check">✓</span> ${escapeHtml(line)}</li>`).join("");
  }

  function updateAiSetupControls() {
    const ro = !state.canManageGlobal;
    BIZ_FIELD_IDS.forEach((id) => {
      const el = $(id);
      if (el) el.disabled = ro;
    });
    document.querySelectorAll(".ai-pane-save").forEach((b) => { b.disabled = ro; });
    ["alert-threshold", "alert-save-btn", "alert-test-btn", "followup-hours"].forEach((id) => {
      const el = $(id);
      if (el) el.disabled = ro;
    });
    document.querySelectorAll("#alert-recipients input, #alert-recipients select, #alert-recipients button")
      .forEach((el) => { el.disabled = ro; });
    updateAlertAddButton();
  }

  function alertRecipientRow(r) {
    const scope = r.scope === "sales" ? "sales" : "all";
    return `
      <div class="alert-recipient">
        <input type="text" class="alert-name" maxlength="60" placeholder="Nombre (ej. Carlos, despachos)" value="${escapeHtml(r.name || "")}" />
        <input type="tel" class="alert-phone" maxlength="32" placeholder="+57 300 123 4567" value="${escapeHtml(r.phone || "")}" />
        <select class="alert-scope" aria-label="Qué alertas recibe">
          <option value="all"${scope === "all" ? " selected" : ""}>Todas las alertas</option>
          <option value="sales"${scope === "sales" ? " selected" : ""}>Solo ventas y citas</option>
        </select>
        <button type="button" class="alert-remove" aria-label="Quitar número" title="Quitar">×</button>
      </div>`;
  }

  function renderAlertRecipients(list) {
    const rows = list && list.length ? list : [{ name: "", phone: "", scope: "all" }];
    $("alert-recipients").innerHTML = rows.map(alertRecipientRow).join("");
    document.querySelectorAll("#alert-recipients .alert-phone").forEach(enhancePhoneInput);
    updateAlertAddButton();
  }

  function readAlertRecipients() {
    return [...document.querySelectorAll("#alert-recipients .alert-recipient")].map((row) => ({
      name: row.querySelector(".alert-name").value.trim(),
      phone: getPhoneValue(row.querySelector(".alert-phone")),
      scope: row.querySelector(".alert-scope").value,
    }));
  }

  function updateAlertAddButton() {
    const btn = $("alert-add-btn");
    if (!btn) return;
    const count = document.querySelectorAll("#alert-recipients .alert-recipient").length;
    btn.classList.toggle("hidden", count >= alertRecipientLimit);
    btn.disabled = !state.canManageGlobal;
  }

  function addAlertRecipient() {
    if (!state.canManageGlobal) return;
    const current = readAlertRecipients();
    if (current.length >= alertRecipientLimit) return;
    renderAlertRecipients([...current, { name: "", phone: "", scope: current.length ? "sales" : "all" }]);
    const names = document.querySelectorAll("#alert-recipients .alert-name");
    names[names.length - 1]?.focus();
  }

  function removeAlertRecipient(button) {
    if (!state.canManageGlobal) return;
    button.closest(".alert-recipient")?.remove();
    if (!document.querySelector("#alert-recipients .alert-recipient")) renderAlertRecipients([]);
    updateAlertAddButton();
  }

  function setAlertStatus(text) {
    setStatusText("alert-save-status", text);
  }

  const OWN_ALERT_NUMBER =
    "Ese es el WhatsApp de tu negocio: el aviso te llegaría como un mensaje a ti mismo, sin sonar, " +
    "y no te enterarías. Pon tu número personal o el de quien atiende.";

  function isBusinessNumber(phone) {
    const own = phoneTailDigits(state.wa?.phone_number);
    return Boolean(own) && phoneTailDigits(phone) === own;
  }

  function checkAlertRecipients() {
    const clashes = [];
    document.querySelectorAll("#alert-recipients .alert-recipient").forEach((row) => {
      const input = row.querySelector(".alert-phone");
      const own = isBusinessNumber(getPhoneValue(input));
      row.classList.toggle("is-own-number", own);
      input.setAttribute("aria-invalid", own ? "true" : "false");
      if (own) clashes.push(input);
    });
    $("alert-warning").textContent = clashes.length ? OWN_ALERT_NUMBER : "";
    $("alert-warning").classList.toggle("hidden", !clashes.length);
    return clashes;
  }

  function fillInterestAlert(cfg) {
    const limit = Number(cfg?.max_recipients);
    alertRecipientLimit = Number.isFinite(limit) && limit > 0 ? limit : MAX_ALERT_RECIPIENTS;
    const hint = document.querySelector("#alerts-card .ai-field-hint");
    if (hint) hint.textContent = `Con indicativo. Hasta ${alertRecipientLimit}: tú, el encargado o quienes despachan.`;
    renderAlertRecipients(cfg?.recipients || []);
    $("alert-warning").textContent = cfg?.warning || "";
    $("alert-warning").classList.toggle("hidden", !cfg?.warning);
    if (state.wa?.phone_number) checkAlertRecipients();
    if (cfg) {
      state.onboarding.alertCount = (cfg.recipients || []).length;
      renderOnboarding();
      renderAvisosDot();
    }
    updateAiSetupControls();
    $("alert-threshold").value = cfg?.alert_threshold || 10;
    const pending = $("alert-pending");
    if (pending) {
      const n = cfg?.pending_count || 0;
      pending.textContent = n
        ? `Ahora mismo tienes ${n} interesado${n === 1 ? "" : "s"} sin responder.`
        : "Ahora mismo no tienes interesados sin responder.";
    }
  }

  async function loadInterestAlert() {
    setAlertStatus("");
    try {
      fillInterestAlert(await api("/tenants/me/interest-alert"));
    } catch (err) {
      setAlertStatus(err.message);
    }
  }

  async function saveInterestAlert() {
    if (!state.canManageGlobal) return;
    const clashes = checkAlertRecipients();
    if (clashes.length) {
      const field = clashes[0].closest(".phone-field") || clashes[0];
      field.scrollIntoView({ behavior: "smooth", block: "center" });
      clashes[0].focus({ preventScroll: true });
      if (!reducedMotion.matches) {
        field.animate(
          [{ transform: "none" }, { transform: "translateX(-6px)" }, { transform: "translateX(5px)" },
            { transform: "translateX(-3px)" }, { transform: "none" }],
          { duration: 320, easing: "ease-out" }
        );
      }
      setAlertStatus("");
      return;
    }
    $("alert-save-btn").disabled = true;
    setAlertStatus("Guardando…");
    try {
      const cfg = await api("/tenants/me/interest-alert", {
        method: "PUT",
        body: JSON.stringify({
          recipients: readAlertRecipients(),
          alert_threshold: Number($("alert-threshold").value) || 10,
        }),
      });
      fillInterestAlert(cfg);
      refreshReadinessSoon();
      const n = (cfg.recipients || []).length;
      setAlertStatus(
        n
          ? `✓ Guardado — ${n === 1 ? "1 número recibirá" : `${n} números recibirán`} las alertas`
          : "✓ Alertas desactivadas"
      );
    } catch (err) {
      setAlertStatus(err.message);
    } finally {
      updateAiSetupControls();
    }
  }

  function setFollowupStatus(text) {
    setStatusText("followup-status", text);
  }

  async function loadFollowup() {
    setFollowupStatus("");
    try {
      const cfg = await api("/tenants/me/followup");
      $("followup-hours").value = String(cfg.followup_hours);
    } catch (err) {
      setFollowupStatus(err.message);
    }
    renderAiList();
  }

  async function saveFollowup() {
    if (!state.canManageGlobal) return;
    const select = $("followup-hours");
    select.disabled = true;
    setFollowupStatus("Guardando…");
    try {
      const cfg = await api("/tenants/me/followup", {
        method: "PUT",
        body: JSON.stringify({ followup_hours: Number(select.value) }),
      });
      select.value = String(cfg.followup_hours);
      const h = cfg.followup_hours;
      setFollowupStatus(
        h ? `✓ Guardado — le escribe una vez a las ${h} hora${h === 1 ? "" : "s"} sin respuesta` : "✓ Seguimiento apagado"
      );
    } catch (err) {
      setFollowupStatus(err.message);
      await loadFollowup();
    } finally {
      updateAiSetupControls();
      renderAiList();
    }
  }

  async function testInterestAlert() {
    if (!state.canManageGlobal) return;
    $("alert-test-btn").disabled = true;
    setAlertStatus("Enviando prueba…");
    try {
      await api("/tenants/me/interest-alert/test", { method: "POST" }, 20000);
      setAlertStatus("✓ Prueba enviada a todos los números guardados — revisen su WhatsApp");
    } catch (err) {
      setAlertStatus(err.message);
    } finally {
      updateAiSetupControls();
    }
  }

  function setBizSaveStatus(text) {
    setStatusText("biz-save-status", text);
  }

  async function loadAiSetupPanel() {
    setBizSaveStatus("");
    try {
      const profile = await api("/outbound/business-profile");
      state.aiProfile = profile;
      fillBizForm(profile);
      bizLastSaved = JSON.stringify(readBizForm());
    } catch (err) {
      setBizSaveStatus(err.message);
      fillBizForm(null);
    }
    if (!isPhoneLayout() && !$("ai-setup-panel").classList.contains("is-open")) {
      openAiPane(defaultAiPane(), { animate: false });
    }
    await Promise.all([loadQuickShortcuts(), loadInterestAlert(), loadFollowup(), loadAiQuestions(), loadAvailability(), loadSiteConnection(), loadFlows(), loadAnswerRules()]);
    renderAiShortcutsSummary();
    renderFlows();
  }

  async function loadInventoryPanel() {
    setProductsStatus("");
    await Promise.all([loadQuickShortcuts(), loadProducts()]);
  }

  async function loadProducts() {
    let stopSkel = () => {};
    if (!state.productsLoaded) {
      $("products-empty").classList.add("hidden");
      stopSkel = showSkeleton($("products-list"), "list", 4, 0);
    }
    try {
      state.products = await api("/products");
    } catch {
      state.products = [];
    }
    stopSkel();
    state.productsLoaded = true;
    renderProducts();
    await loadShopify();
  }

  async function loadShopify() {
    if (!state.canManageGlobal) {
      $("shopify-connect")?.classList.add("hidden");
      return;
    }
    $("shopify-connect")?.classList.remove("hidden");
    try {
      state.shopify = await api("/shopify");
    } catch {
      state.shopify = null;
    }
    renderShopify();
  }

  function renderShopify() {
    const conn = state.shopify;
    const allowed = !!conn?.allowed;
    const connected = !!conn?.connected;
    $("shopify-plan-note")?.classList.toggle("hidden", allowed || !conn);
    $("shopify-connect-form")?.classList.toggle("hidden", !allowed || connected);
    $("shopify-connected")?.classList.toggle("hidden", !connected);
    if (!connected) return;
    $("shopify-connected-name").textContent = conn.shop_name || conn.shop || "Tu tienda";
    $("shopify-connected-state").textContent = conn.status === "ok" ? "· Conectada" : "· Hay que revisarla";
    const count = Number(conn.product_count || 0);
    $("shopify-connected-note").textContent = conn.last_error
      || (count === 1 ? "La IA ya ve 1 producto de Shopify, con su precio y su stock." : `La IA ya ve ${count} productos de Shopify, con su precio y su stock.`);
  }

  async function connectShopify() {
    const status = $("shopify-status");
    const shop = $("shopify-shop").value.trim();
    const token = $("shopify-token").value.trim();
    if (!shop || !token) {
      status.textContent = "Pega el dominio de la tienda y el token de la app.";
      return;
    }
    status.textContent = "Conectando con Shopify…";
    try {
      state.shopify = await api("/shopify/connect", { method: "POST", body: JSON.stringify({ shop, token }) }, 45000);
      $("shopify-token").value = "";
      status.textContent = "Tienda conectada. El catálogo ya quedó en Inventario.";
      renderShopify();
      await loadProducts();
    } catch (err) {
      status.textContent = err.message;
    }
  }

  async function syncShopify() {
    const status = $("shopify-status");
    status.textContent = "Actualizando el catálogo…";
    try {
      state.shopify = await api("/shopify/sync", { method: "POST" }, 45000);
      status.textContent = "Catálogo actualizado.";
      renderShopify();
      await loadProducts();
    } catch (err) {
      status.textContent = err.message;
    }
  }

  async function disconnectShopify() {
    if (!confirm("¿Desconectar Shopify? Los productos que ya están en Inventario se quedan.")) return;
    try {
      state.shopify = await api("/shopify", { method: "DELETE" });
      $("shopify-status").textContent = "Desconectado.";
      renderShopify();
    } catch (err) {
      $("shopify-status").textContent = err.message;
    }
  }

  async function loadOrders() {
    if (!state.orders) {
      $("orders-empty").classList.add("hidden");
      showSkeleton($("orders-ready"), "cards", 2, 0);
      showSkeleton($("orders-pending"), "cards", 1, 0);
    }
    try {
      state.orders = await api("/orders");
      if (state.subscription?.quotes_allowed) {
        state.salesDocs = await api("/sales-documents").catch(() => state.salesDocs);
      }
      state.siigo = await api("/siigo").catch(() => state.siigo);
      state.sheets = await api("/orders/sheets").catch(() => state.sheets);
      state.mail = await api("/mail").catch(() => state.mail);
    } catch {
      state.orders = state.orders || [];
    }
    renderOrders();
    renderSiigo();
    renderSheets();
    renderMail();
  }

  function setOrdersStatus(text) {
    setStatusText("orders-status", text);
  }

  function orderCard(o) {
    const who = o.customer || o.contact_name || o.contact_phone || "Cliente";
    const rows = [
      ["Total", o.total],
      ["Entrega", o.delivery],
      ["Pago", o.payment],
      ["Guía", o.tracking],
    ]
      .filter(([, v]) => v)
      .map(([k, v]) => `<div><dt>${k}</dt><dd>${escapeHtml(v)}</dd></div>`)
      .join("");
    const when = o.status === "dispatched" ? `Despachado ${formatTime(o.dispatched_at)}` : formatTime(o.created_at);
    const proof = o.payment_proof && o.status === "ready"
      ? '<span class="order-flag">Comprobante sin verificar</span>'
      : "";
    const chat = o.conversation_id
      ? `<button type="button" class="btn ghost small" data-order-chat="${o.conversation_id}">Ver chat</button>`
      : "";
    const receipt = quotesAllowed() && (o.status === "ready" || o.status === "dispatched")
      ? `<button type="button" class="btn ghost small" data-order-receipt="${o.id}">${receiptForOrder(o.id) ? "Ver recibo" : "Emitir recibo"}</button>`
      : "";
    const invoice = invoiceForOrder(o.id);
    const paid = o.status === "ready" || o.status === "dispatched";
    const siigoReady = !!state.siigo?.allowed && !!state.siigo?.connected;
    const invoiceBtn = state.canWrite && paid && siigoReady
      ? `<button type="button" class="btn ghost small" data-order-invoice="${o.id}">${invoice ? "Ver factura" : "Revisar y facturar"}</button>`
      : "";
    const sheetBtn = state.canWrite && paid
      ? `<button type="button" class="btn ghost small" data-order-sheet="${o.id}">${o.invoice_done ? "Ver ficha" : "Datos para facturar"}</button>`
      : "";
    const mailReady = !!state.mail?.connected && (state.mail?.recipients || []).length > 0;
    const mailBtn = state.canWrite && paid && mailReady && !o.mail_notice_sent_at
      ? `<button type="button" class="btn ghost small" data-order-mail="${o.id}">Avisar por correo</button>`
      : "";
    let actions = chat;
    if (state.canWrite && o.status === "ready") {
      actions = `<button type="button" class="btn primary small" data-order-dispatch="${o.id}">Marcar despachado</button>${mailBtn}${receipt}${sheetBtn}${invoiceBtn}${chat}<button type="button" class="btn ghost small" data-order-cancel="${o.id}">Cancelar</button>`;
    } else if (state.canWrite && o.status === "pending") {
      actions = `<button type="button" class="btn ghost small" data-order-paid="${o.id}">Ya pagó</button>${chat}<button type="button" class="btn ghost small" data-order-cancel="${o.id}">Cancelar</button>`;
    } else if (receipt || sheetBtn || invoiceBtn || mailBtn) {
      actions = `${mailBtn}${receipt}${sheetBtn}${invoiceBtn}${chat}`;
    }
    const stampClass = invoice?.stamp_status === "Accepted" ? " is-ok" : invoice?.stamp_status === "Rejected" ? " is-bad" : "";
    const stamp = invoice
      ? `<p class="order-stamp${stampClass}">${escapeHtml(invoice.number || "Factura")} · ${escapeHtml(invoice.stamp_label || "")}</p>`
      : paid && o.invoice_done
        ? `<p class="order-stamp is-ok">Facturada. La emitió una persona.</p>`
        : paid
          ? `<p class="order-stamp">Lista para facturar. La emite una persona.</p>`
          : o.invoice_requested
            ? `<p class="order-stamp">Pidió factura. Queda lista cuando confirmes el pago.</p>`
            : "";
    const mailStamp = o.mail_notice_sent_at
      ? `<p class="order-stamp is-ok">El equipo ya recibió el aviso por correo.</p>`
      : "";
    return `
      <article class="order-card${o.status === "cancelled" ? " is-cancelled" : ""}" data-order-id="${o.id}">
        <header class="order-head">
          <strong>${escapeHtml(o.items)}</strong>
          <span class="muted small">${escapeHtml(when)}</span>
        </header>
        <p class="order-who">${escapeHtml(who)}${o.contact_phone && o.contact_phone !== who ? ` · ${escapeHtml(o.contact_phone)}` : ""} ${proof}</p>
        ${rows ? `<dl class="order-details">${rows}</dl>` : ""}
        ${stamp}
        ${mailStamp}
        <div class="order-dispatch hidden">
          <input type="text" maxlength="120" placeholder="Número de guía (opcional)" />
          <label><input type="checkbox" checked /> Avisarle al cliente por WhatsApp</label>
          <div class="alert-actions">
            <button type="button" class="btn primary small" data-order-confirm="${o.id}">Confirmar despacho</button>
            <button type="button" class="btn ghost small" data-order-back>Volver</button>
          </div>
        </div>
        <div class="order-invoice hidden">${invoiceFormHtml(o, invoice)}</div>
        <div class="order-invoice order-sheet hidden"></div>
        <div class="alert-actions order-actions">${actions}</div>
      </article>`;
  }

  function renderOrders() {
    const orders = state.orders || [];
    const groups = {
      ready: orders.filter((o) => o.status === "ready"),
      pending: orders.filter((o) => o.status === "pending"),
      done: orders.filter((o) => o.status === "dispatched" || o.status === "cancelled"),
    };
    for (const [key, list] of Object.entries(groups)) {
      $(`orders-${key}`).innerHTML = list.map(orderCard).join("");
      $(`orders-${key}-empty`).classList.toggle("hidden", list.length > 0);
    }
    renderOrdersEmpty(orders.length === 0);
    const panel = $("orders-panel");
    setSplitRow(panel, "ready", null, groups.ready.length ? "count" : "", groups.ready.length);
    setSplitRow(panel, "pending", null, groups.pending.length ? "count" : "", groups.pending.length);
    setSplitRow(panel, "done", groups.done.length ? `${groups.done.length} en el último mes` : "Los del último mes");
    const siigo = state.siigo;
    const siigoSub = !siigo ? "Factura electrónica" : !siigo.allowed ? "Va en el plan Escala" : siigo.connected ? "Conectado" : "Sin conectar";
    setSplitRow(panel, "siigo", siigoSub, siigo?.allowed && !siigo.connected ? "todo" : "");
    const sheets = state.sheets;
    const pendingSheet = Number(sheets?.pending || 0);
    const sheetsSub = !sheets
      ? "Pedidos listos para facturar"
      : sheets.last_error
        ? "Hay que revisarla"
        : sheets.connected
          ? pendingSheet
            ? pendingSheet === 1
              ? "1 pedido por facturar"
              : `${pendingSheet} pedidos por facturar`
            : "Conectado"
          : "Sin conectar";
    setSplitRow(
      panel,
      "sheets",
      sheetsSub,
      sheets?.last_error || (sheets && !sheets.connected) ? "todo" : pendingSheet ? "count" : "",
      pendingSheet,
    );
    const mail = state.mail;
    const mailSub = !mail
      ? "Aviso cuando se cierra una venta"
      : mail.last_error
        ? "Hay que revisarlo"
        : mail.connected
          ? mail.mode === "ai"
            ? "La IA avisa al cerrar"
            : "Una persona avisa"
          : "Sin conectar";
    setSplitRow(panel, "mail", mailSub, mail?.last_error || (mail && !mail.connected) ? "todo" : "");
    pickOrdersPane();
    const badge = $("orders-badge");
    badge.textContent = String(groups.ready.length);
    badge.classList.toggle("hidden", !groups.ready.length);
    syncOrdersTab();
  }

  function pickOrdersPane() {
    if (!ordersAutoPane || !state.orders) return;
    const orders = state.orders;
    const has = (s) => orders.some((o) => o.status === s);
    const name = !orders.length ? "empty" : has("ready") ? "ready" : has("pending") ? "pending" : "done";
    openSplitPane($("orders-panel"), name, { animate: false });
  }

  let ordersEmptyAction = null;
  function renderOrdersEmpty(empty) {
    $("orders-empty").classList.toggle("hidden", !empty);
    if (!empty) return;
    const off = aiOffReason();
    const aiOn = !off && !!state.tenant?.ai_global_enabled;
    let text = "Todavía no hay pedidos. En cuanto tu IA cierre la primera venta, aparece aquí.";
    ordersEmptyAction = null;
    if (off) {
      const reason = (off.short || off.title).replace(/\.$/, "");
      text = `Por ahora no pueden llegar pedidos: ${reason.charAt(0).toLowerCase()}${reason.slice(1)}.`;
      ordersEmptyAction = off.action || null;
    } else if (!aiOn) {
      text = "Por ahora no pueden llegar pedidos: tu IA está apagada.";
    } else if (state.canManageGlobal) {
      text = "Todavía no hay pedidos. Pruébalo tú: escríbele a tu IA como si fueras un cliente que quiere comprar.";
      ordersEmptyAction = { label: "Probar mi IA", run: () => goToReadinessField("try-ai-input") };
    }
    $("orders-empty-text").textContent = text;
    const btn = $("orders-empty-btn");
    btn.classList.toggle("hidden", !ordersEmptyAction);
    btn.textContent = ordersEmptyAction?.label || "";
  }
  $("orders-empty-btn").addEventListener("click", () => ordersEmptyAction?.run());
  conversationList.addEventListener("click", (e) => {
    if (e.target.closest(".list-empty-btn")) listEmptyAction?.run();
  });

  function syncOrdersTab() {
    const sells = Boolean(state.aiProfile?.payment_methods);
    const siigo = state.subscription?.siigo_allowed === true;
    $("mode-orders").classList.toggle("hidden", !sells && !(state.orders || []).length && !siigo);
  }

  async function updateOrder(id, payload) {
    setOrdersStatus("Guardando…");
    try {
      const saved = await api(`/orders/${id}`, { method: "PATCH", body: JSON.stringify(payload) });
      state.orders = (state.orders || []).map((o) => (o.id === saved.id ? saved : o));
      renderOrders();
      if (saved.status === "dispatched") {
        setOrdersStatus(saved.customer_notified ? "Despachado. Ya le avisamos al cliente." : "Despachado.");
      } else {
        setOrdersStatus("");
      }
    } catch (err) {
      setOrdersStatus(err.message || "No se pudo guardar. Intenta de nuevo.");
    }
  }

  function onOrdersClick(e) {
    const btn = e.target.closest("button");
    if (!btn) return;
    const card = btn.closest(".order-card");
    const dispatchBox = card?.querySelector(".order-dispatch");
    if (btn.dataset.orderChat) {
      if (!state.conversations.some((c) => c.id === btn.dataset.orderChat)) {
        setOrdersStatus("Ese chat ya no está en tu lista (puede estar archivado).");
        return;
      }
      switchPanelMode("chats");
      selectConversation(btn.dataset.orderChat);
    } else if (btn.dataset.orderDispatch) {
      dispatchBox.classList.remove("hidden");
      card.querySelector(".order-actions").classList.add("hidden");
      dispatchBox.querySelector("input[type=text]").focus();
    } else if (btn.hasAttribute("data-order-back")) {
      dispatchBox.classList.add("hidden");
      card.querySelector(".order-actions").classList.remove("hidden");
    } else if (btn.dataset.orderConfirm) {
      btn.disabled = true;
      updateOrder(btn.dataset.orderConfirm, {
        status: "dispatched",
        tracking: dispatchBox.querySelector("input[type=text]").value.trim(),
        notify_customer: dispatchBox.querySelector("input[type=checkbox]").checked,
      });
    } else if (btn.dataset.orderPaid) {
      updateOrder(btn.dataset.orderPaid, { status: "ready" });
    } else if (btn.dataset.orderMail) {
      sendOrderMail(btn.dataset.orderMail);
    } else if (btn.dataset.orderReceipt) {
      issueOrderReceipt(btn.dataset.orderReceipt);
    } else if (btn.dataset.orderInvoice) {
      openOrderInvoice(card, btn.dataset.orderInvoice);
    } else if (btn.dataset.orderSheet) {
      openOrderSheet(card, btn.dataset.orderSheet);
    } else if (btn.hasAttribute("data-invoice-back") || btn.hasAttribute("data-sheet-back")) {
      card.querySelectorAll(".order-invoice").forEach((box) => box.classList.add("hidden"));
      card.querySelector(".order-actions")?.classList.remove("hidden");
    } else if (btn.dataset.sheetSave) {
      saveOrderSheet(card, btn.dataset.sheetSave, false);
    } else if (btn.dataset.sheetCopy) {
      saveOrderSheet(card, btn.dataset.sheetCopy, true);
    } else if (btn.dataset.sheetDone) {
      markOrderInvoiced(card, btn.dataset.sheetDone);
    } else if (btn.dataset.invoiceConfirm) {
      emitOrderInvoice(card, btn.dataset.invoiceConfirm);
    } else if (btn.dataset.invoicePdf) {
      openSiigoPdf(btn.dataset.invoicePdf);
    } else if (btn.dataset.invoiceRefresh) {
      refreshOrderInvoice(btn.dataset.invoiceRefresh);
    } else if (btn.dataset.invoiceSend) {
      sendOrderInvoice(btn.dataset.invoiceSend, card?.dataset.orderId);
    } else if (btn.dataset.orderCancel) {
      const orderId = btn.dataset.orderCancel;
      askConfirm({
        title: "¿Cancelar este pedido?",
        text: "Las unidades no vuelven solas al inventario: si quieres, súmalas en Inventario.",
        confirmLabel: "Cancelar pedido",
        danger: true,
      }).then((yes) => yes && updateOrder(orderId, { status: "cancelled" }));
    }
  }

  function invoiceForOrder(orderId) {
    return (state.siigo?.invoices || []).find((row) => row.order_id === orderId) || null;
  }

  function orderAmount(order) {
    const digits = String(order?.total || "").replace(/\D/g, "");
    return digits && digits.length <= 9 ? Number(digits) : "";
  }

  function optionList(rows, valueKey, labelKey, selected) {
    return (rows || []).map((row) => {
      const value = row[valueKey];
      const label = row[labelKey] || value;
      return `<option value="${escapeHtml(String(value))}"${String(value) === String(selected ?? "") ? " selected" : ""}>${escapeHtml(String(label))}</option>`;
    }).join("");
  }

  function invoiceFormHtml(order, invoice) {
    if (invoice) {
      const send = order.conversation_id
        ? `<button type="button" class="btn ghost small" data-invoice-send="${invoice.id}">Enviar por WhatsApp</button>`
        : "";
      return `
        <p class="muted small">${escapeHtml(invoice.stamp_error || invoice.stamp_label || "Factura en Siigo")}</p>
        <div class="alert-actions">
          <button type="button" class="btn primary small" data-invoice-pdf="${invoice.id}">Abrir PDF</button>
          ${send}
          <button type="button" class="btn ghost small" data-invoice-refresh="${invoice.id}">Actualizar estado</button>
          <button type="button" class="btn ghost small" data-invoice-back>Volver</button>
        </div>`;
    }
    const conn = state.siigo || {};
    const defaults = conn.defaults || {};
    const cities = optionList(conn.cities, "code", "name", "11001");
    const products = optionList(conn.products, "code", "name", defaults.product_code);
    const amount = orderAmount(order);
    return `
      <label class="ai-field"><span>Documento</span>
        <select data-invoice-id-type>
          <option value="13"${order.invoice_id_type === "31" ? "" : " selected"}>Cédula</option>
          <option value="31"${order.invoice_id_type === "31" ? " selected" : ""}>NIT</option>
        </select>
      </label>
      <label class="ai-field"><span>Número</span><input type="text" data-invoice-id maxlength="32" inputmode="numeric" placeholder="Cédula o NIT" value="${escapeHtml(order.invoice_number || "")}" /></label>
      <label class="ai-field"><span>Nombre o razón social</span><input type="text" data-invoice-name maxlength="120" value="${escapeHtml(order.invoice_name || order.customer || order.contact_name || "")}" /></label>
      <label class="ai-field"><span>Apellido</span><input type="text" data-invoice-last maxlength="80" placeholder="Si es cédula" /></label>
      <label class="ai-field"><span>Dirección</span><input type="text" data-invoice-address maxlength="256" value="${escapeHtml(order.delivery || "")}" /></label>
      <label class="ai-field"><span>Ciudad</span><select data-invoice-city>${cities}</select></label>
      <label class="ai-field"><span>Producto en Siigo</span><select data-invoice-product>${products}</select></label>
      <label class="ai-field"><span>Valor pagado</span><input type="number" data-invoice-amount min="1" step="1" value="${amount}" /></label>
      <label><input type="checkbox" data-invoice-paid /> Revisé los datos, el pago sí me llegó y autorizo emitir esta factura</label>
      <div class="alert-actions">
        <button type="button" class="btn primary small" data-invoice-confirm="${order.id}">Emitir factura en Siigo</button>
        <button type="button" class="btn ghost small" data-invoice-back>Volver</button>
      </div>`;
  }

  function fillSelect(id, rows, valueKey, labelKey, selected, emptyLabel) {
    const el = $(id);
    if (!el) return;
    const empty = emptyLabel ? `<option value="">${escapeHtml(emptyLabel)}</option>` : "";
    el.innerHTML = empty + optionList(rows, valueKey, labelKey, selected);
  }

  function sheetsWhen(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleString("es-CO", { dateStyle: "medium", timeStyle: "short" });
  }

  function renderSheets() {
    const conn = state.sheets;
    const owner = !!state.canManageGlobal;
    const available = conn?.available !== false;
    const connected = !!conn?.connected;
    $("sheets-unavailable")?.classList.toggle("hidden", available || !conn);
    $("sheets-intro")?.classList.toggle("hidden", connected);
    $("sheets-steps")?.classList.toggle("hidden", connected);
    $("sheets-connect-form")?.classList.toggle("hidden", !owner || connected || !available);
    $("sheets-connected")?.classList.toggle("hidden", !connected);
    $("sheets-agent-note")?.classList.toggle("hidden", owner || connected || !available);
    $("sheets-disconnect")?.classList.toggle("hidden", !owner);
    $("sheets-sync")?.classList.toggle("hidden", !owner);
    if (!connected) return;
    $("sheets-connected-name").textContent = conn.email || "Google Sheets";
    const pending = Number(conn.pending || 0);
    $("sheets-pending").textContent = pending
      ? pending === 1
        ? "Hay 1 pedido todavía sin facturar."
        : `Hay ${pending} pedidos todavía sin facturar.`
      : "No hay pedidos pendientes de facturar.";
    const when = sheetsWhen(conn.synced_at);
    $("sheets-synced").textContent = when ? `Última actualización: ${when}.` : "Todavía no se ha actualizado.";
    const error = $("sheets-error");
    error.textContent = conn.last_error || "";
    error.classList.toggle("hidden", !conn.last_error);
    const open = $("sheets-open");
    if (conn.url) {
      open.href = conn.url;
      open.classList.remove("hidden");
    } else {
      open.removeAttribute("href");
      open.classList.add("hidden");
    }
  }

  function mailRecipients() {
    return ($("mail-recipients")?.value || "")
      .split(/[\n,;]+/)
      .map((item) => item.trim())
      .filter(Boolean);
  }

  function mailMode() {
    return document.querySelector('input[name="mail-mode"]:checked')?.value || "manual";
  }

  function syncMailProvider() {
    const other = $("mail-provider")?.value === "other";
    $("mail-other-fields")?.classList.toggle("hidden", !other);
    const note = $("mail-provider-note");
    if (!note) return;
    const provider = $("mail-provider")?.value;
    note.textContent = provider === "microsoft"
      ? "En 365 usa la clave de la cuenta o una clave de aplicación. Si el administrador apagó el envío SMTP, tiene que activarlo."
      : provider === "google"
        ? "En Google usa una clave de aplicación, no la clave normal de la cuenta."
        : provider === "zoho"
          ? "En Zoho usa la clave de la cuenta o una clave de aplicación."
          : "Escribe el servidor que te dio tu proveedor. El puerto suele ser 587.";
  }

  function renderMail() {
    const conn = state.mail;
    const owner = !!state.canManageGlobal;
    const connected = !!conn?.connected;
    $("mail-connect-form")?.classList.toggle("hidden", !owner || connected);
    $("mail-connected")?.classList.toggle("hidden", !connected);
    $("mail-disconnect")?.classList.toggle("hidden", !owner);
    $("mail-save-btn")?.classList.toggle("hidden", !owner);
    $("mail-test-btn")?.classList.toggle("hidden", !owner || !connected);
    $("mail-agent-note")?.classList.toggle("hidden", owner);
    $("mail-recipients")?.toggleAttribute("disabled", !owner);
    document.querySelectorAll('input[name="mail-mode"]').forEach((input) => {
      input.disabled = !owner;
    });
    if (conn) {
      if ($("mail-provider") && conn.provider) $("mail-provider").value = conn.provider;
      if ($("mail-from") && conn.from_email && !connected) $("mail-from").value = conn.from_email;
      if ($("mail-recipients") && document.activeElement !== $("mail-recipients")) {
        $("mail-recipients").value = (conn.recipients || []).join("\n");
      }
      const mode = conn.mode === "ai" ? "ai" : "manual";
      const radio = document.querySelector(`input[name="mail-mode"][value="${mode}"]`);
      if (radio) radio.checked = true;
      if ($("mail-connected-name")) $("mail-connected-name").textContent = conn.from_email || "Correo de la empresa";
    }
    const error = $("mail-error");
    if (error) {
      error.textContent = conn?.last_error || "";
      error.classList.toggle("hidden", !conn?.last_error);
    }
    syncMailProvider();
  }

  async function saveMailSettings() {
    const status = $("mail-status");
    status.textContent = "Guardando…";
    try {
      state.mail = await api("/mail", {
        method: "PUT",
        body: JSON.stringify({ mode: mailMode(), recipients: mailRecipients() }),
      });
      renderMail();
      renderOrders();
      status.textContent = "Guardado.";
      return true;
    } catch (err) {
      status.textContent = err.message || "No se pudo guardar.";
      return false;
    }
  }

  async function connectMail() {
    const status = $("mail-status");
    const btn = $("mail-connect-btn");
    status.textContent = "Conectando…";
    if (btn) btn.disabled = true;
    try {
      if (!(await saveMailSettings())) return;
      status.textContent = "Conectando…";
      state.mail = await api("/mail/connect", {
        method: "POST",
        body: JSON.stringify({
          provider: $("mail-provider").value,
          from_email: $("mail-from").value.trim(),
          password: $("mail-password").value,
          host: $("mail-host")?.value.trim() || "",
          port: Number($("mail-port")?.value || 587),
        }),
      }, 20000);
      if ($("mail-password")) $("mail-password").value = "";
      renderMail();
      renderOrders();
      status.textContent = "Correo conectado.";
    } catch (err) {
      status.textContent = err.message || "No se pudo conectar el correo.";
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function disconnectMail() {
    const status = $("mail-status");
    try {
      state.mail = await api("/mail", { method: "DELETE" });
      renderMail();
      renderOrders();
      status.textContent = "Correo desconectado.";
    } catch (err) {
      status.textContent = err.message || "No se pudo desconectar.";
    }
  }

  async function testMail() {
    const status = $("mail-status");
    status.textContent = "Enviando la prueba…";
    try {
      state.mail = await api("/mail/test", { method: "POST" }, 20000);
      renderMail();
      status.textContent = "Prueba enviada. Revisa el correo del equipo.";
    } catch (err) {
      status.textContent = err.message || "No se pudo enviar la prueba.";
      state.mail = await api("/mail").catch(() => state.mail);
      renderMail();
    }
  }

  async function sendOrderMail(orderId) {
    setOrdersStatus("Enviando el aviso…");
    try {
      const saved = await api(`/mail/orders/${orderId}`, { method: "POST" }, 20000);
      state.orders = (state.orders || []).map((o) => (o.id === saved.id ? saved : o));
      renderOrders();
      setOrdersStatus("El equipo ya recibió el aviso.");
    } catch (err) {
      setOrdersStatus(err.message || "No se pudo enviar el correo.");
      state.mail = await api("/mail").catch(() => state.mail);
      renderMail();
    }
  }

  async function connectSheets() {
    const status = $("sheets-status");
    const btn = $("sheets-connect-btn");
    status.textContent = "Abriendo Google…";
    if (btn) btn.disabled = true;
    try {
      const started = await api("/orders/sheets/connect", { method: "POST" });
      if (started?.url) window.location.href = started.url;
      else status.textContent = "No se pudo abrir Google.";
    } catch (err) {
      status.textContent = err.message || "No se pudo conectar la hoja.";
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function syncSheets() {
    const status = $("sheets-status");
    const btn = $("sheets-sync");
    status.textContent = "Actualizando la hoja…";
    if (btn) btn.disabled = true;
    try {
      state.sheets = await api("/orders/sheets/sync", { method: "POST" }, 45000);
      const wrote = Number(state.sheets?.wrote || 0);
      const failed = Number(state.sheets?.failed || 0);
      if (failed) status.textContent = "Algunos pedidos no se pudieron escribir. Revisa el aviso de arriba.";
      else if (!wrote) status.textContent = "No había pedidos pagados para anotar.";
      else status.textContent = wrote === 1 ? "Quedó 1 pedido en la hoja." : `Quedaron ${wrote} pedidos en la hoja.`;
      renderSheets();
      renderOrders();
    } catch (err) {
      status.textContent = err.message || "No se pudo actualizar la hoja.";
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function disconnectSheets() {
    if (!confirm("¿Desconectar Google Sheets? La hoja se queda en tu Google. Los pedidos nuevos dejan de copiarse.")) return;
    const status = $("sheets-status");
    status.textContent = "Desconectando…";
    try {
      state.sheets = await api("/orders/sheets", { method: "DELETE" });
      status.textContent = "La hoja quedó desconectada. El archivo sigue en tu Google.";
      renderSheets();
      renderOrders();
    } catch (err) {
      status.textContent = err.message || "No se pudo desconectar.";
    }
  }

  function renderSiigo() {
    const conn = state.siigo;
    const owner = !!state.canManageGlobal;
    const allowed = !!conn?.allowed;
    const connected = !!conn?.connected;
    $("siigo-plan-note")?.classList.toggle("hidden", allowed || !conn);
    $("siigo-connect-form")?.classList.toggle("hidden", !owner || !allowed || connected);
    $("siigo-connected")?.classList.toggle("hidden", !connected);
    $("siigo-agent-note")?.classList.toggle("hidden", owner || connected || !allowed);
    $("siigo-defaults")?.classList.toggle("hidden", !owner);
    $("siigo-refresh")?.classList.toggle("hidden", !owner);
    $("siigo-disconnect")?.classList.toggle("hidden", !owner);
    if (!connected) return;
    $("siigo-connected-name").textContent = conn.username || "Siigo";
    $("siigo-connected-state").textContent = conn.status === "ok" ? "· Conectado" : "· Hay que revisarlo";
    const products = (conn.products || []).length;
    $("siigo-connected-note").textContent = conn.last_error
      || (products === 1 ? "Hay 1 producto en Siigo para facturar." : `Hay ${products} productos en Siigo para facturar.`);
    if (!owner) return;
    const defaults = conn.defaults || {};
    fillSelect("siigo-document", conn.document_types, "id", "name", defaults.document_id);
    fillSelect("siigo-seller", conn.sellers, "id", "name", defaults.seller_id);
    fillSelect("siigo-payment", conn.payment_types, "id", "name", defaults.payment_id);
    fillSelect("siigo-tax", conn.taxes, "id", "name", defaults.tax_id, "Sin impuesto");
    fillSelect("siigo-product", conn.products, "code", "name", defaults.product_code);
  }

  async function connectSiigo() {
    const status = $("siigo-status");
    const username = $("siigo-username").value.trim();
    const accessKey = $("siigo-access-key").value.trim();
    if (!username || !accessKey) {
      status.textContent = "Pega el usuario y la llave de Siigo.";
      return;
    }
    status.textContent = "Conectando con Siigo…";
    try {
      state.siigo = await api("/siigo/connect", { method: "POST", body: JSON.stringify({ username, access_key: accessKey }) }, 45000);
      $("siigo-access-key").value = "";
      status.textContent = "Siigo quedó conectado. Revisa el comprobante, el vendedor y el producto.";
      renderSiigo();
      renderOrders();
    } catch (err) {
      status.textContent = err.message;
    }
  }

  async function refreshSiigo() {
    const status = $("siigo-status");
    status.textContent = "Actualizando desde Siigo…";
    try {
      state.siigo = await api("/siigo/refresh", { method: "POST" }, 45000);
      status.textContent = "Datos de Siigo actualizados.";
      renderSiigo();
      renderOrders();
    } catch (err) {
      status.textContent = err.message;
    }
  }

  async function saveSiigoDefaults() {
    const status = $("siigo-status");
    status.textContent = "Guardando…";
    try {
      const tax = $("siigo-tax").value;
      state.siigo = await api("/siigo/defaults", {
        method: "PUT",
        body: JSON.stringify({
          document_id: Number($("siigo-document").value) || null,
          seller_id: Number($("siigo-seller").value) || null,
          payment_id: Number($("siigo-payment").value) || null,
          tax_id: tax ? Number(tax) : null,
          product_code: $("siigo-product").value,
        }),
      });
      status.textContent = "Datos de la factura guardados.";
      renderSiigo();
    } catch (err) {
      status.textContent = err.message;
    }
  }

  async function disconnectSiigo() {
    if (!confirm("¿Desconectar Siigo? Las facturas que ya emitiste se quedan en Siigo.")) return;
    try {
      state.siigo = await api("/siigo", { method: "DELETE" });
      $("siigo-status").textContent = "Desconectado.";
      renderSiigo();
      renderOrders();
    } catch (err) {
      $("siigo-status").textContent = err.message;
    }
  }

  function openOrderInvoice(card, orderId) {
    if (!card) return;
    const box = card.querySelector(".order-invoice:not(.order-sheet)");
    const order = (state.orders || []).find((row) => row.id === orderId);
    if (!box || !order) return;
    card.querySelector(".order-sheet")?.classList.add("hidden");
    box.innerHTML = invoiceFormHtml(order, invoiceForOrder(orderId));
    box.classList.remove("hidden");
    card.querySelector(".order-actions")?.classList.add("hidden");
    box.querySelector("[data-invoice-id]")?.focus();
  }

  function invoiceDocLabel(type) {
    return type === "31" ? "NIT" : "Cédula";
  }

  function invoiceSheetText(order, box) {
    const name = box?.querySelector("[data-sheet-name]")?.value.trim() || order.invoice_name || order.customer || order.contact_name || "";
    const type = box?.querySelector("[data-sheet-type]")?.value || order.invoice_id_type || "13";
    const number = box?.querySelector("[data-sheet-number]")?.value.trim() || order.invoice_number || "";
    const email = box?.querySelector("[data-sheet-email]")?.value.trim() || order.invoice_email || "";
    return [
      "Datos para factura electrónica",
      `Nombre: ${name || "falta"}`,
      `Documento: ${invoiceDocLabel(type)} ${number || "falta"}`,
      `Correo: ${email || "no lo dio"}`,
      `Pedido: ${order.items || ""}`,
      `Valor: ${order.total || ""}`,
    ].join("\n");
  }

  function orderSheetHtml(order) {
    const name = order.invoice_name || order.customer || order.contact_name || "";
    const done = order.invoice_done
      ? `<p class="muted small">Esta factura ya la marcaste como emitida. Si te equivocaste, puedes corregir los datos.</p>`
      : `<p class="muted small">Copia estos datos y emite la factura en Siigo, Alegra, World Office, el servicio de la DIAN o el programa que uses. Omitel no la emite sola.</p>`;
    return `
      ${done}
      <label class="ai-field"><span>Nombre o razón social</span><input type="text" data-sheet-name maxlength="160" value="${escapeHtml(name)}" /></label>
      <label class="ai-field"><span>Documento</span>
        <select data-sheet-type>
          <option value="13"${order.invoice_id_type === "31" ? "" : " selected"}>Cédula</option>
          <option value="31"${order.invoice_id_type === "31" ? " selected" : ""}>NIT</option>
        </select>
      </label>
      <label class="ai-field"><span>Número</span><input type="text" data-sheet-number maxlength="32" inputmode="numeric" placeholder="Cédula o NIT" value="${escapeHtml(order.invoice_number || "")}" /></label>
      <label class="ai-field"><span>Correo, si lo dio</span><input type="email" data-sheet-email maxlength="180" value="${escapeHtml(order.invoice_email || "")}" /></label>
      <label><input type="checkbox" data-sheet-issued /> Ya la emití en mi programa de facturación</label>
      <div class="alert-actions">
        <button type="button" class="btn primary small" data-sheet-copy="${order.id}">Copiar datos</button>
        <button type="button" class="btn ghost small" data-sheet-save="${order.id}">Guardar</button>
        <button type="button" class="btn ghost small" data-sheet-done="${order.id}">Marcar facturada</button>
        <button type="button" class="btn ghost small" data-sheet-back>Volver</button>
      </div>`;
  }

  function openOrderSheet(card, orderId) {
    if (!card) return;
    const box = card.querySelector(".order-sheet");
    const order = (state.orders || []).find((row) => row.id === orderId);
    if (!box || !order) return;
    card.querySelector(".order-invoice:not(.order-sheet)")?.classList.add("hidden");
    box.innerHTML = orderSheetHtml(order);
    box.classList.remove("hidden");
    card.querySelector(".order-actions")?.classList.add("hidden");
    box.querySelector("[data-sheet-name]")?.focus();
  }

  function sheetPayload(box) {
    return {
      invoice_requested: true,
      invoice_id_type: box.querySelector("[data-sheet-type]")?.value || "13",
      invoice_number: box.querySelector("[data-sheet-number]")?.value.trim() || "",
      invoice_name: box.querySelector("[data-sheet-name]")?.value.trim() || "",
      invoice_email: box.querySelector("[data-sheet-email]")?.value.trim() || "",
    };
  }

  async function saveOrderSheet(card, orderId, copy) {
    const box = card?.querySelector(".order-sheet");
    const order = (state.orders || []).find((row) => row.id === orderId);
    if (!box || !order) return;
    setOrdersStatus("Guardando los datos para facturar…");
    try {
      const saved = await api(`/orders/${orderId}/invoice`, { method: "PATCH", body: JSON.stringify(sheetPayload(box)) });
      state.orders = (state.orders || []).map((row) => (row.id === saved.id ? saved : row));
      if (copy) {
        await navigator.clipboard.writeText(invoiceSheetText(saved, box));
        setOrdersStatus("Datos copiados. Emítela en el programa que uses.");
      } else {
        setOrdersStatus("Datos guardados. La factura la emite una persona.");
      }
      renderOrders();
    } catch (err) {
      setOrdersStatus(err.message || "No se pudieron guardar los datos.");
    }
  }

  async function markOrderInvoiced(card, orderId) {
    const box = card?.querySelector(".order-sheet");
    if (!box) return;
    if (!box.querySelector("[data-sheet-issued]")?.checked) {
      setOrdersStatus("Márcala como facturada solo cuando ya la emitiste en tu programa.");
      return;
    }
    setOrdersStatus("Guardando…");
    try {
      const saved = await api(`/orders/${orderId}/invoice`, {
        method: "PATCH",
        body: JSON.stringify({ ...sheetPayload(box), invoice_done: true }),
      });
      state.orders = (state.orders || []).map((row) => (row.id === saved.id ? saved : row));
      setOrdersStatus("Quedó marcada como facturada.");
      renderOrders();
    } catch (err) {
      setOrdersStatus(err.message || "No se pudo marcar.");
    }
  }

  async function emitOrderInvoice(card, orderId) {
    const box = card?.querySelector(".order-invoice");
    if (!box) return;
    if (!box.querySelector("[data-invoice-paid]")?.checked) {
      setOrdersStatus("Revisa los datos y autoriza emitir la factura. El pago tiene que haber llegado.");
      return;
    }
    setOrdersStatus("Emitiendo la factura en Siigo…");
    try {
      const saved = await api("/siigo/invoices", {
        method: "POST",
        body: JSON.stringify({
          order_id: orderId,
          payment_confirmed: true,
          authorized: true,
          id_type: box.querySelector("[data-invoice-id-type]")?.value || "13",
          identification: box.querySelector("[data-invoice-id]")?.value.trim() || "",
          name: box.querySelector("[data-invoice-name]")?.value.trim() || "",
          last_name: box.querySelector("[data-invoice-last]")?.value.trim() || "",
          address: box.querySelector("[data-invoice-address]")?.value.trim() || "",
          city_code: box.querySelector("[data-invoice-city]")?.value || "11001",
          product_code: box.querySelector("[data-invoice-product]")?.value || "",
          amount_cop: Number(box.querySelector("[data-invoice-amount]")?.value || 0),
          tax_id: state.siigo?.defaults?.tax_id || null,
        }),
      }, 45000);
      state.siigo = state.siigo || { invoices: [] };
      state.siigo.invoices = [saved, ...(state.siigo.invoices || []).filter((row) => row.id !== saved.id)];
      setOrdersStatus(`${saved.number || "Factura"} · ${saved.stamp_label || "En Siigo"}`);
      renderOrders();
    } catch (err) {
      setOrdersStatus(err.message || "No se pudo emitir la factura.");
    }
  }

  async function openSiigoPdf(id) {
    try {
      const res = await fetch(`${API}/siigo/invoices/${id}/pdf`, { credentials: "include" });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || "No se pudo abrir el PDF.");
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      window.open(url, "_blank", "noopener");
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch (err) {
      setOrdersStatus(err.message || "No se pudo abrir el PDF.");
    }
  }

  async function refreshOrderInvoice(id) {
    setOrdersStatus("Consultando la DIAN…");
    try {
      const saved = await api(`/siigo/invoices/${id}/refresh`, { method: "POST" }, 45000);
      state.siigo.invoices = (state.siigo.invoices || []).map((row) => (row.id === saved.id ? saved : row));
      setOrdersStatus(`${saved.number || "Factura"} · ${saved.stamp_label || ""}`);
      renderOrders();
    } catch (err) {
      setOrdersStatus(err.message || "No se pudo actualizar la factura.");
    }
  }

  async function sendOrderInvoice(invoiceId, orderId) {
    const order = (state.orders || []).find((row) => row.id === orderId);
    if (!order?.conversation_id) {
      setOrdersStatus("Ese pedido no tiene un chat para enviar la factura.");
      return;
    }
    const yes = await askConfirm({
      title: "¿Enviar la factura al cliente?",
      text: "Se manda el PDF de Siigo por WhatsApp.",
      confirmLabel: "Enviar factura",
    });
    if (!yes) return;
    setOrdersStatus("Enviando la factura…");
    try {
      await api(`/siigo/invoices/${invoiceId}/send`, {
        method: "POST",
        body: JSON.stringify({ conversation_id: order.conversation_id }),
      }, 45000);
      setOrdersStatus("Factura enviada.");
    } catch (err) {
      setOrdersStatus(err.message || "No se pudo enviar la factura.");
    }
  }

  function quotesAllowed() {
    if (state.salesDocs?.allowed === false) return false;
    return state.subscription?.quotes_allowed === true;
  }

  function receiptForOrder(orderId) {
    return (state.salesDocs?.documents || []).find((doc) => doc.kind === "receipt" && doc.order_id === orderId) || null;
  }

  function quoteMoney(amount) {
    return `$ ${Number(amount || 0).toLocaleString("es-CO")}`;
  }

  function quoteChatLabel(conv) {
    return conv.display_name || conv.contact_name || conv.display_phone || conv.contact_phone || "Chat";
  }

  function quoteLineHtml(line = {}) {
    const products = (state.products || []).filter((p) => p.price_cop);
    const options = products.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join("");
    return `<div class="quote-line">
      <label class="quote-line-name">Producto
        <input type="text" class="quote-line-name-input" maxlength="120" value="${escapeHtml(line.name || "")}" placeholder="Lo que cotizas" />
        ${options ? `<button type="button" class="quote-line-from-stock">Elegir del inventario</button><select class="quote-line-product hidden"><option value="">Del inventario</option>${options}</select>` : ""}
      </label>
      <label>Cant.
        <input type="number" class="quote-line-qty" min="1" max="9999" value="${Number(line.qty || 1)}" />
      </label>
      <label>Precio
        <input type="number" class="quote-line-price" min="0" step="1" value="${Number(line.unit_price_cop || 0) || ""}" placeholder="0" />
      </label>
      <button type="button" class="btn ghost small quote-line-remove">Quitar</button>
    </div>`;
  }

  function readQuoteLines() {
    return [...document.querySelectorAll("#quote-lines .quote-line")].map((row) => ({
      name: row.querySelector(".quote-line-name-input").value.trim(),
      qty: Number(row.querySelector(".quote-line-qty").value || 1),
      unit_price_cop: Number(row.querySelector(".quote-line-price").value || 0),
      detail: "",
    })).filter((line) => line.name);
  }

  function refreshQuoteTotal() {
    const total = readQuoteLines().reduce((sum, line) => sum + line.qty * line.unit_price_cop, 0);
    $("quote-total").textContent = `Total ${quoteMoney(total)}`;
    renderQuotePreview();
  }

  function quoteDateEs(value) {
    const raw = value instanceof Date ? value : new Date(`${String(value || "").slice(0, 10)}T12:00:00`);
    if (Number.isNaN(raw.getTime())) return "";
    const months = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"];
    return `${raw.getDate()} de ${months[raw.getMonth()]} de ${raw.getFullYear()}`;
  }

  function quotePreviewLines() {
    const rows = [...document.querySelectorAll("#quote-lines .quote-line")].map((row) => ({
      name: row.querySelector(".quote-line-name-input").value.trim(),
      qty: Number(row.querySelector(".quote-line-qty").value || 1),
      unit_price_cop: Number(row.querySelector(".quote-line-price").value || 0),
    }));
    return rows.filter((line) => line.name || line.unit_price_cop);
  }

  function quoteProfiles() {
    return state.salesDocs?.profiles || [];
  }

  function selectedQuoteProfile() {
    const id = state.quoteProfileId || "";
    return quoteProfiles().find((profile) => profile.id === id) || quoteProfiles()[0] || null;
  }

  function quoteFieldValue(key) {
    const input = document.querySelector(`#quote-form [data-quote-field="${key}"]`);
    return input ? input.value.trim() : "";
  }

  function readQuoteFields() {
    const fields = {};
    document.querySelectorAll("#quote-form [data-quote-field]").forEach((input) => {
      const value = input.value.trim();
      if (value) fields[input.dataset.quoteField] = value;
    });
    return fields;
  }

  function quoteDisplayName() {
    const fields = readQuoteFields();
    return fields.razon_social || fields.nombre || $("quote-client")?.value.trim() || Object.values(fields)[0] || "";
  }

  function quoteAttachmentsPayload() {
    return (state.quoteAttachments || []).map((file) => ({
      id: file.id || null,
      message_id: file.id ? null : (file.message_id || null),
      file_id: file.id ? null : (file.file_id || null),
      label: file.label,
      filename: file.filename || "",
    }));
  }

  function quotePayload() {
    const fields = readQuoteFields();
    const name = quoteDisplayName();
    if ($("quote-client")) $("quote-client").value = name;
    return {
      client_name: name,
      client_phone: $("quote-phone").value.trim(),
      conversation_id: $("quote-chat").value || null,
      profile_id: selectedQuoteProfile()?.id || null,
      client_fields: fields,
      attachments: quoteAttachmentsPayload(),
      valid_days: Number($("quote-days").value || 8),
      notes: $("quote-notes").value.trim(),
      items: readQuoteLines(),
    };
  }

  function quotePreviewKind() {
    return $("quote-model-receipt")?.checked ? "receipt" : "quote";
  }

  function syncQuoteDraftUi() {
    const draft = state.quoteDraft;
    const receiptView = quotePreviewKind() === "receipt";
    const save = $("quote-save-btn");
    if (save) save.textContent = draft ? "Guardar cambios" : "Guardar cotización";
    $("quote-new-btn")?.classList.toggle("hidden", !draft);
    $("quote-open-pdf")?.classList.toggle("hidden", !draft || receiptView);
    $("quote-send")?.classList.toggle("hidden", !draft || !state.canWrite || receiptView);
  }

  function resetQuoteForm() {
    state.quoteDraft = null;
    state.quoteAttachments = [];
    state.quoteMaterials = null;
    $("quote-form").reset();
    $("quote-days").value = "8";
    fillQuoteChats();
    applyQuoteProfile(selectedQuoteProfile(), { resetLines: true });
    $("quote-form-status").textContent = "";
    $("quote-file-status").textContent = "";
    refreshQuoteTotal();
    syncQuoteDraftUi();
  }

  function renderQuoteProfilePick() {
    const box = $("quote-profile-pick");
    if (!box) return;
    const profiles = quoteProfiles();
    const current = selectedQuoteProfile();
    if (current) state.quoteProfileId = current.id;
    const many = profiles.length > 1;
    box.classList.toggle("hidden", !many);
    $("quote-profile-label")?.classList.toggle("hidden", !many);
    box.innerHTML = many ? profiles.map((profile) => `
      <label class="quote-profile-card${profile.id === state.quoteProfileId ? " is-on" : ""}" title="${escapeHtml(quoteProfileSummary(profile))}">
        <input type="radio" name="quote-profile" value="${profile.id}" ${profile.id === state.quoteProfileId ? "checked" : ""} />
        <strong>${escapeHtml(profile.name)}</strong>
        <span>${escapeHtml(quoteProfileSummary(profile))}</span>
      </label>`).join("") : "";
  }

  function quoteProfileNeedsDocs(profile) {
    return (profile?.fields || []).some((field) => field.kind === "document");
  }

  function placeQuoteChat(show, inDocs) {
    const block = $("quote-chat-block");
    const slot = inDocs ? $("quote-chat-slot") : $("quote-more-slot");
    if (!block || !slot) return;
    if (block.parentElement !== slot) slot.appendChild(block);
    const picked = Boolean($("quote-chat")?.value);
    const open = show && (!inDocs || picked || state.quoteChatOpen);
    block.classList.toggle("hidden", !open);
    $("quote-chat-toggle")?.classList.toggle("hidden", !show || !inDocs || open);
    const hint = $("quote-chat-hint");
    if (hint) {
      hint.textContent = inDocs
        ? "Si ya mandó los documentos, elige el chat y márcalos."
        : "Opcional. Si el chat ya tiene el nombre, se llena solo.";
    }
  }

  function renderQuoteDocNeed() {
    const box = $("quote-docs-need");
    if (!box) return;
    const docs = (selectedQuoteProfile()?.fields || []).filter((field) => field.kind === "document");
    const labels = new Set((state.quoteAttachments || []).map((file) => String(file.label || "").trim().toLowerCase()));
    box.innerHTML = docs.map((field) => {
      const ready = labels.has(String(field.label || "").toLowerCase()) || labels.has(String(field.key || "").toLowerCase());
      return `<span class="quote-doc-chip${ready ? " is-ready" : ""}">${escapeHtml(field.label)}${ready ? " · listo" : " · falta"}</span>`;
    }).join("");
  }

  function quoteProfileSummary(profile) {
    const docs = (profile.fields || []).filter((field) => field.kind === "document").map((field) => field.label);
    if (profile.pricing === "table") return docs.length ? `Tabla de precios · pide ${docs.join(" y ")}` : "Tabla de precios guardada";
    return docs.length ? `Pide ${docs.join(" y ")}` : "Precios del inventario";
  }

  function applyQuoteProfile(profile, { resetLines = false, keepNotes = false } = {}) {
    if (!profile) {
      $("quote-form").dataset.pricing = "inventory";
      renderQuoteTablePicks(null);
      $("quote-fields").innerHTML = `<label class="ai-field">Cliente
        <input type="text" data-quote-field="nombre" maxlength="255" placeholder="Nombre del cliente" />
      </label>`;
      if ($("quote-optional-fields")) $("quote-optional-fields").innerHTML = "";
      if (resetLines) $("quote-lines").innerHTML = quoteLineHtml();
      $("quote-files-box")?.classList.add("hidden");
      placeQuoteChat(false, false);
      renderQuoteFiles();
      return;
    }
    state.quoteProfileId = profile.id;
    renderQuoteProfilePick();
    const textFields = (profile.fields || []).filter((field) => field.kind === "text");
    const fieldHtml = (field) => `
      <label class="ai-field">${escapeHtml(field.label)}${field.required ? "" : " · opcional"}
        <input type="text" data-quote-field="${escapeHtml(field.key)}" maxlength="255" placeholder="${escapeHtml(field.label)}" ${field.required ? "required" : ""} />
      </label>`;
    $("quote-fields").innerHTML = textFields.filter((field) => field.required).map(fieldHtml).join("")
      || `<label class="ai-field">Cliente
        <input type="text" data-quote-field="nombre" maxlength="255" placeholder="Nombre del cliente" />
      </label>`;
    if ($("quote-optional-fields")) $("quote-optional-fields").innerHTML = textFields.filter((field) => !field.required).map(fieldHtml).join("");
    const needsDocs = quoteProfileNeedsDocs(profile);
    $("quote-files-box").classList.toggle("hidden", !needsDocs);
    if (resetLines) state.quoteChatOpen = false;
    placeQuoteChat(Boolean(profile.use_chat), needsDocs);
    if (!keepNotes && profile.notes) $("quote-notes").value = profile.notes;
    $("quote-form").dataset.pricing = profile.pricing || "inventory";
    renderQuoteTablePicks(profile);
    if (resetLines) $("quote-lines").innerHTML = quoteLineHtml();
    fillSuggestedQuoteFields();
    renderQuoteFiles();
    refreshQuoteTotal();
  }

  function renderQuoteTablePicks(profile) {
    const box = $("quote-table-picks");
    if (!box) return;
    const lines = profile?.pricing === "table" ? (profile.price_lines || []) : [];
    box.classList.toggle("hidden", !lines.length);
    box.innerHTML = lines.length
      ? `<p class="muted small">Toca un precio de tu tabla.</p>${lines.map((line, index) => `
        <button type="button" class="quote-table-pick" data-quote-pick="${index}">${escapeHtml(line.name)} · ${escapeHtml(quoteMoney(line.unit_price_cop))}</button>`).join("")}`
      : "";
  }

  function fillSuggestedQuoteFields() {
    const suggested = state.quoteMaterials?.suggested || {};
    const map = {
      nombre: suggested.nombre,
      razon_social: suggested.razon_social || suggested.nombre,
      nit: suggested.nit,
      cedula: suggested.cedula,
      telefono: suggested.telefono,
      contacto: suggested.nombre,
    };
    Object.entries(map).forEach(([key, value]) => {
      const input = document.querySelector(`#quote-form [data-quote-field="${key}"]`);
      if (input && value && !input.value) input.value = value;
    });
    if (suggested.telefono && $("quote-phone") && !$("quote-phone").value) $("quote-phone").value = suggested.telefono;
  }

  function renderQuoteFiles() {
    const chatBox = $("quote-chat-files");
    const savedBox = $("quote-saved-files");
    if (!chatBox || !savedBox) return;
    const files = state.quoteMaterials?.files || [];
    const chosen = new Set((state.quoteAttachments || []).map((file) => file.message_id).filter(Boolean));
    renderQuoteDocNeed();
    chatBox.innerHTML = files.length ? files.map((file) => `
      <label class="quote-file-row">
        <input type="checkbox" data-quote-chat-file="${file.message_id}" ${chosen.has(file.message_id) ? "checked" : ""} />
        <span><strong>${escapeHtml(file.label)}</strong><small>${escapeHtml(file.caption || (file.kind === "image" ? "Foto" : "Documento"))}</small></span>
      </label>`).join("") : ($("quote-chat")?.value
      ? `<p class="muted small">En este chat no hay fotos ni documentos recientes.</p>`
      : "");
    savedBox.innerHTML = (state.quoteAttachments || []).map((file, index) => `
      <div class="quote-saved-file">
        <label>Sale como
          <input type="text" maxlength="60" data-quote-file-label="${index}" value="${escapeHtml(file.label || "")}" />
        </label>
        <span class="muted small">${escapeHtml(file.filename || file.label || "Archivo")}</span>
        <button type="button" class="btn ghost small" data-quote-file-remove="${index}">Quitar</button>
      </div>`).join("");
  }

  async function loadQuoteMaterials() {
    const chat = $("quote-chat")?.value;
    state.quoteMaterials = null;
    if (!chat) {
      renderQuoteFiles();
      return;
    }
    try {
      state.quoteMaterials = await api(`/sales-documents/chats/${chat}/materials`);
      fillSuggestedQuoteFields();
    } catch (err) {
      $("quote-file-status").textContent = err.message || "No se pudo leer ese chat.";
    }
    renderQuoteFiles();
    renderQuotePreview();
  }

  const QUOTE_ASKS = [
    { key: "nombre", label: "Nombre del cliente", kind: "text" },
    { key: "razon_social", label: "Razón social", kind: "text" },
    { key: "nit", label: "NIT", kind: "text" },
    { key: "rut", label: "RUT", kind: "document" },
    { key: "camara", label: "Cámara de comercio", kind: "document" },
  ];

  function profilePriceHtml(line = {}) {
    return `<div class="quote-profile-price">
      <input type="text" class="quote-profile-price-name" maxlength="120" value="${escapeHtml(line.name || "")}" placeholder="Qué se cotiza" />
      <input type="number" class="quote-profile-price-value" min="0" step="1" value="${Number(line.unit_price_cop || 0)}" />
      <button type="button" class="btn ghost small quote-profile-price-remove">Quitar</button>
    </div>`;
  }

  function askChipHtml(field, on) {
    return `<button type="button" class="quote-ask-chip${on ? " is-on" : ""}" data-ask-key="${escapeHtml(field.key)}" data-ask-kind="${escapeHtml(field.kind)}" data-ask-label="${escapeHtml(field.label)}" data-ask-required="${field.required === false ? "0" : "1"}">${escapeHtml(field.label)}</button>`;
  }

  function renderAskChips(fields) {
    const chosen = new Map((fields || []).map((field) => [field.key || field.label, field]));
    const chips = QUOTE_ASKS.map((ask) => askChipHtml({ ...ask, required: chosen.get(ask.key)?.required !== false }, chosen.has(ask.key)));
    (fields || []).forEach((field) => {
      if (QUOTE_ASKS.some((ask) => ask.key === field.key)) return;
      chips.push(askChipHtml(field, true));
    });
    $("quote-profile-fields").innerHTML = chips.join("");
  }

  function showMakerHome() {
    $("quote-maker-home")?.classList.remove("hidden");
    $("quote-profile-form")?.classList.add("hidden");
    if ($("quote-profile-id")) $("quote-profile-id").value = "";
    if ($("quote-profile-name")) $("quote-profile-name").value = "";
    if ($("quote-photo-status")) $("quote-photo-status").textContent = "";
    renderProfileList();
  }

  function fillProfileForm(profile, { found = "" } = {}) {
    $("quote-maker-home")?.classList.add("hidden");
    $("quote-profile-form")?.classList.remove("hidden");
    $("quote-profile-id").value = profile?.id || "";
    $("quote-profile-name").value = profile?.name || "";
    $("quote-profile-notes").value = profile?.notes || "";
    $("quote-profile-chat").checked = profile ? !!profile.use_chat : true;
    const pricing = profile?.pricing || "inventory";
    $("quote-profile-pricing").value = pricing;
    $("quote-profile-table-wrap")?.classList.toggle("hidden", pricing !== "table");
    const fields = profile?.fields?.length ? profile.fields : [
      { key: "nombre", label: "Nombre del cliente", kind: "text", required: true },
    ];
    renderAskChips(fields);
    $("quote-profile-table").innerHTML = (profile?.price_lines?.length ? profile.price_lines : [{ name: "", unit_price_cop: 0 }]).map(profilePriceHtml).join("");
    $("quote-profile-delete").classList.toggle("hidden", !profile?.id);
    $("quote-profile-status").textContent = "";
    const foundBox = $("quote-profile-found");
    if (foundBox) {
      foundBox.textContent = found;
      foundBox.classList.toggle("hidden", !found);
    }
    renderProfileList();
  }

  function renderProfileList() {
    const box = $("quote-profile-list");
    if (!box) return;
    const current = $("quote-profile-id")?.value || "";
    box.innerHTML = quoteProfiles().map((profile) => `
      <button type="button" class="quote-profile-item${profile.id === current ? " is-on" : ""}" data-quote-profile-edit="${profile.id}">
        <strong>${escapeHtml(profile.name)}</strong>
        <span>${escapeHtml(quoteProfileSummary(profile))}</span>
      </button>`).join("");
    setSplitRow($("quotes-panel"), "cotizadores", quoteProfiles().length ? `${quoteProfiles().length} guardados` : "Sube tu tabla");
  }

  function readProfileForm() {
    const pricing = $("quote-profile-pricing")?.value || "inventory";
    const fields = [...document.querySelectorAll("#quote-profile-fields .quote-ask-chip.is-on")].map((chip) => ({
      key: chip.dataset.askKey,
      label: chip.dataset.askLabel,
      kind: chip.dataset.askKind,
      required: chip.dataset.askRequired !== "0",
    }));
    if (!fields.some((field) => field.kind === "text")) {
      fields.unshift({ key: "nombre", label: "Nombre del cliente", kind: "text", required: true });
    }
    return {
      name: $("quote-profile-name").value.trim(),
      pricing,
      use_chat: $("quote-profile-chat").checked,
      notes: $("quote-profile-notes").value.trim(),
      fields,
      price_lines: [...document.querySelectorAll("#quote-profile-table .quote-profile-price")].map((row) => ({
        name: row.querySelector(".quote-profile-price-name").value.trim(),
        unit_price_cop: Number(row.querySelector(".quote-profile-price-value").value || 0),
      })).filter((line) => line.name),
    };
  }

  function quoteSheetFile(file) {
    return /\.(xlsx|xlsm|csv)$/i.test(file?.name || "");
  }

  async function readQuotePhoto(file) {
    const status = $("quote-photo-status");
    if (!file) return;
    const sheet = quoteSheetFile(file);
    if (/\.xls$/i.test(file.name || "")) {
      status.textContent = "Guarda el Excel como .xlsx y súbelo otra vez.";
      return;
    }
    status.textContent = sheet ? "Leyendo tu Excel…" : "Leyendo tu tabla…";
    const body = new FormData();
    body.append("file", file);
    try {
      const path = sheet ? "/sales-documents/profiles/from-sheet" : "/sales-documents/profiles/from-photo";
      const draft = await api(path, { method: "POST", body }, sheet ? 30000 : 90000);
      const count = (draft.price_lines || []).length;
      fillProfileForm(draft, { found: `Encontré ${count} ${count === 1 ? "precio" : "precios"}. Revisa y guarda.` });
      status.textContent = "";
    } catch (err) {
      status.textContent = err.message || "No pude leer esa tabla.";
    }
  }

  function quoteBrand() {
    const saved = state.salesDocs?.business || {};
    const nameField = $("quote-brand-name");
    const typed = nameField ? nameField.value.trim() : "";
    return {
      name: typed || saved.name || state.tenant?.business_name || "Negocio",
      tagline: $("quote-tagline") ? $("quote-tagline").value.trim() : (saved.tagline || ""),
      nit: $("quote-nit") ? $("quote-nit").value.trim() : (saved.nit || ""),
      phone: $("quote-biz-phone") ? $("quote-biz-phone").value.trim() : (saved.phone || ""),
      address: $("quote-address") ? $("quote-address").value.trim() : (saved.address || ""),
      logo: saved.logo || "",
    };
  }

  function renderQuotePreview() {
    const preview = $("quote-preview");
    if (!preview) return;
    const biz = quoteBrand();
    const draft = state.quoteDraft;
    const business = biz.name || state.tenant?.business_name || "Negocio";
    const contact = [biz.nit ? `NIT ${biz.nit}` : "", biz.phone, biz.address].filter(Boolean).join(" · ");
    const stamp = state.quoteLogoStamp || "";
    const logo = biz.logo ? `<img src="${escapeHtml(biz.logo)}${stamp ? `?t=${stamp}` : ""}" alt="" />` : "";
    const days = Math.min(90, Math.max(1, Number($("quote-days")?.value || 8)));
    const until = new Date();
    until.setDate(until.getDate() + days);
    const lines = quotePreviewLines();
    const total = lines.reduce((sum, line) => sum + line.qty * line.unit_price_cop, 0);
    const client = quoteDisplayName() || "Cliente";
    const phone = $("quote-phone")?.value.trim() || "";
    const notes = $("quote-notes")?.value.trim() || "";
    const fields = readQuoteFields();
    const profile = selectedQuoteProfile();
    const extra = (profile?.fields || [])
      .filter((field) => field.kind === "text" && fields[field.key] && field.key !== "razon_social" && field.key !== "nombre")
      .map((field) => `<span>${escapeHtml(field.label)}: ${escapeHtml(fields[field.key])}</span>`)
      .join("");
    const annexes = (state.quoteAttachments || []).map((file) => file.label).filter(Boolean);
    const rows = (lines.length ? lines : [{ name: "Lo que cotizas", qty: 1, unit_price_cop: 0 }]).map((line) => {
      const qty = Math.max(1, Number(line.qty || 1));
      const unit = Number(line.unit_price_cop || 0);
      return `<tr>
        <td>${escapeHtml(line.name || "Ítem")}</td>
        <td>${qty}</td>
        <td>${unit ? escapeHtml(quoteMoney(unit)) : "—"}</td>
        <td>${unit ? escapeHtml(quoteMoney(qty * unit)) : "—"}</td>
      </tr>`;
    }).join("");
    const receipt = quotePreviewKind() === "receipt";
    preview.classList.toggle("is-receipt", receipt);
    preview.innerHTML = `
      <header class="quote-sheet-head">
        <div class="quote-sheet-brand">
          ${logo}
          <div>
            <strong>${escapeHtml(business)}</strong>
            ${biz.tagline ? `<em>${escapeHtml(biz.tagline)}</em>` : ""}
          </div>
        </div>
        <span class="quote-sheet-kind">${receipt ? "RECIBO" : "COTIZACIÓN"}<small>${receipt ? "" : escapeHtml(draft?.number || "")}</small>${receipt ? `<b class="quote-sheet-paid">PAGADO</b>` : ""}</span>
      </header>
      <div class="quote-sheet-body">
        ${contact ? `<p class="quote-sheet-contact">${escapeHtml(contact)}</p>` : ""}
        <hr class="quote-sheet-rule" />
        <div class="quote-sheet-meta">
          <div><small>Fecha</small><b>${escapeHtml(quoteDateEs(receipt ? new Date() : (draft?.created_at || new Date())))}</b></div>
          <div><small>${receipt ? "Pago" : "Válida hasta"}</small><b>${escapeHtml(receipt ? "Confirmado" : quoteDateEs(until))}</b></div>
        </div>
        <div class="quote-sheet-client">
          <small>${receipt ? "Recibido de" : "Preparada para"}</small>
          <strong>${escapeHtml(client)}</strong>
          ${phone ? `<span>${escapeHtml(phone)}</span>` : ""}
          ${extra}
          ${annexes.length ? `<span>Anexos: ${escapeHtml(annexes.join(", "))}</span>` : ""}
        </div>
        <table>
          <thead><tr><th>Descripción</th><th>Cant.</th><th>Valor</th><th>Total</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
        <p class="quote-sheet-total"><span>${receipt ? "Total pagado" : "TOTAL"}</span><span>${total ? escapeHtml(quoteMoney(total)) : "Por confirmar"}</span></p>
        ${notes ? `<div class="quote-sheet-notes"><small>Notas</small><p>${escapeHtml(notes)}</p></div>` : ""}
        <footer class="quote-sheet-foot">
          <span>${receipt ? "Comprobante de pago. No reemplaza la factura electrónica." : "Propuesta comercial. Los precios valen hasta la fecha indicada. No es una factura."}</span>
          <span>${escapeHtml(business)}</span>
        </footer>
      </div>`;
    syncQuoteDraftUi();
  }

  function fillQuoteChats() {
    const select = $("quote-chat");
    const current = select.value;
    const chats = state.conversations || [];
    select.innerHTML = `<option value="">Sin chat todavía</option>` + chats.map((c) =>
      `<option value="${c.id}">${escapeHtml(quoteChatLabel(c))}</option>`
    ).join("");
    if ([...select.options].some((opt) => opt.value === current)) select.value = current;
  }

  function renderQuoteLogo(biz) {
    const preview = $("quote-logo-preview");
    const remove = $("quote-logo-remove");
    const hasLogo = !!biz?.logo;
    if (preview) {
      preview.classList.toggle("hidden", !hasLogo);
      if (hasLogo) preview.src = `${biz.logo}?t=${state.quoteLogoStamp || "1"}`;
    }
    remove?.classList.toggle("hidden", !hasLogo);
  }

  function renderQuoteDocs() {
    const docs = state.salesDocs?.documents || [];
    const quotes = docs.filter((doc) => doc.kind === "quote");
    const receipts = docs.filter((doc) => doc.kind === "receipt");
    const card = (doc) => {
      const chatOptions = (state.conversations || []).map((c) =>
        `<option value="${c.id}" ${c.id === doc.conversation_id ? "selected" : ""}>${escapeHtml(quoteChatLabel(c))}</option>`
      ).join("");
      return `<article class="order-card" data-doc-id="${doc.id}">
        <header class="order-head">
          <strong>${escapeHtml(doc.number)} · ${escapeHtml(doc.client_name)}</strong>
          <span class="muted small">${doc.kind === "receipt" ? "Recibo" : doc.status === "sent" ? "Cotización enviada" : "Cotización"}</span>
        </header>
        <p class="order-who">${escapeHtml(doc.total_cop ? quoteMoney(doc.total_cop) : (doc.total_label || "Sin total"))}</p>
        ${(doc.field_lines || []).length ? `<p class="muted small">${escapeHtml(doc.field_lines.map((line) => `${line.label}: ${line.value}`).join(" · "))}</p>` : ""}
        ${(doc.attachments || []).length ? `<p class="muted small">Anexos: ${escapeHtml(doc.attachments.map((file) => file.label).join(", "))}</p>` : ""}
        <div class="quote-card-actions">
          <button type="button" class="btn ghost small" data-doc-pdf="${doc.id}">Ver PDF</button>
          ${doc.kind === "quote" && state.canWrite ? `<button type="button" class="btn ghost small" data-doc-delete="${doc.id}">Borrar</button>` : ""}
          ${state.canWrite ? `<select data-doc-chat="${doc.id}"><option value="">Chat</option>${chatOptions}</select>
          <button type="button" class="btn primary small" data-doc-send="${doc.id}">Enviar por WhatsApp</button>` : ""}
        </div>
      </article>`;
    };
    $("quotes-list").innerHTML = quotes.map(card).join("");
    $("receipts-list").innerHTML = receipts.map(card).join("");
    $("quotes-empty").classList.toggle("hidden", quotes.length > 0);
    $("receipts-empty").classList.toggle("hidden", receipts.length > 0);
    const panel = $("quotes-panel");
    setSplitRow(panel, "cotizaciones", null, quotes.length ? "count" : "", quotes.length);
    setSplitRow(panel, "recibos", null, receipts.length ? "count" : "", receipts.length);
  }

  async function loadQuotesPanel() {
    const panel = $("quotes-panel");
    try {
      if (!state.productsLoaded) {
        state.products = await api("/products").catch(() => state.products || []);
        state.productsLoaded = true;
      }
      state.salesDocs = await api("/sales-documents");
    } catch (err) {
      $("quotes-status").textContent = err.message || "No se pudo abrir el cotizador.";
      return;
    }
    const allowed = state.salesDocs.allowed !== false;
    $("quotes-list-status").textContent = allowed ? "Cotizaciones con tu marca." : "Va en el plan Pro";
    panel.querySelectorAll(".ai-row").forEach((row) => row.classList.toggle("hidden", !allowed));
    if (!allowed) {
      openSplitPane(panel, "locked", { animate: false });
      return;
    }
    const biz = state.salesDocs.business || {};
    if ($("quote-brand-name")) $("quote-brand-name").value = biz.name || "";
    if ($("quote-tagline")) $("quote-tagline").value = biz.tagline || "";
    $("quote-nit").value = biz.nit || "";
    $("quote-biz-phone").value = biz.phone || "";
    $("quote-address").value = biz.address || "";
    renderQuoteLogo(biz);
    if (!state.quoteProfileId) state.quoteProfileId = (state.salesDocs.profiles || [])[0]?.id || "";
    renderQuoteProfilePick();
    if (!state.quoteDraft && !$("quote-fields").children.length) {
      applyQuoteProfile(selectedQuoteProfile(), { resetLines: !$("quote-lines").children.length });
    } else if (!$("quote-lines").children.length) {
      $("quote-lines").insertAdjacentHTML("beforeend", quoteLineHtml());
    }
    fillQuoteChats();
    if ($("quote-profile-form")?.classList.contains("hidden")) showMakerHome();
    else renderProfileList();
    refreshQuoteTotal();
    renderQuoteDocs();
    renderQuoteFiles();
    renderQuotePreview();
    if (state.orders) renderOrders();
  }

  async function openSalesPdf(id) {
    const res = await fetch(`${API}/sales-documents/${id}/pdf`, { credentials: "include" });
    if (!res.ok) throw new Error("No se pudo abrir el PDF.");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    window.open(url, "_blank", "noopener");
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  }

  async function issueOrderReceipt(orderId) {
    const existing = receiptForOrder(orderId);
    if (existing) {
      switchPanelMode("quotes");
      openSplitPane($("quotes-panel"), "recibos");
      return;
    }
    const yes = await askConfirm({
      title: "¿Ya te llegó el pago?",
      text: "El recibo dice que el pago está confirmado. Úsalo solo si la plata sí entró.",
      confirmLabel: "Emitir recibo",
    });
    if (!yes) return;
    try {
      const saved = await api("/sales-documents/receipts", {
        method: "POST",
        body: JSON.stringify({ order_id: orderId, payment_confirmed: true }),
      });
      state.salesDocs = state.salesDocs || { documents: [] };
      state.salesDocs.documents = [saved, ...(state.salesDocs.documents || []).filter((doc) => doc.id !== saved.id)];
      renderOrders();
      switchPanelMode("quotes");
      openSplitPane($("quotes-panel"), "recibos");
      $("quotes-status").textContent = `Recibo ${saved.number} listo.`;
    } catch (err) {
      setOrdersStatus(err.message || "No se pudo emitir el recibo.");
    }
  }

  function formatThousands(n) {
    return Number(n).toLocaleString("es-CO", { maximumFractionDigits: 0 });
  }

  function stockClass(stock) {
    if (stock === 0) return " is-out";
    return stock != null && stock <= 3 ? " is-low" : "";
  }

  const openProducts = new Set();

  function productThumbHtml(p) {
    const first = (p.photos || [])[0];
    return first
      ? `<img src="${productPhotoUrl(first)}" alt="" loading="lazy" />`
      : '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7.5h3l1.5-2h7l1.5 2h3V19H4zM12 16a3 3 0 1 0 0-6 3 3 0 0 0 0 6z"/></svg>';
  }

  function productRow(p, { open = false } = {}) {
    const ro = state.canManageGlobal ? "" : " disabled";
    const isOpen = open || (p.id && openProducts.has(p.id));
    return `
      <div class="product-row${stockClass(p.stock)}${isOpen ? " is-open" : ""}" data-id="${escapeHtml(p.id || "")}">
        <button type="button" class="product-thumb" aria-label="Fotos y detalles">${productThumbHtml(p)}</button>
        <div class="product-main">
          <input type="text" class="product-name" maxlength="120" placeholder="Nombre, ej: Tenis blancos" aria-label="Producto" value="${escapeHtml(p.name || "")}"${ro} />
          <div class="product-meta">
            <input type="text" class="product-price" inputmode="numeric" placeholder="Precio" aria-label="Precio" value="${p.price_cop != null ? "$" + formatThousands(p.price_cop) : ""}"${ro} />
            <label class="product-stock-field"><span>Quedan</span><input type="number" class="product-stock" min="0" step="1" placeholder="sin contar" aria-label="Cuántos quedan" value="${p.stock ?? ""}"${ro} /></label>
          </div>
        </div>
        <button type="button" class="product-toggle" aria-label="Fotos y detalles" aria-expanded="${isOpen ? "true" : "false"}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg></button>
        <div class="product-more">
          <label class="product-field"><span>Detalles</span><input type="text" class="product-details" maxlength="500" placeholder="Tallas, colores, sabores…" aria-label="Detalles" value="${escapeHtml(p.details || "")}"${ro} /></label>
          <div class="product-field"><span>Fotos <small>La IA las manda cuando piden verlo</small></span><div class="product-photos">${productPhotosHtml(p)}</div></div>
          <button type="button" class="link-btn product-remove"${ro}>Quitar producto</button>
        </div>
      </div>`;
  }

  function toggleProductRow(row, force) {
    const open = row.classList.toggle("is-open", force);
    row.querySelector(".product-toggle").setAttribute("aria-expanded", String(open));
    if (row.dataset.id) openProducts[open ? "add" : "delete"](row.dataset.id);
  }

  const MAX_PRODUCT_PHOTOS = 4;

  function productPhotoUrl(name) {
    return `${API}/outbound/assets/${encodeURIComponent(name)}`;
  }

  function productPhotosHtml(p, newName = "") {
    const photos = p.photos || [];
    const thumbs = photos
      .map((name) => `
        <span class="product-photo${name === newName ? " is-new" : ""}">
          <button type="button" class="product-photo-view" data-name="${escapeHtml(name)}" aria-label="Ver foto de ${escapeHtml(p.name || "")}" title="Ver en grande">
            <img src="${productPhotoUrl(name)}" alt="" loading="lazy" />
          </button>
          ${state.canManageGlobal ? `<button type="button" class="product-photo-remove" data-name="${escapeHtml(name)}" aria-label="Quitar foto" title="Quitar foto">×</button>` : ""}
        </span>`)
      .join("");
    const canAdd = state.canManageGlobal && photos.length < MAX_PRODUCT_PHOTOS;
    const add = canAdd
      ? `<label class="product-photo-add" title="La IA la manda cuando el cliente pida verlo">${photos.length ? "Otra foto" : "Agregar foto"}
          <input type="file" class="product-photo-input" accept="image/jpeg,image/png,image/webp" multiple hidden />
        </label>`
      : "";
    return thumbs + add;
  }

  function renderProductPhotos(row, product, newName = "") {
    row.querySelector(".product-photos").innerHTML = productPhotosHtml(product, newName);
    row.querySelector(".product-thumb").innerHTML = productThumbHtml(product);
  }

  function openPhotoViewer(src, caption) {
    let viewer = $("photo-viewer");
    if (!viewer) {
      viewer = document.createElement("div");
      viewer.id = "photo-viewer";
      viewer.className = "photo-viewer hidden";
      viewer.setAttribute("role", "dialog");
      viewer.setAttribute("aria-modal", "true");
      viewer.innerHTML = `
        <figure class="photo-viewer-card">
          <img alt="" />
          <figcaption></figcaption>
        </figure>
        <button type="button" class="photo-viewer-close" aria-label="Cerrar">×</button>`;
      viewer.addEventListener("click", (e) => {
        if (!e.target.closest(".photo-viewer-card img")) viewer.classList.add("hidden");
      });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape") viewer.classList.add("hidden");
      });
      document.body.appendChild(viewer);
    }
    viewer.querySelector("img").src = src;
    viewer.querySelector("figcaption").textContent = caption || "";
    viewer.classList.remove("hidden");
    viewer.querySelector(".photo-viewer-close").focus();
  }

  function upsertProduct(saved) {
    const items = state.products || [];
    const at = items.findIndex((p) => p.id === saved.id);
    state.products = at >= 0 ? items.map((p) => (p.id === saved.id ? saved : p)) : [...items, saved];
  }

  async function uploadProductPhotos(row, files) {
    await row._saving;
    const id = row.dataset.id;
    if (!id) {
      setProductsStatus("Escribe el nombre del producto antes de subir la foto");
      return;
    }
    let product = (state.products || []).find((p) => p.id === id);
    const room = MAX_PRODUCT_PHOTOS - (product?.photos?.length || 0);
    const queue = [...files].slice(0, room);
    for (const [i, file] of queue.entries()) {
      setProductsStatus(queue.length > 1 ? `Subiendo foto ${i + 1} de ${queue.length}…` : "Subiendo foto…");
      const fd = new FormData();
      fd.append("file", file);
      try {
        product = await api(`/products/${id}/photos`, { method: "POST", body: fd }, 30000);
      } catch (err) {
        setProductsStatus(err.message);
        break;
      }
      upsertProduct(product);
      renderProductPhotos(row, product, product.photos[product.photos.length - 1]);
    }
    if (files.length > room) setProductsStatus(`Cada producto puede tener hasta ${MAX_PRODUCT_PHOTOS} fotos`);
    else if (product) setProductsStatus(`✓ Listo — si piden fotos de ${product.name}, la IA las manda sola`);
    renderProductsSummary();
    refreshReadinessSoon();
  }

  async function removeProductPhoto(row, name) {
    try {
      const product = await api(`/products/${row.dataset.id}/photos/${encodeURIComponent(name)}`, { method: "DELETE" });
      upsertProduct(product);
      renderProductPhotos(row, product);
      renderProductsSummary();
      refreshReadinessSoon();
      setProductsStatus("Foto quitada");
    } catch (err) {
      setProductsStatus(err.message);
    }
  }

  function renderProducts() {
    const list = $("products-list");
    if (!list) return;
    const items = state.products || [];
    list.innerHTML = items.map(productRow).join("");
    syncProductsChrome();
    $("products-add-btn").disabled = !state.canManageGlobal;
    $("products-upload-btn")?.classList.toggle("hidden", !state.canManageGlobal);
    $("products-search")?.classList.toggle("hidden", items.length < 15);
    filterProducts();
  }

  function filterProducts() {
    const words = normalizeSearch($("products-search")?.value || "").split(" ").filter(Boolean);
    document.querySelectorAll("#products-list .product-row").forEach((row) => {
      if (!words.length) {
        row.hidden = false;
        return;
      }
      const text = normalizeSearch(
        `${row.querySelector(".product-name")?.value || ""} ${row.querySelector(".product-details")?.value || ""}`,
      );
      row.hidden = !words.every((w) => text.includes(w));
    });
  }

  function normalizeSearch(text) {
    return text.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").trim();
  }

  async function previewProductsFile(file) {
    if (!file) return;
    const btn = $("products-upload-btn");
    const box = $("products-import-preview");
    const slow = /\.(pdf|jpe?g|png|webp|heic)$/i.test(file.name);
    const maxMb = slow ? 14 : 15;
    const sizeMb = file.size / (1024 * 1024);
    if (sizeMb > maxMb) {
      box.classList.remove("hidden");
      const msg =
        `El archivo pesa ${sizeMb.toFixed(1)} MB y el máximo es ${maxMb} MB. ` +
        (slow ? "Comprímelo gratis en ilovepdf.com/es/comprimir_pdf y súbelo otra vez." : "");
      box.innerHTML = `<p class="import-error">${compressLinkHtml(msg)}</p>
        <div class="import-actions"><button type="button" class="btn ghost" data-import="cancel">Cerrar</button>${compressButtonHtml(msg)}</div>`;
      $("products-upload-input").value = "";
      return;
    }
    btn.disabled = true;
    box.classList.remove("hidden");
    box.innerHTML = `<p class="import-reading">Leyendo <strong>${escapeHtml(file.name)}</strong>…${
      slow ? " Los PDF y fotos tardan hasta un minuto." : ""
    }</p>`;
    const fd = new FormData();
    fd.append("file", file);
    try {
      state.importPreview = await api("/products/import-file", { method: "POST", body: fd }, slow ? 150000 : 30000);
      renderImportPreview();
    } catch (err) {
      box.innerHTML = `<p class="import-error">${compressLinkHtml(err.message)}</p>
        <div class="import-actions"><button type="button" class="btn ghost" data-import="cancel">Cerrar</button>${compressButtonHtml(err.message)}</div>`;
    } finally {
      btn.disabled = false;
      $("products-upload-input").value = "";
    }
  }

  const IMPORT_BUSINESS_LABELS = {
    restrictions: "Condiciones y políticas",
    delivery_info: "Cobertura y envíos",
    location_hours: "Dirección y horario",
    payment_methods: "Medios de pago",
    promotions: "Promociones",
  };

  function importBusinessHtml(business) {
    const keys = Object.keys(IMPORT_BUSINESS_LABELS).filter((k) => business?.[k]);
    if (!keys.length) return "";
    return `
      <div class="import-business">
        <h4>También aprendimos esto de tu negocio</h4>
        ${keys
          .map(
            (k) => `<details class="import-business-item">
              <summary>${IMPORT_BUSINESS_LABELS[k]}</summary>
              <p>${escapeHtml(business[k])}</p>
            </details>`,
          )
          .join("")}
        <label class="import-update"><input type="checkbox" id="import-business" checked /> Enseñárselo a mi IA (se suma a lo que ya tienes, no borra nada)</label>
      </div>`;
  }

  function renderImportPreview() {
    const p = state.importPreview;
    const box = $("products-import-preview");
    if (!p) {
      box.classList.add("hidden");
      box.innerHTML = "";
      return;
    }
    const shown = p.items.slice(0, 30);
    const noPrice = p.total - p.with_price;
    const facts = [
      `<strong>${p.total}</strong> producto${p.total === 1 ? "" : "s"} encontrado${p.total === 1 ? "" : "s"}`,
      p.new ? `${p.new} nuevo${p.new === 1 ? "" : "s"}` : "",
      p.existing ? `${p.existing} ya lo${p.existing === 1 ? "" : "s"} tienes` : "",
      noPrice ? `<span class="products-out">${noPrice} sin precio</span>` : "",
    ].filter(Boolean);
    const overflow = p.new > p.room
      ? `<p class="import-warning">Solo caben ${p.room} productos nuevos más; los demás no se agregan.</p>`
      : "";
    box.innerHTML = `
      <header class="import-head">
        <div>
          <h3>Esto encontramos en tu archivo</h3>
          <p>${facts.join(" · ")}</p>
        </div>
      </header>
      ${overflow}
      <div class="import-table-wrap${p.total ? "" : " hidden"}">
        <table class="import-table">
          <thead><tr><th>Producto</th><th>Precio</th><th>Unidades</th><th>Detalle</th></tr></thead>
          <tbody>${shown
            .map(
              (it) => `<tr${it.exists ? ' class="is-existing"' : ""}>
                <td>${escapeHtml(it.name)}${it.exists ? ' <span class="import-tag">ya existe</span>' : ""}</td>
                <td>${it.price_cop != null ? "$" + formatThousands(it.price_cop) : '<span class="products-out">sin precio</span>'}</td>
                <td>${it.stock != null ? it.stock : "—"}</td>
                <td class="import-detail">${escapeHtml(it.details || "")}</td>
              </tr>`,
            )
            .join("")}</tbody>
        </table>
      </div>
      ${p.total > shown.length ? `<p class="import-more">…y ${p.total - shown.length} más.</p>` : ""}
      ${p.existing ? `<label class="import-update"><input type="checkbox" id="import-update-existing" checked /> Actualizar precio y detalle de los que ya tengo</label>` : ""}
      ${importBusinessHtml(p.business)}
      <div class="import-actions">
        <button type="button" class="btn ghost" data-import="cancel">Cancelar</button>
        <button type="button" class="btn primary" data-import="confirm">${
          p.total ? `Importar ${p.total} producto${p.total === 1 ? "" : "s"}` : "Enseñárselo a mi IA"
        }</button>
      </div>`;
    box.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  async function confirmProductsImport(btn) {
    const p = state.importPreview;
    if (!p) return;
    btn.disabled = true;
    btn.textContent = "Importando…";
    try {
      const res = await api(
        "/products/import-items",
        {
          method: "POST",
          body: JSON.stringify({
            items: p.items,
            update_existing: $("import-update-existing")?.checked ?? true,
            business: $("import-business")?.checked ? p.business : null,
          }),
        },
        60000,
      );
      state.importPreview = null;
      renderImportPreview();
      state.products = res.products;
      renderProducts();
      const parts = [];
      if (res.created) parts.push(`${res.created} nuevo${res.created === 1 ? "" : "s"}`);
      if (res.updated) parts.push(`${res.updated} actualizado${res.updated === 1 ? "" : "s"}`);
      let msg = parts.length ? `✓ Listo: ${parts.join(" y ")}. La IA ya los conoce.` : "";
      if (res.business_saved?.length) {
        msg += `${msg ? " " : "✓ "}La IA aprendió: ${res.business_saved.join(", ").toLowerCase()}.`;
      }
      if (!msg) msg = "No había cambios para guardar.";
      if (res.limit_reached) msg += " Llegaste al máximo de productos; algunos no se agregaron.";
      setProductsStatus(msg);
      refreshReadinessSoon();
    } catch (err) {
      btn.disabled = false;
      btn.textContent = "Reintentar";
      setProductsStatus(err.message);
    }
  }

  function syncProductsChrome() {
    const rows = document.querySelectorAll("#products-list .product-row").length;
    $("products-empty").classList.toggle("hidden", rows > 0);
    renderProductsSummary();
  }

  function renderProductsSummary() {
    const el = $("products-summary");
    if (!el) return;
    const items = state.products || [];
    const out = items.filter((p) => p.stock === 0).length;
    const low = items.filter((p) => p.stock != null && p.stock > 0 && p.stock <= 3).length;
    const unpriced = items.filter((p) => !p.price_cop).length;
    const parts = [`${items.length} producto${items.length === 1 ? "" : "s"}`];
    if (unpriced) {
      parts.push(`<span class="products-out" title="La IA no puede cotizar${unpriced === 1 ? "lo" : "los"}">${unpriced} sin precio</span>`);
    }
    if (out) parts.push(`<span class="products-out">${out} agotado${out === 1 ? "" : "s"}</span>`);
    if (low) parts.push(`<span class="products-low">${low} con pocas unidades</span>`);
    const noPhoto = items.filter((p) => !(p.photos || []).length).length;
    if (noPhoto) parts.push(`<span class="products-muted">${noPhoto} sin foto</span>`);
    el.innerHTML = parts.join(" · ");
    el.classList.toggle("hidden", !items.length);
  }

  function renderProductsImport() {
    const hasCatalog = (state.quickShortcuts || []).some((s) => s.content);
    $("products-import-btn")?.classList.toggle("hidden", !hasCatalog || !state.canManageGlobal);
  }

  function setProductsStatus(text) {
    setStatusText("products-status", text);
  }

  function addProductRow() {
    const list = $("products-list");
    list.insertAdjacentHTML("beforeend", productRow({}, { open: true }));
    syncProductsChrome();
    list.lastElementChild.scrollIntoView({ block: "nearest" });
    list.lastElementChild.querySelector(".product-name").focus();
  }

  function readProductRow(row) {
    const digits = row.querySelector(".product-price").value.replace(/\D/g, "");
    const stockRaw = row.querySelector(".product-stock").value.trim();
    const stock = stockRaw === "" ? null : Math.max(0, Math.floor(Number(stockRaw)) || 0);
    return {
      name: row.querySelector(".product-name").value.trim(),
      price_cop: digits ? Number(digits) : null,
      stock,
      details: row.querySelector(".product-details").value.trim(),
    };
  }

  async function saveProductRow(row) {
    const body = readProductRow(row);
    if (!body.name) {
      if (row.dataset.id) setProductsStatus("Escribe el nombre del producto");
      return;
    }
    setProductsStatus("Guardando…");
    try {
      const id = row.dataset.id;
      const saved = await api(id ? `/products/${id}` : "/products", {
        method: id ? "PATCH" : "POST",
        body: JSON.stringify(body),
      });
      row.dataset.id = saved.id;
      if (row.classList.contains("is-open")) openProducts.add(saved.id);
      upsertProduct(saved);
      row.classList.toggle("is-out", saved.stock === 0);
      row.classList.toggle("is-low", stockClass(saved.stock) === " is-low");
      renderProductsSummary();
      row.querySelector(".product-price").value = saved.price_cop != null ? "$" + formatThousands(saved.price_cop) : "";
      setProductsStatus(saved.stock === 0 ? `✓ Guardado — ${saved.name} quedó agotado` : "✓ Guardado");
      refreshReadinessSoon();
    } catch (err) {
      setProductsStatus(err.message);
    }
  }

  function queueProductSave(row) {
    // Un producto nuevo se crea en el primer guardado: los cambios siguientes esperan su id.
    row._saving = (row._saving || Promise.resolve()).then(() => saveProductRow(row));
  }

  async function removeProductRow(row) {
    await row._saving;
    const id = row.dataset.id;
    if (id) {
      try {
        await api(`/products/${id}`, { method: "DELETE" });
      } catch (err) {
        setProductsStatus(err.message);
        return;
      }
      state.products = (state.products || []).filter((p) => p.id !== id);
    }
    row.remove();
    syncProductsChrome();
    setProductsStatus(id ? "Producto quitado" : "");
    if (id) refreshReadinessSoon();
  }

  async function importProductsFromCatalog() {
    const btn = $("products-import-btn");
    btn.disabled = true;
    setProductsStatus("Leyendo tu catálogo…");
    try {
      const res = await api("/products/import-catalog", { method: "POST" }, 20000);
      state.products = res.products;
      renderProducts();
      setProductsStatus(
        res.created
          ? `✓ Agregamos ${res.created} producto${res.created === 1 ? "" : "s"} de tu catálogo. Revisa los precios y pon cuántos quedan.`
          : "No encontramos productos nuevos con precio en tu catálogo.",
      );
      refreshReadinessSoon();
    } catch (err) {
      setProductsStatus(err.message);
    } finally {
      btn.disabled = false;
    }
  }

  async function importCatalogFromReadiness() {
    switchPanelMode("inventory");
    await importProductsFromCatalog();
  }

  let bizAutosaveTimer = null;
  let bizSaving = false;
  let bizSaveAgain = false;
  let bizLastSaved = "";

  function scheduleBizAutosave() {
    if (!state.canManageGlobal) return;
    clearTimeout(bizAutosaveTimer);
    bizAutosaveTimer = setTimeout(() => {
      bizAutosaveTimer = null;
      saveAiSetup({ auto: true });
    }, 1500);
  }

  function flushBizAutosave() {
    if (!bizAutosaveTimer) return;
    clearTimeout(bizAutosaveTimer);
    bizAutosaveTimer = null;
    saveAiSetup({ auto: true });
  }

  async function saveAiSetup({ auto = false } = {}) {
    if (!state.canManageGlobal) return;
    if (bizSaving) {
      bizSaveAgain = true;
      return;
    }
    const payload = readBizForm();
    const nameMissing = !payload.business_name && state.aiProfile?.business_name_is_placeholder;
    if (auto && (payload.business_name || "").length === 1) return setBizSaveStatus("");
    if (auto && JSON.stringify(payload) === bizLastSaved) return setBizSaveStatus("✓ Guardado");
    if (!auto && nameMissing && $("ai-setup-panel").dataset.pane === "negocio") {
      setBizSaveStatus("Escribe el nombre de tu negocio");
      $("biz-name").focus();
      return;
    }
    bizSaving = true;
    if (!auto) document.querySelectorAll(".ai-pane-save").forEach((b) => { b.disabled = true; });
    setBizSaveStatus("Guardando…");
    try {
      const profile = await api("/outbound/business-profile", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      bizLastSaved = JSON.stringify(payload);
      state.aiProfile = profile;
      if (auto) {
        renderBizSummary(profile);
        renderReadiness();
        renderAiList();
      } else {
        fillBizForm(profile);
      }
      setBusinessName(profile.business_name, profile.business_name_is_placeholder);
      await syncAutostart();
      const missing = missingReadiness();
      if (missing.length) {
        setBizSaveStatus(`✓ Guardado — aún falta: ${listEs(missing.map((i) => i.label.toLowerCase()))}`);
      } else {
        setBizSaveStatus(
          state.tenant?.ai_global_enabled
            ? "✓ Guardado: tu IA está encendida y ya puede vender sola"
            : "✓ Guardado: tu IA está lista. Enciéndela arriba, en IA",
        );
      }
      renderOnboarding();
    } catch (err) {
      setBizSaveStatus(err.message);
    } finally {
      bizSaving = false;
      updateAiSetupControls();
      if (bizSaveAgain) {
        bizSaveAgain = false;
        saveAiSetup({ auto: true });
      }
    }
  }

  function refreshAiSetupIfVisible() {
    if (state.panelMode === "ai") loadAiSetupPanel();
  }

  function newShortcutDraft() {
    return {
      id: crypto.randomUUID(),
      label: "",
      type: "text",
      text: "",
      image_path: null,
      image_url: null,
    };
  }

  async function loadQuickShortcuts() {
    try {
      state.quickShortcuts = await api("/quick-shortcuts");
    } catch {
      state.quickShortcuts = [];
    }
    renderQuickShortcuts();
    renderAiShortcutsSummary();
  }

  async function loadAvailability() {
    if (!state.canManageGlobal) {
      state.availability = null;
    } else {
      try {
        state.availability = await api("/availability/calendars");
      } catch {
        state.availability = null;
      }
    }
    $("ai-availability-row")?.classList.toggle("hidden", state.availability == null);
    renderAvailability(state.availability || []);
    renderAiList();
  }

  async function loadSiteConnection() {
    $("ai-site-row")?.classList.toggle("hidden", !state.canManageGlobal);
    if (!state.canManageGlobal) return;
    try {
      state.siteConnection = await api("/site-connection");
    } catch {
      state.siteConnection = null;
    }
    renderSiteConnection();
    renderAiList();
  }

  function renderSiteConnection() {
    const conn = state.siteConnection;
    const allowed = conn?.allowed !== false;
    const ok = !!conn?.connected && conn.status === "ok";
    $("site-plan-note")?.classList.toggle("hidden", allowed);
    // Si se desconectó, se vuelve a mostrar el campo para conectarla de nuevo.
    $("site-connect-form")?.classList.toggle("hidden", !allowed || ok);
    $("site-connected")?.classList.toggle("hidden", !conn?.connected);
    if (!conn?.connected) return;
    if (!$("site-connect-url").value) $("site-connect-url").value = conn.server_url ? new URL(conn.server_url).origin : "";
    $("site-connected-name").textContent = conn.name || "Tu página";
    $("site-connected-state").textContent = ok ? "· Conectada" : "· Se desconectó";
    const checksDates = conn.tools.some((t) => t.allowed);
    $("site-connected-note").textContent = !ok
      ? "Vuelve a conectarla para que la IA siga revisando las fechas."
      : checksDates
        ? "La IA ya revisa en tu página qué fechas están libres antes de responder."
        : "Tu página quedó conectada, pero no encontramos dónde revisar las fechas libres. Escríbenos y lo revisamos.";
    if (conn.last_error) $("site-connect-status").textContent = conn.last_error;
  }

  async function startSiteConnection() {
    const status = $("site-connect-status");
    const url = $("site-connect-url").value.trim();
    if (!url) {
      status.textContent = "Pega el enlace de tu página.";
      return;
    }
    status.textContent = "Revisando tu página…";
    try {
      const res = await api("/site-connection/start", { method: "POST", body: JSON.stringify({ url }) }, 45000);
      status.textContent = "Te llevamos a tu página para que inicies sesión y le des permiso a Omitel…";
      location.href = res.authorize_url;
    } catch (err) {
      status.textContent = err.message;
    }
  }

  async function disconnectSite() {
    if (!confirm("¿Desconectar tu página? La IA dejará de revisar las fechas en ella.")) return;
    try {
      state.siteConnection = await api("/site-connection", { method: "DELETE" });
      $("site-connect-status").textContent = "Desconectado.";
      renderSiteConnection();
    } catch (err) {
      $("site-connect-status").textContent = err.message;
    }
  }

  // Al volver de autorizar en la web del dueño: /panel?site=ok|error&msg=…
  async function openSiteConnectionResult() {
    const params = new URLSearchParams(location.search);
    const result = params.get("site");
    if (!result) return;
    const msg = params.get("msg") || "";
    params.delete("site");
    params.delete("msg");
    const rest = params.toString();
    history.replaceState(history.state, "", `${location.pathname}${rest ? `?${rest}` : ""}${location.hash}`);
    switchPanelMode("ai");
    openAiPane("pagina");
    await loadSiteConnection();
    $("site-connect-status").textContent = result === "ok" ? "¡Listo! Tu página quedó conectada." : msg;
  }

  function availabilityItemHtml(cal) {
    return `<li class="availability-item" data-id="${escapeHtml(cal.id || "")}">
      <label class="ai-field"><span>Nombre</span><input type="text" class="availability-name" maxlength="60" placeholder="Cabaña del lago" value="${escapeHtml(cal.name || "")}" /></label>
      <label class="ai-field"><span>Enlace del calendario (iCal)</span><input type="url" class="availability-url" maxlength="1000" placeholder="https://www.airbnb.com/calendar/ical/…" value="${escapeHtml(cal.url || "")}" /></label>
      <div class="availability-item-foot">
        <span class="availability-result muted small"></span>
        <button type="button" class="btn ghost small availability-check">Revisar enlace</button>
        <button type="button" class="btn ghost small availability-remove">Quitar</button>
      </div>
    </li>`;
  }

  function renderAvailability(items) {
    const list = $("availability-list");
    if (!list) return;
    list.innerHTML = items.map(availabilityItemHtml).join("");
    if (!items.length) addAvailabilityRow();
  }

  function addAvailabilityRow() {
    const list = $("availability-list");
    list.insertAdjacentHTML("beforeend", availabilityItemHtml({}));
    list.lastElementChild.querySelector(".availability-name").focus({ preventScroll: true });
  }

  function readAvailabilityRows() {
    return [...$("availability-list").querySelectorAll(".availability-item")]
      .map((li) => ({
        id: li.dataset.id || null,
        name: li.querySelector(".availability-name").value.trim(),
        url: li.querySelector(".availability-url").value.trim(),
      }))
      .filter((c) => c.name || c.url);
  }

  async function checkAvailabilityRow(li) {
    const url = li.querySelector(".availability-url").value.trim();
    const out = li.querySelector(".availability-result");
    out.classList.remove("is-ok", "is-error");
    if (!url) {
      out.textContent = "Pega primero el enlace.";
      out.classList.add("is-error");
      return;
    }
    out.textContent = "Revisando…";
    try {
      const res = await api("/availability/calendars/check", { method: "POST", body: JSON.stringify({ url }) }, 20000);
      out.textContent = res.busy_days
        ? `Funciona: ${res.busy_days} ${res.busy_days === 1 ? "día ocupado" : "días ocupados"} en los próximos 3 meses`
        : "Funciona: todo libre en los próximos 3 meses";
      out.classList.add("is-ok");
    } catch (err) {
      out.textContent = err.message;
      out.classList.add("is-error");
    }
  }

  async function saveAvailability() {
    const status = $("availability-status");
    const rows = readAvailabilityRows();
    const incomplete = rows.find((c) => !c.name || !c.url);
    if (incomplete) {
      status.textContent = "A cada uno ponle nombre y enlace.";
      return;
    }
    status.textContent = "Guardando…";
    try {
      state.availability = await api("/availability/calendars", {
        method: "PUT",
        body: JSON.stringify({ calendars: rows }),
      });
      renderAvailability(state.availability);
      renderAiList();
      status.textContent = state.availability.length
        ? "Guardado. La IA ya revisa estas fechas antes de ofrecerlas."
        : "Guardado.";
    } catch (err) {
      status.textContent = err.message;
    }
  }

  async function loadAnswerRules() {
    try {
      state.answerRules = await api("/ai-answer-rules");
    } catch {
      state.answerRules = { count: 0, review: 0, preview: [] };
    }
    renderAnswerRules();
  }

  function renderAnswerRules() {
    const data = state.answerRules || { count: 0, review: 0, preview: [] };
    const count = $("answer-rules-count");
    if (!count) return;
    count.textContent = data.count
      ? `${data.count} preguntas cargadas${data.review ? ` · ${data.review} las confirma un asesor` : ""}. Algunas:`
      : "Aún no hay respuestas oficiales.";
    $("answer-rules-preview").innerHTML = (data.preview || [])
      .map((r) => `<li><strong>${escapeHtml(r.name)}</strong><p class="small muted">${escapeHtml(aiRowText(r.response, 140))}</p></li>`)
      .join("");
    $("answer-rules-delete").classList.toggle("hidden", !data.count);
    $("answer-rules-upload").closest(".ai-pane-actions").classList.toggle("hidden", !state.canManageGlobal);
    renderAiList();
  }

  async function uploadAnswerRules(file) {
    const status = $("answer-rules-status");
    status.textContent = "Leyendo archivo…";
    try {
      const parsed = JSON.parse(await file.text());
      const list = Array.isArray(parsed) ? parsed : parsed.rules || parsed.reglas || [];
      const rules = list.map((r) => ({
        name: r.name ?? r.nombre ?? r.pregunta,
        triggers: r.triggers ?? r.disparadores,
        response: r.response ?? r.respuesta,
        mode: r.mode,
        review: r.review,
        enabled: r.enabled,
        materialId: r.materialId ?? r.material ?? r.portafolio,
      }));
      state.answerRules = await api("/ai-answer-rules", { method: "PUT", body: JSON.stringify({ rules }) });
      status.textContent = `Listo: la IA ya conoce ${state.answerRules.count} respuestas oficiales.`;
      renderAnswerRules();
    } catch (err) {
      status.textContent = err instanceof SyntaxError ? "El archivo no es un JSON válido." : err.message || "No se pudo subir el archivo.";
    }
  }

  async function deleteAnswerRules() {
    if (!confirm("¿Borrar todas las respuestas oficiales? La IA dejará de usarlas.")) return;
    try {
      state.answerRules = await api("/ai-answer-rules", { method: "DELETE" });
      $("answer-rules-status").textContent = "Respuestas oficiales borradas.";
      renderAnswerRules();
    } catch (err) {
      $("answer-rules-status").textContent = err.message || "No se pudo borrar.";
    }
  }

  async function loadFlows() {
    try {
      state.aiFlows = (await api("/ai-flows")).flows || [];
    } catch {
      state.aiFlows = [];
    }
    renderFlows();
  }

  function flowShortcutLabel(s) {
    const kind = s.type === "image" ? "Foto" : s.type === "document" ? "PDF" : "Texto";
    return `${s.label} · ${kind}`;
  }

  function flowStepHtml(step, j, total) {
    const shortcuts = state.quickShortcuts || [];
    let body;
    if (step.type === "text") {
      body = `<textarea class="flow-step-text" rows="1" maxlength="2000" placeholder="Escribe aquí el mensaje…">${escapeHtml(step.text || "")}</textarea>`;
    } else if (step.type === "image") {
      body = `<img class="flow-bubble-img" src="/api/v1/outbound/assets/${escapeHtml(step.path.split("/").pop())}" alt="Foto" loading="lazy" />`;
    } else if (step.type === "document") {
      body = `<div class="flow-bubble-doc"><span class="flow-step-pdf">PDF</span><span>${escapeHtml(step.file_name)}</span></div>`;
    } else if (step.uploading) {
      body = '<div class="flow-bubble-doc muted">Subiendo…</div>';
    } else {
      body = `<select class="flow-step-shortcut" aria-label="Atajo">${shortcuts
        .map((sc) => `<option value="${escapeHtml(sc.id)}"${sc.id === step.shortcut_id ? " selected" : ""}>⚡ ${escapeHtml(flowShortcutLabel(sc))}</option>`)
        .join("")}</select>`;
    }
    const kind = step.type === "image" ? " is-media" : "";
    return `<li class="flow-step" data-step="${j}">
      <div class="flow-step-tools">
        ${total > 1 ? `<button type="button" class="icon-btn" data-step-act="up" title="Mover arriba" aria-label="Mover arriba"${j === 0 ? " disabled" : ""}>↑</button>
        <button type="button" class="icon-btn" data-step-act="down" title="Mover abajo" aria-label="Mover abajo"${j === total - 1 ? " disabled" : ""}>↓</button>` : ""}
        <button type="button" class="icon-btn" data-step-act="remove" title="Quitar" aria-label="Quitar">🗑</button>
      </div>
      <div class="flow-bubble${kind}">${body}</div>
    </li>`;
  }

  function flowCardHtml(flow, i) {
    const greeting = flow.trigger === "first_contact";
    const hasShortcuts = (state.quickShortcuts || []).length > 0;
    const steps = flow.steps || [];
    const on = flow.active !== false;
    const customer = greeting
      ? "Hola, buenas 👋"
      : `¿${(flow.topic || "").split(",")[0].trim() || "…"}?`;
    return `<li class="flow-card${on ? "" : " is-off"}" data-flow="${i}">
      <div class="flow-card-head">
        <strong class="flow-card-title">${greeting ? "👋 Saludo de bienvenida" : "💬 Cuando pregunten por algo"}</strong>
        <label class="switch-row flow-switch" title="${on ? "Encendido" : "Apagado: no se envía"}">
          <span class="muted small">${on ? "Encendido" : "Apagado"}</span>
          <input type="checkbox" class="flow-active-input" role="switch"${on ? " checked" : ""} />
          <span class="switch" aria-hidden="true"></span>
        </label>
      </div>
      ${
        greeting
          ? '<p class="flow-step-label"><span class="flow-num">1</span> Se envía cuando un cliente nuevo te escribe por primera vez.</p>'
          : `<p class="flow-step-label"><span class="flow-num">1</span> ¿Qué pregunta el cliente?</p>
             <input type="text" class="flow-topic" maxlength="200" placeholder="Ej: precios, paquetes, baby shower" value="${escapeHtml(flow.topic || "")}" />`
      }
      <p class="flow-step-label"><span class="flow-num">2</span> ¿Qué le respondes? Así lo verá en WhatsApp:</p>
      <div class="flow-chat">
        <div class="flow-bubble-in">${escapeHtml(customer)}</div>
        <ol class="flow-steps">${steps.map((st, j) => flowStepHtml(st, j, steps.length)).join("")}</ol>
        ${steps.length ? "" : '<p class="flow-chat-empty">Agrega abajo el primer mensaje, foto o PDF 👇</p>'}
      </div>
      <div class="flow-card-foot">
        ${steps.length >= 8 ? "" : `<button type="button" class="btn ghost small" data-flow-add="text">✍️ Mensaje</button>
        <button type="button" class="btn ghost small" data-flow-add="file">📎 Foto o PDF</button>
        ${hasShortcuts ? '<button type="button" class="btn ghost small" data-flow-add="shortcut">⚡ Atajo</button>' : ""}`}
        <button type="button" class="link-btn flow-remove">Borrar flujo</button>
      </div>
    </li>`;
  }

  function autosizeFlowTexts(root) {
    root.querySelectorAll(".flow-step-text").forEach((t) => {
      t.style.height = "auto";
      t.style.height = `${t.scrollHeight}px`;
    });
  }

  function setFlowsDirty(dirty) {
    state.flowsDirty = dirty;
    const status = $("flows-status");
    if (status && dirty) status.textContent = "Tienes cambios sin guardar.";
  }

  function renderFlows() {
    const list = $("flows-list");
    if (!list) return;
    const flows = state.aiFlows || [];
    list.innerHTML = flows.length
      ? flows.map(flowCardHtml).join("")
      : `<li class="flows-example">
          <strong>¿Cómo funciona?</strong>
          <p>Ejemplo: un cliente pregunta <em>«¿cuánto vale el baby shower?»</em> y la IA le envía sola, en orden:</p>
          <ol><li>Un mensaje: «¡Claro! Te comparto el paquete 👇»</li><li>La foto del paquete</li><li>El PDF con los precios</li></ol>
          <p class="muted small">Empieza con tu saludo de bienvenida 👇</p>
        </li>`;
    const hasGreeting = flows.some((f) => f.trigger === "first_contact");
    document.querySelector('[data-flow-template="welcome"]')?.classList.toggle("hidden", hasGreeting);
    const canEdit = !!state.canManageGlobal;
    $("flows-templates")?.classList.toggle("hidden", !canEdit || flows.length >= 20);
    $("flows-save")?.closest(".ai-pane-actions")?.classList.toggle("hidden", !canEdit);
    list.querySelectorAll("input, textarea, select, button").forEach((el) => {
      if (!canEdit) el.disabled = true;
    });
    autosizeFlowTexts(list);
    renderAiList();
  }

  function syncFlowsFromDom() {
    const list = $("flows-list");
    if (!list) return;
    list.querySelectorAll(".flow-card").forEach((card) => {
      const flow = state.aiFlows[Number(card.dataset.flow)];
      if (!flow) return;
      flow.active = card.querySelector(".flow-active-input").checked;
      const topic = card.querySelector(".flow-topic");
      if (topic) flow.topic = topic.value;
      card.querySelectorAll(".flow-step").forEach((li) => {
        const step = flow.steps[Number(li.dataset.step)];
        if (!step) return;
        if (step.type === "text") step.text = li.querySelector(".flow-step-text").value;
        else if (step.type === "shortcut") step.shortcut_id = li.querySelector(".flow-step-shortcut").value;
      });
    });
  }

  function addFlowFromTemplate(kind) {
    syncFlowsFromDom();
    const shortcuts = state.quickShortcuts || [];
    const business = $("biz-name")?.value.trim();
    let flow;
    if (kind === "welcome") {
      flow = {
        name: "Bienvenida",
        trigger: "first_contact",
        steps: [{ type: "text", text: `¡Hola! 👋 Gracias por escribir${business ? ` a ${business}` : ""}. ¿En qué te puedo ayudar?` }],
      };
    } else if (kind === "prices") {
      const match = shortcuts.find((sc) => /precio|tarifa|men[uú]|carta|cat[aá]logo|lista/i.test(sc.label)) || shortcuts[0];
      flow = {
        name: "Precios",
        trigger: "asks_about",
        topic: "precios, cuánto cuesta, tarifas",
        steps: [
          { type: "text", text: "¡Claro! Te comparto nuestros precios 👇" },
          ...(match ? [{ type: "shortcut", shortcut_id: match.id }] : []),
        ],
      };
    } else {
      flow = { name: "", trigger: "asks_about", topic: "", steps: [{ type: "text", text: "" }] };
    }
    state.aiFlows = [...(state.aiFlows || []), { ...flow, active: true }];
    renderFlows();
    setFlowsDirty(true);
    const cards = $("flows-list").querySelectorAll(".flow-card");
    const card = cards[cards.length - 1];
    card?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    (card?.querySelector(".flow-topic:placeholder-shown") || card?.querySelector(".flow-step-text"))?.focus({ preventScroll: true });
    $("flows-status").textContent = "";
  }

  function onFlowsClick(e) {
    const card = e.target.closest(".flow-card");
    if (!card) return;
    syncFlowsFromDom();
    const flow = state.aiFlows[Number(card.dataset.flow)];
    const addKind = e.target.closest("[data-flow-add]")?.dataset.flowAdd;
    const stepAct = e.target.closest("[data-step-act]")?.dataset.stepAct;
    if (addKind === "file") {
      state.flowUploadTarget = Number(card.dataset.flow);
      $("flows-file-input").click();
      return;
    }
    if (addKind === "text") flow.steps.push({ type: "text", text: "" });
    else if (addKind === "shortcut") flow.steps.push({ type: "shortcut", shortcut_id: state.quickShortcuts[0]?.id });
    else if (stepAct) {
      const j = Number(e.target.closest(".flow-step").dataset.step);
      const to = stepAct === "up" ? j - 1 : j + 1;
      if (stepAct === "remove") flow.steps.splice(j, 1);
      else if (to >= 0 && to < flow.steps.length) [flow.steps[j], flow.steps[to]] = [flow.steps[to], flow.steps[j]];
    } else if (e.target.closest(".flow-remove")) {
      if (!confirm("¿Borrar este flujo?")) return;
      state.aiFlows.splice(Number(card.dataset.flow), 1);
    } else return;
    renderFlows();
    setFlowsDirty(true);
    if (addKind === "text") {
      const steps = $("flows-list").querySelector(`[data-flow="${card.dataset.flow}"]`)?.querySelectorAll(".flow-step-text");
      steps?.[steps.length - 1]?.focus();
    }
  }

  async function uploadFlowFile(file) {
    const flow = state.aiFlows[state.flowUploadTarget];
    if (!file || !flow) return;
    const tooBig = shortcutFileTooBig(file);
    if (tooBig) {
      alertWithCompress(tooBig);
      return;
    }
    syncFlowsFromDom();
    const step = { type: "uploading", uploading: true };
    flow.steps.push(step);
    renderFlows();
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await api("/quick-shortcuts/files", { method: "POST", body: fd }, 90000);
      Object.assign(step, { type: res.type, path: res.path, file_name: res.file_name || undefined, uploading: false });
      setFlowsDirty(true);
    } catch (err) {
      flow.steps.splice(flow.steps.indexOf(step), 1);
      $("flows-status").textContent = err.message || "No se pudo subir el archivo.";
    }
    renderFlows();
  }

  async function saveFlows() {
    syncFlowsFromDom();
    const status = $("flows-status");
    const flows = (state.aiFlows || []).map((f) => ({
      ...f,
      name: f.name || (f.trigger === "first_contact" ? "Bienvenida" : (f.topic || "").slice(0, 60)),
      steps: f.steps
        .filter((st) => (st.type === "text" ? st.text.trim() : st.type === "shortcut" ? st.shortcut_id : st.path))
        .map(({ uploading, ...st }) => st),
    }));
    if (flows.some((f) => !f.steps.length)) {
      status.textContent = "Cada flujo necesita al menos un mensaje, foto o PDF.";
      return;
    }
    if (flows.some((f) => f.trigger === "asks_about" && !(f.topic || "").trim())) {
      status.textContent = "Escribe por qué pregunta el cliente (ej: precios).";
      return;
    }
    status.textContent = "Guardando…";
    try {
      state.aiFlows = (await api("/ai-flows", { method: "PUT", body: JSON.stringify({ flows }) })).flows || [];
      state.flowsDirty = false;
      renderFlows();
      status.textContent = state.aiFlows.length ? "✅ Guardado. Pruébalo en «Probar mi IA»." : "Guardado.";
    } catch (err) {
      status.textContent = err.message;
    }
  }

  function renderAiShortcutsSummary() {
    const list = $("ai-shortcuts-summary");
    const btn = $("ai-shortcuts-config-btn");
    if (!list) return;
    const items = state.quickShortcuts || [];
    if (!items.length) {
      list.innerHTML = '<li class="muted">Aún no tienes atajos — agrega Menú, Precios, Horarios…</li>';
    } else {
      list.innerHTML = items.map((s) => {
        const kind = s.type === "image" ? "Foto" : s.type === "document" ? "PDF" : "Texto";
        const when = (s.send_when
          ? `<span class="muted small ai-shortcut-when">La IA lo envía: ${escapeHtml(s.send_when)}</span>`
          : "") + (s.ai_notes
          ? `<span class="muted small ai-shortcut-when">Reglas: ${escapeHtml(s.ai_notes)}</span>`
          : "");
        return `<li><strong>${escapeHtml(s.label)}</strong> <span class="muted small">· ${kind}</span>${when}</li>`;
      }).join("");
    }
    if (btn) btn.classList.toggle("hidden", !state.canManageGlobal);
    renderProductsImport();
    renderAiList();
  }

  function renderQuickShortcuts() {
    const wrap = $("quick-shortcuts-wrap");
    const bar = $("quick-shortcuts-bar");
    if (!wrap || !bar) return;

    const show = state.panelMode === "chats" && state.activeId && state.canWrite;
    wrap.classList.toggle("hidden", !show);

    if (!show) {
      bar.innerHTML = "";
      return;
    }

    const items = state.quickShortcuts || [];
    const pills = items.map((s) => {
      const icon = s.type === "image" ? "Foto · " : s.type === "document" ? "PDF · " : "";
      return `<button type="button" class="quick-shortcut-pill" data-shortcut-id="${escapeHtml(s.id)}" title="Enviar ${escapeHtml(s.label)}">${icon}${escapeHtml(s.label)}</button>`;
    }).join("");

    const editBtn = state.canManageGlobal
      ? `<button type="button" class="quick-shortcut-pill quick-shortcut-edit" id="edit-shortcuts-btn" title="Configurar atajos (todos los chats)">Atajos</button>`
      : "";

    bar.innerHTML = pills + editBtn;
    bar.querySelectorAll("[data-shortcut-id]").forEach((btn) => {
      btn.addEventListener("click", () => sendQuickShortcut(btn.dataset.shortcutId));
    });
    $("edit-shortcuts-btn")?.addEventListener("click", openShortcutsModal);
  }

  async function sendQuickShortcut(shortcutId) {
    if (!state.activeId || !state.canWrite) return;
    const pill = document.querySelector(`[data-shortcut-id="${shortcutId}"]`);
    if (pill) pill.disabled = true;
    try {
      await api("/whatsapp/status", {}, 8000).catch(() => null);
      const msg = await api(`/conversations/${state.activeId}/messages/shortcut`, {
        method: "POST",
        body: JSON.stringify({ shortcut_id: shortcutId }),
      });
      const exists = state.messages.some((m) => m.id === msg.id);
      if (!exists) {
        state.messages.push(msg);
        state._messagesSig = state.messages
          .map((m) => m.id || `${m.body}|${m.created_at}`)
          .join("\n");
        renderMessages();
      }
    } catch (err) {
      alert(err.message);
    } finally {
      if (pill) pill.disabled = false;
    }
  }

  function openShortcutsModal() {
    state.shortcutsDraft = (state.quickShortcuts || []).map((s) => ({ ...s }));
    if (!state.shortcutsDraft.length) state.shortcutsDraft.push(newShortcutDraft());
    renderShortcutsEditor();
    $("shortcuts-modal").classList.remove("hidden");
  }

  function closeShortcutsModal() {
    $("shortcuts-modal").classList.add("hidden");
  }

  const SHORTCUT_PDF_MAX_MB = 10;
  const SHORTCUT_IMAGE_MAX_MB = 5;

  function shortcutFileTooBig(file) {
    const isPdf = file.type === "application/pdf" || /\.pdf$/i.test(file.name || "");
    const maxMb = isPdf ? SHORTCUT_PDF_MAX_MB : SHORTCUT_IMAGE_MAX_MB;
    const sizeMb = file.size / (1024 * 1024);
    if (sizeMb <= maxMb) return "";
    const what = isPdf ? "El PDF" : "La imagen";
    const fix = isPdf
      ? "Comprímelo gratis en ilovepdf.com/es/comprimir_pdf (compresión recomendada) y súbelo otra vez: se sigue viendo bien y a tus clientes les carga más rápido."
      : "Reduce su tamaño (por ejemplo con una captura de pantalla) y súbela otra vez.";
    return `${what} pesa ${sizeMb.toFixed(1)} MB y el máximo es ${maxMb} MB.\n\n${fix}`;
  }

  function renderShortcutsEditor() {
    const list = $("shortcuts-editor-list");
    if (!list) return;
    list.innerHTML = state.shortcutsDraft.map((s, idx) => {
      const type = s.type || "text";
      const isFile = type === "image" || type === "document";
      const hasFile = type === "image" ? !!s.image_path : type === "document" && !!s.file_path;
      const preview = type === "image" && s.image_url
        ? `<img src="${escapeHtml(s.image_url)}" class="shortcut-thumb" alt="" />`
        : type === "document" && s.file_path
          ? `<span class="small">${escapeHtml(s.file_name || "catalogo.pdf")}</span>`
          : "";
      const uploadLabel = s.uploading
        ? (type === "image" ? "Leyendo foto…" : "Subiendo PDF…")
        : type === "image" ? "Subir foto" : "Subir PDF";
      const accept = type === "image"
        ? "image/jpeg,image/png,image/webp,image/gif"
        : "application/pdf,.pdf";
      const contentHint = s.content_failed
        ? "No pude leer el archivo automáticamente. Escribe aquí tus productos y precios para que la IA los conozca."
        : "La IA usa esto para responder precios y productos sin reenviar el archivo. Puedes corregirlo.";
      return `
        <div class="shortcut-editor-row" data-idx="${idx}">
          <input type="text" class="shortcut-label" maxlength="20" placeholder="Nombre — ej: Menú" value="${escapeHtml(s.label || "")}" />
          <div class="shortcut-type-row">
            <label><input type="radio" name="stype-${idx}" value="text" ${type === "text" ? "checked" : ""} /> Texto</label>
            <label><input type="radio" name="stype-${idx}" value="image" ${type === "image" ? "checked" : ""} /> Foto</label>
            <label><input type="radio" name="stype-${idx}" value="document" ${type === "document" ? "checked" : ""} /> PDF</label>
          </div>
          <div class="shortcut-text-wrap ${isFile ? "hidden" : ""}">
            <textarea class="shortcut-text" rows="4" maxlength="10000" placeholder="Ej: Hola! Aquí tienes nuestros precios…">${escapeHtml(s.text || "")}</textarea>
          </div>
          <div class="shortcut-image-wrap ${isFile ? "" : "hidden"}">
            <label class="btn ghost small wa-upload-btn">
              ${uploadLabel}
              <input type="file" class="shortcut-file-input" accept="${accept}" ${s.uploading ? "disabled" : ""} hidden />
            </label>
            ${preview}
          </div>
          ${type === "document" && hasFile
            ? `<p class="small muted">Este PDF se envía tal cual. Para que la IA conozca tus productos y precios, cárgalos en Inventario.</p>`
            : ""}
          <div class="shortcut-when-wrap">
            <label class="small muted">¿Cuándo lo envía la IA? (opcional)</label>
            <textarea class="shortcut-when" rows="2" maxlength="1000" placeholder="Ej: cuando pregunten por baby shower o decoración para baby shower">${escapeHtml(s.send_when || "")}</textarea>
          </div>
          <div class="shortcut-when-wrap">
            <label class="small muted">Lo que la IA debe saber de ${isFile ? "este archivo" : "esto"} (opcional)</label>
            <textarea class="shortcut-notes" rows="3" maxlength="2000" placeholder="Ej: El personaje de Pan (Dragon Ball) solo está en la Opción 3; en la 1 y la 2 no, porque tiene costo adicional.">${escapeHtml(s.ai_notes || "")}</textarea>
            <p class="small muted">Las letras pequeñas: qué incluye cada opción y qué no. La IA lo cumple siempre; si le preguntan algo que no está aquí, te lo pregunta antes de responder.</p>
          </div>
          <div class="shortcut-content-wrap ${type === "image" && hasFile ? "" : "hidden"}">
            <label class="small muted">Lo que la IA sabe de este archivo</label>
            <textarea class="shortcut-content" rows="4" maxlength="4000" placeholder="Ej: Tenis blancos $120.000 (tallas 36-42)…">${escapeHtml(s.content || "")}</textarea>
            <p class="small muted">${contentHint}</p>
          </div>
          <button type="button" class="btn-link shortcut-remove-btn">Quitar</button>
        </div>`;
    }).join("");

    list.querySelectorAll(".shortcut-editor-row").forEach((row) => {
      const idx = parseInt(row.dataset.idx, 10);
      row.querySelector(".shortcut-label")?.addEventListener("input", (e) => {
        state.shortcutsDraft[idx].label = e.target.value;
      });
      row.querySelectorAll(`input[name="stype-${idx}"]`).forEach((radio) => {
        radio.addEventListener("change", (e) => {
          state.shortcutsDraft[idx].type = e.target.value;
          renderShortcutsEditor();
        });
      });
      row.querySelector(".shortcut-text")?.addEventListener("input", (e) => {
        state.shortcutsDraft[idx].text = e.target.value;
      });
      row.querySelector(".shortcut-content")?.addEventListener("input", (e) => {
        state.shortcutsDraft[idx].content = e.target.value;
      });
      row.querySelector(".shortcut-when")?.addEventListener("input", (e) => {
        state.shortcutsDraft[idx].send_when = e.target.value;
      });
      row.querySelector(".shortcut-notes")?.addEventListener("input", (e) => {
        state.shortcutsDraft[idx].ai_notes = e.target.value;
      });
      row.querySelector(".shortcut-file-input")?.addEventListener("change", async (e) => {
        const file = e.target.files?.[0];
        if (!file) return;
        const tooBig = shortcutFileTooBig(file);
        if (tooBig) {
          e.target.value = "";
          alertWithCompress(tooBig);
          return;
        }
        const draft = state.shortcutsDraft[idx];
        draft.uploading = true;
        renderShortcutsEditor();
        try {
          const fd = new FormData();
          fd.append("file", file);
          const res = await api("/quick-shortcuts/files", { method: "POST", body: fd }, 90000);
          draft.type = res.type;
          if (res.type === "document") {
            draft.file_path = res.path;
            draft.file_name = res.file_name;
            draft.image_path = null;
            draft.image_url = null;
          } else {
            draft.image_path = res.path;
            draft.image_url = res.url;
            draft.file_path = null;
            draft.file_name = null;
          }
          draft.content = res.content || "";
          draft.content_failed = res.type === "image" && !res.content_ok;
        } catch (err) {
          alertWithCompress(err.message);
        } finally {
          draft.uploading = false;
          renderShortcutsEditor();
        }
      });
      row.querySelector(".shortcut-remove-btn")?.addEventListener("click", () => {
        state.shortcutsDraft.splice(idx, 1);
        if (!state.shortcutsDraft.length) state.shortcutsDraft.push(newShortcutDraft());
        renderShortcutsEditor();
      });
    });
  }

  async function saveQuickShortcuts() {
    const payload = state.shortcutsDraft
      .filter((s) => s.label?.trim())
      .map((s) => {
        const type = s.type || "text";
        return {
        id: s.id,
        label: s.label.trim(),
          type,
          text: type === "text" ? (s.text || "").trim() : null,
          image_path: type === "image" ? s.image_path : null,
          file_path: type === "document" ? s.file_path : null,
          file_name: type === "document" ? s.file_name : null,
          content: type !== "text" ? (s.content || "").trim() || null : null,
          send_when: (s.send_when || "").trim() || null,
          ai_notes: (s.ai_notes || "").trim() || null,
        };
      })
      .filter((s) => (s.type === "text" ? s.text : s.type === "image" ? s.image_path : s.file_path));

    $("shortcuts-save-btn").disabled = true;
    try {
      state.quickShortcuts = await api("/quick-shortcuts", {
        method: "PUT",
        body: JSON.stringify({ shortcuts: payload }),
      });
      closeShortcutsModal();
      renderQuickShortcuts();
    } catch (err) {
      alert(err.message);
    } finally {
      $("shortcuts-save-btn").disabled = false;
    }
  }

  function aiAllowedInChat(conv) {
    return !state.tenant || !!state.tenant.ai_global_enabled || !!conv?.ai_override_global;
  }

  function applyTenantAi(fresh) {
    if (!state.tenant || !fresh) return;
    const autostarted = !!state.tenant.ai_autostart_pending && !state.tenant.ai_global_enabled && !!fresh.ai_global_enabled;
    state.tenant.ai_autostart_pending = !!fresh.ai_autostart_pending;
    if (state.tenant.ai_global_enabled === fresh.ai_global_enabled) return;
    state.tenant.ai_global_enabled = fresh.ai_global_enabled;
    $("toggle-ai-global").checked = fresh.ai_global_enabled;
    syncAiSwitchLabel();
    renderReadyBanner();
    onAiGlobalChanged(fresh.ai_global_enabled);
    if (autostarted) toast("¡Tu IA ya está encendida! Desde ahora les responde a tus clientes.", { tone: "ok", duration: 6000 });
  }

  let autostartChecking = false;
  async function syncAutostart() {
    if (autostartChecking || !state.tenant?.ai_autostart_pending || state.tenant.ai_global_enabled) return;
    if (!state.aiProfile?.readiness?.ready) return;
    autostartChecking = true;
    try {
      applyTenantAi(await api("/tenants/me"));
    } catch {
      /* lo vuelve a intentar en la próxima carga */
    } finally {
      autostartChecking = false;
    }
  }

  function onAiGlobalChanged(enabled) {
    // Al prender la global, el backend borra las excepciones por chat.
    if (enabled) state.conversations.forEach((c) => (c.ai_override_global = false));
    renderAiAlerts();
    renderConversationList();
    if (state.activeId) {
      const conv = state.conversations.find((c) => c.id === state.activeId);
      if (conv) syncChatToggles(conv);
    }
  }

  function setManualMode(on) {
    const input = $("toggle-mode-manual");
    if (!input || input.checked === on || input.disabled) return;
    input.checked = on;
    input.dispatchEvent(new Event("change"));
  }

  function aiBlockReasonForConv(conv) {
    if (!conv) return null;
    const off = aiOffReason();
    if (off && off.tone !== "pause") return { text: off.short || off.title, action: off.action };
    const canEdit = state.canWrite && state.wa.status === "connected";
    if (!aiAllowedInChat(conv)) {
      return {
        text: "IA en pausa: respondes tú.",
        action: canEdit ? { label: "Que responda aquí", run: () => patchConversationAi(true) } : null,
      };
    }
    if (!conv.ai_active) {
      const personal = conv.imported_legacy && !conv.bait_sent;
      return {
        text: personal ? "Chat personal: la IA no responde." : "IA apagada en este chat.",
        action: canEdit ? { label: personal ? "Que responda aquí" : "Encender aquí", run: () => patchConversationAi(true) } : null,
      };
    }
    if (conv.mode === "manual") {
      return {
        text: "Modo manual: respondes tú.",
        action: canEdit ? { label: "Volver a la IA", run: () => setManualMode(false) } : null,
      };
    }
    // Checklist incompleto ya no bloquea la IA; solo orienta en Personalizar IA.
    return null;
  }

  async function patchConversationAi(enabled) {
    if (!state.activeId) {
      alert("Selecciona un chat primero.");
      return;
    }
    if (!state.canWrite) {
      alert("Tu usuario no puede editar chats. Pide acceso de agente o dueño.");
      return;
    }
    const input = $("toggle-ai-chat");
    const prev = !!input?.checked;
    if (input) input.checked = !!enabled;
    try {
      const conv = await api(`/conversations/${state.activeId}/ai`, {
        method: "PATCH",
        body: JSON.stringify({ ai_active: !!enabled }),
      });
      upsertConversation(conv);
      if (conv.id === state.activeId) syncChatToggles(conv);
      if (enabled && conv.ai_active && conv.mode !== "manual") {
        try {
          await api(`/conversations/${state.activeId}/ai/trigger`, { method: "POST" }, 20000);
        } catch (triggerErr) {
          const msg = String(triggerErr.message || "");
          if (!/pendiente|manual|global|desactivada/i.test(msg)) {
            devWarn("IA trigger:", msg);
          }
        }
      }
    } catch (err) {
      if (input) input.checked = prev;
      alert(err.message || "No se pudo cambiar la IA en este chat");
    }
  }

  function showAiNotice(text, isError) {
    state.aiNotice = { text, isError: !!isError };
    renderAiAlerts();
    clearTimeout(state.aiNoticeTimer);
    state.aiNoticeTimer = setTimeout(() => {
      state.aiNotice = null;
      renderAiAlerts();
    }, 120000);
  }

  async function refreshAiStatus() {
    try {
      const fresh = await api("/ai/status", {}, 15000);
      if (!fresh) return;
      state.aiStatus = fresh;
      renderAiAlerts();
      if (state.activeId) {
        const conv = state.conversations.find((c) => c.id === state.activeId);
        if (conv) syncChatToggles(conv);
      }
    } catch (_) {
      /* panel sin sesión o backend caído */
    }
  }

  function renderAiAlerts() {
    renderStatusStrip();
  }

  $("chat-ai-hint").addEventListener("click", (e) => {
    if (e.target.closest(".chat-ai-hint-btn")) chatHintAction?.();
  });

  function syncChatToggles(conv) {
    $("toggle-mode-manual").checked = conv.mode === "manual";
    $("toggle-ai-chat").checked = !!conv.ai_active && aiAllowedInChat(conv);
    const canEdit = state.canWrite && state.wa.status === "connected";
    $("toggle-mode-manual").disabled = !canEdit;
    $("toggle-ai-chat").disabled = !canEdit;
    syncInterestButtons(conv);
    syncChatMemory(conv);
    const canRetry = state.canWrite && conv.ai_active && aiAllowedInChat(conv) && conv.mode !== "manual";
    $("ai-retry-btn").classList.toggle("hidden", !canRetry);
    $("ai-retry-btn").disabled = !canRetry;
    $("chat-delete-btn")?.classList.toggle("hidden", !state.canManageGlobal);
    const hint = aiBlockReasonForConv(conv);
    const hintEl = $("chat-ai-hint");
    chatHintAction = hint?.action?.run || null;
    if (hint) {
      hintEl.innerHTML = `<span class="chat-ai-hint-text">${escapeHtml(hint.text)}</span>${
        hint.action ? `<button type="button" class="chat-ai-hint-btn">${escapeHtml(hint.action.label)}</button>` : ""
      }`;
      hintEl.classList.remove("hidden");
    } else {
      hintEl.textContent = "";
      hintEl.classList.add("hidden");
    }
  }

  function memoryLines(conv) {
    return String(conv?.client_notes || "")
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean);
  }

  function syncChatMemory(conv) {
    const box = $("chat-memory");
    const form = $("chat-memory-form");
    if (!box || !form.classList.contains("hidden")) return;
    const lines = memoryLines(conv);
    $("chat-memory-text").textContent = lines.join(" · ");
    $("chat-memory-view").disabled = !state.canWrite;
    box.classList.toggle("hidden", !lines.length);
  }

  function editChatMemory(open) {
    const conv = state.conversations.find((c) => c.id === state.activeId);
    $("chat-memory-form").classList.toggle("hidden", !open);
    $("chat-memory-view").classList.toggle("hidden", open);
    if (open) {
      const input = $("chat-memory-input");
      input.value = memoryLines(conv).join("\n");
      input.focus();
    } else {
      syncChatMemory(conv);
    }
  }

  async function saveChatMemory(event) {
    event.preventDefault();
    if (!state.activeId || !state.canWrite) return;
    const submit = $("chat-memory-form").querySelector("button[type=submit]");
    submit.disabled = true;
    try {
      const updated = await api(`/conversations/${state.activeId}/notes`, {
        method: "PATCH",
        body: JSON.stringify({ client_notes: $("chat-memory-input").value }),
      });
      upsertConversation(updated);
      editChatMemory(false);
    } catch (err) {
      alert(err.message);
    } finally {
      submit.disabled = false;
    }
  }

  function syncInterestButtons(conv) {
    const interestedBtn = $("mark-interested-btn");
    const paidBtn = $("mark-paid-btn");
    const notInterestedBtn = $("mark-not-interested-btn");
    if (!interestedBtn || !notInterestedBtn) return;
    const status = conv?.interest_status || null;
    interestedBtn.classList.toggle("active", status === "interested");
    interestedBtn.classList.toggle("interested", status === "interested");
    if (paidBtn) {
      paidBtn.classList.toggle("active", status === "paid");
      paidBtn.classList.toggle("paid", status === "paid");
      paidBtn.disabled = !state.canWrite;
    }
    notInterestedBtn.classList.toggle("active", status === "not_interested");
    notInterestedBtn.classList.toggle("not-interested", status === "not_interested");
    const disabled = !state.canWrite;
    interestedBtn.disabled = disabled;
    notInterestedBtn.disabled = disabled;
  }

  async function setConversationInterest(status) {
    if (!state.activeId || !state.canWrite) return;
    const conv = state.conversations.find((c) => c.id === state.activeId);
    const next = conv?.interest_status === status ? null : status;
    const interestedBtn = $("mark-interested-btn");
    const paidBtn = $("mark-paid-btn");
    const notInterestedBtn = $("mark-not-interested-btn");
    interestedBtn.disabled = true;
    if (paidBtn) paidBtn.disabled = true;
    notInterestedBtn.disabled = true;
    try {
      const updated = await api(`/conversations/${state.activeId}/interest`, {
        method: "PATCH",
        body: JSON.stringify({ interest_status: next }),
      });
      upsertConversation(updated);
      if (updated.id === state.activeId) syncChatToggles(updated);
    } catch (err) {
      alert(err.message);
      syncInterestButtons(conv);
    }
  }

  async function selectConversation(id) {
    pullInFlight = false;
    if ((pendingImage && pendingImage.conversationId !== id) || (pendingFile && pendingFile.conversationId !== id)) {
      clearPendingImage();
    }
    cancelVoiceNote();
    if (state.activeId !== id) clearReply();
    if (state.activeId && state.activeId !== id) cacheMessages(state.activeId, state.messages);
    state.activeId = id;
    $("chat-memory-form").classList.add("hidden");
    $("chat-memory-view").classList.remove("hidden");
    state.messages = [];
    state._messagesSig = "";
    const conv = state.conversations.find((c) => c.id === id);
    if (!conv) return;

    const wasOpen = !activeChat.classList.contains("hidden");
    if (isPhoneLayout() && !history.state?.omitelChat) history.pushState({ omitelChat: true }, "");
    emptyChat.classList.add("hidden");
    activeChat.classList.remove("hidden");
    messagesEl.innerHTML = "";
    if (isPhoneLayout() && !wasOpen) {
      animateIn($("chat-area"), { x: 36, opacity: 0.4, duration: 300, easing: EASE_DRAWER });
    } else if (!wasOpen) {
      animateIn(activeChat, { y: 6, duration: 200 });
    }
    $("chat-title").textContent = convTitle(conv);
    $("chat-avatar").outerHTML = avatarHtml(convTitle(conv), "avatar chat-avatar").replace("<span ", '<span id="chat-avatar" ');
    applyChatContactPhone(conv);
    applyChatAdOrigin(conv);
    syncChatToggles(conv);
    syncAssigneeUI(conv);
    renderConversationList();
    renderQuickShortcuts();
    renderStatusStrip();

    const cached = msgCache.get(id);
    let stopSkel = () => {};
    if (cached) {
      state.messages = cached;
      renderMessages();
    } else {
      stopSkel = showSkeleton(messagesEl, "messages", 0, 80);
    }

    try {
      const msgs = dedupeMessages(await api(`/conversations/${id}/messages`));
      stopSkel();
      if (state.activeId !== id) return;
      state.messages = msgs;
      cacheMessages(id, msgs);
      state._messagesSig = msgs
        .map((m) => m.id || `${m.body}|${m.created_at}`)
        .join("\n");
      renderMessages();
      if (!cached) animateIn(messagesEl, { y: 4, duration: 180 });
      if (state.wa.status === "connected") pullActiveChat();
      if (conv.unread_count) {
        conv.unread_count = 0;
        renderConversationList();
      }
    } catch (err) {
      stopSkel();
      console.error(err);
    }
  }

  async function loadInitial() {
    conversationList.innerHTML = skeletonHtml("chats", 7);
    try {
      const me = state.user || (await api("/auth/me"));
      applyUserFromMe(me);

      const [tenant, wa, aiStatus, bizProfile, subscription] = await Promise.all([
        api("/tenants/me").catch(() => null),
        api("/whatsapp/status", {}, 8000).catch(() => ({
          status: "disconnected",
          qr_base64: null,
          phone_number: null,
          chatwoot_inbox_url: null,
        })),
        api("/ai/status", {}, 15000).catch(() => null),
        api("/outbound/business-profile").catch(() => null),
        api("/subscriptions/me").catch(() => null),
      ]);
      await loadQuickShortcuts().catch(() => {});
      loadTeamUsers().catch(() => {});
      loadOnboardingStatus();

      state.tenant = tenant;
      state.chatAssignees = !!tenant?.chat_assignees_enabled;
      state.aiStatus = aiStatus;
      state.aiProfile = bizProfile;
      state.subscription = subscription;

      if (tenant) {
        setBusinessName(tenant.business_name, !!bizProfile?.business_name_is_placeholder);
      $("toggle-ai-global").checked = tenant.ai_global_enabled;
      syncAiSwitchLabel();
      }
      renderReadiness();
      loadAiQuestions({ badgeOnly: true });
      loadOrders();

      applyWaSession(wa);
      setChatListTab(state.chatListTab);
      if (!state.syncInProgress) {
        try {
          const all = sortConversations(await api("/conversations?archived=false", {}, 30000));
          state.convCache = all;
          state.convFetchedAt = Date.now();
          recalculateInterestedCount(all);
          const filtered =
            state.chatListTab === "all"
              ? all
              : all.filter((c) => matchesInterestTab(c, state.chatListTab));
          setConversations(filtered);
        } catch {
          state.conversations = [];
          recalculateInterestedCount([]);
        }
      } else {
        state.conversations = [];
        recalculateInterestedCount([]);
      }
      sendForm.classList.toggle("disabled", !state.canWrite || state.wa.status !== "connected");
      messageInput.disabled = !state.canWrite || state.wa.status !== "connected";

      renderConversationList();
      renderWaUi();
      renderAiAlerts();
      renderOnboarding();
      if (
        bizProfile?.business_name_is_placeholder &&
        state.canManageGlobal &&
        !sessionStorage.getItem("omitel_name_prompted")
      ) {
        sessionStorage.setItem("omitel_name_prompted", "1");
        openBusinessNameSetup();
      }
      connectWs();
      startWaHeartbeat();
      if (state.wa.status === "connected") startLivePoll();
      maybeShowMorningSummary();
    } catch (err) {
      conversationList.innerHTML = `<li class="conversation-item"><span class="error">${escapeHtml(err.message)}</span></li>`;
    } finally {
      renderWaUi();
    }
  }

  /** «OPERADORES» o «laura» → «Operadores», «Laura»: un saludo en mayúsculas se lee como un grito. */
  function firstName() {
    const word = (state.user?.full_name || "").trim().split(/\s+/)[0] || "";
    if (!word || word.includes("@")) return "";
    const rest = word === word.toLocaleUpperCase("es") ? word.slice(1).toLocaleLowerCase("es") : word.slice(1);
    return word.charAt(0).toLocaleUpperCase("es") + rest;
  }

  function plural(n, one, many) {
    return `${n} ${n === 1 ? one : many}`;
  }

  function morningSummaryText(s) {
    const parts = [];
    if (s.attended) {
      const interested = s.interested
        ? ` y ${s.interested === 1 ? "1 quedó interesado" : `${s.interested} quedaron interesados`}`
        : "";
      parts.push(`Anoche tu IA atendió a ${plural(s.attended, "cliente", "clientes")}${interested}.`);
    }
    if (s.appointments_today) {
      const next = s.next_appointment_at ? `; la próxima es a las ${s.next_appointment_at}` : "";
      const line = `Hoy tienes ${plural(s.appointments_today, "cita", "citas")}${next}`;
      parts.push(line.endsWith(".") ? line : `${line}.`);
    }
    return parts.join(" ");
  }

  /** Una vez al día, al abrir el panel en la mañana: lo que pasó mientras el dueño dormía. */
  let morningLoading = false;
  async function maybeShowMorningSummary() {
    const hour = new Date().getHours();
    if (!state.user?.tenant_id || hour < 5 || hour >= 12 || $("morning-card") || morningLoading) return;
    const seenKey = `omitel_morning_${state.user.tenant_id}`;
    let summary;
    morningLoading = true;
    try {
      summary = await api("/results/morning");
    } catch {
      return;
    } finally {
      morningLoading = false;
    }
    if (localStorage.getItem(seenKey) === summary.date) return;
    const text = morningSummaryText(summary);
    if (!text) return;
    localStorage.setItem(seenKey, summary.date);

    const first = firstName();
    const actions = [];
    if (summary.interested) actions.push({ label: "Ver interesados", run: () => { $("mode-chats")?.click(); $("tab-chats-interested")?.click(); } });
    if (summary.appointments_today) actions.push({ label: "Ver citas de hoy", run: () => $("mode-appointments")?.click() });
    const card = document.createElement("div");
    card.id = "morning-card";
    card.className = "morning-card";
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-label", "Resumen de la mañana");
    card.innerHTML = `
      <button type="button" class="morning-card-close" aria-label="Cerrar">×</button>
      <span class="morning-card-sun" aria-hidden="true"></span>
      <p class="morning-card-hello">¡Buen día${first ? `, ${escapeHtml(first)}` : ""}!</p>
      <p class="morning-card-text">${escapeHtml(text)}</p>
      <div class="morning-card-actions">${actions
        .map((a, i) => `<button type="button" class="btn ${i ? "ghost" : "primary"} small" data-i="${i}">${escapeHtml(a.label)}</button>`)
        .join("")}</div>`;
    const close = () => {
      card.classList.remove("is-open");
      setTimeout(() => card.remove(), 260);
    };
    card.addEventListener("click", (e) => {
      if (e.target.closest(".morning-card-close")) return close();
      const btn = e.target.closest("[data-i]");
      if (!btn) return;
      actions[Number(btn.dataset.i)]?.run();
      close();
    });
    document.body.appendChild(card);
    card.getBoundingClientRect();
    card.classList.add("is-open");
  }

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && state.user) maybeShowMorningSummary();
  });

  function connectWs() {
    disconnectWs();
    if (!state.user) return;

    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/ws/panel`;
    const ws = new WebSocket(url);
    state.ws = ws;

    ws.onopen = () => {
      setWsBadge(true);
      updateSyncStatus({});
    };
    ws.onclose = () => {
      setWsBadge(false);
      if (state.user) setTimeout(connectWs, 3000);
    };
    ws.onerror = () => setWsBadge(false);
    ws.onmessage = (ev) => {
      try {
        handleEvent(JSON.parse(ev.data));
      } catch (e) {
        devWarn("WS parse error", e);
      }
    };
  }

  function disconnectWs() {
    if (state.ws) {
      state.ws.onclose = null;
      state.ws.close();
      state.ws = null;
    }
    setWsBadge(false);
  }

  function clearConversations() {
    state.conversations = [];
    state.activeId = null;
    state.messages = [];
    state._messagesSig = "";
    state.searchPool = null;
    mediaCache.clear();
    renderConversationList();
    emptyChat.classList.remove("hidden");
    activeChat.classList.add("hidden");
  }

  function prepareForNewDevice() {
    state.autoSyncRequested = false;
    state.syncInProgress = false;
    clearSyncWatchdog();
    clearConversations();
  }

  function handleEvent(event) {
    switch (event.type) {
      case "connected":
        break;
      case "conversations.cleared":
        prepareForNewDevice();
        break;
      case "message.in":
      case "message.out":
        if (event.conversation) upsertConversation(event.conversation);
        if (event.message) {
          const sameChat = event.conversation?.id === state.activeId;
          if (sameChat) {
            const key = event.message.id || `${event.message.body}|${event.message.created_at}`;
            const exists = state.messages.some(
              (m) => m.id === event.message.id || `${m.body}|${m.created_at}` === `${event.message.body}|${event.message.created_at}`
            );
            if (!exists) {
              state.messages.push(event.message);
              state._messagesSig = state.messages
                .map((m) => m.id || `${m.body}|${m.created_at}`)
                .join("\n");
              renderMessages();
            } else if (event.message.id) {
              const idx = state.messages.findIndex((m) => m.id === event.message.id);
              if (idx >= 0 && event.message.status && event.message.status !== state.messages[idx].status) {
                state.messages[idx] = event.message;
              renderMessages();
              }
            }
          }
        }
        break;
      case "message.updated":
        if (event.message && event.conversation?.id === state.activeId) {
          const idx = state.messages.findIndex((m) => m.id === event.message.id);
          if (idx >= 0) {
            state.messages[idx] = event.message;
            renderMessages();
          }
        }
        break;
      case "conversation.updated":
        if (event.conversation) {
          const prev = state.conversations.find((c) => c.id === event.conversation.id);
          const wasInterested = prev && getConversationInterest(prev) === "interested";
          const nowInterested = getConversationInterest(event.conversation) === "interested";
          upsertConversation(event.conversation);
          if (!wasInterested && nowInterested) {
            pulseInterestedTab();
          }
          upsertCachedConversation(event.conversation);
          renderOnboarding();
        }
        break;
      case "whatsapp.status":
        applyWaSession({
          status: event.status,
          qr_base64: event.qr_base64,
          pairing_code: event.pairing_code,
          link_error: event.link_error,
          phone_number: event.phone_number,
        });
        break;
      case "tenant.settings":
        if (state.tenant) {
          setBusinessName(event.business_name, event.business_name_is_placeholder);
          applyTenantAi(event);
        }
        if (event.whatsapp_status) {
          applyWaSession({
            status: event.whatsapp_status,
            qr_base64: null,
            phone_number: event.whatsapp_status === "connected" ? state.wa.phone_number : null,
          });
        }
        break;
      case "sync.started":
        if (!state.syncInProgress) showSyncingList();
        break;
      case "sync.progress":
        if (!state.syncInProgress) showSyncingList();
        fetchConversations()
          .then((rows) => {
            if (rows.length) {
              setConversations(rows);
              renderConversationList();
            }
          })
          .catch(() => {});
        break;
      case "sync.completed":
        clearSyncWatchdog();
        state.syncInProgress = false;
        if (event.status === "completed") {
          fetchConversations()
            .then((rows) => {
              setConversations(rows);
              renderConversationList();
              if (state.activeId) {
                return api(`/conversations/${state.activeId}/messages`).then((msgs) => {
                  state.messages = dedupeMessages(msgs);
                  renderMessages();
                });
              }
            })
            .catch(() => renderConversationList());
        } else if (event.status === "failed") {
          fetchConversations()
            .then((rows) => {
              setConversations(rows);
              renderConversationList();
            })
            .catch(() => renderConversationList());
        }
        break;
      case "contacts.enriched":
        fetchConversations()
          .then((rows) => {
            setConversations(rows);
            renderConversationList();
          })
          .catch(() => {});
        break;
      case "products.updated":
        if (state.panelMode === "inventory" && !document.activeElement?.closest?.("#products-list")) loadProducts();
        refreshReadinessSoon();
        break;
      case "orders.updated":
        if (!document.activeElement?.closest?.("#orders-panel .order-dispatch")) loadOrders();
        break;
      case "ai_questions.updated": {
        const typing = state.panelMode === "ai" && document.activeElement?.closest?.("#ai-questions-card");
        loadAiQuestions({ badgeOnly: state.panelMode !== "ai" || Boolean(typing) });
        break;
      }
      case "ai.error":
      case "ai.handoff": {
        const text = String(event.error || event.message || "").slice(0, 220);
        if (!text) break;
        showAiNotice(text, event.type === "ai.error");
        const hintEl = $("chat-ai-hint");
        if (hintEl && state.activeId && event.conversation_id === state.activeId) {
          hintEl.textContent = text;
          hintEl.classList.remove("hidden");
        }
        if (event.type === "ai.error") refreshAiStatus();
          if (state.activeId) {
            const conv = state.conversations.find((c) => c.id === state.activeId);
            if (conv) syncChatToggles(conv);
        }
        break;
      }
      default:
        break;
    }
  }

  function showLoginStep(step) {
    loginStepEmail?.classList.toggle("hidden", step !== "email");
    loginStepRegister?.classList.toggle("hidden", step !== "register");
    loginStepSent?.classList.toggle("hidden", step !== "sent");
    [loginError, $("login-error-register")].forEach((el) => {
      if (el) {
        el.textContent = "";
        el.classList.add("hidden");
      }
    });
  }

  function showMagicLinkSent(email, message, devLink) {
    $("login-sent-email").textContent = email;
    $("login-sent-message").textContent = message || "Te enviamos un enlace seguro a tu correo.";
    const devWrap = $("login-dev-link-wrap");
    const devAnchor = $("login-dev-link");
    if (devLink && devWrap && devAnchor) {
      devAnchor.href = devLink;
      devWrap.classList.remove("hidden");
    } else {
      devWrap?.classList.add("hidden");
    }
    showLoginStep("sent");
  }

  async function requestMagicLink({ email, business_name, owner_name, accept_legal, accept_marketing }) {
    const body = { email };
    if (business_name) body.business_name = business_name;
    if (owner_name) body.owner_name = owner_name;
    if (accept_legal) body.accept_legal = true;
    if (accept_marketing) body.accept_marketing = true;
    const res = await fetch(`${API}/auth/magic-link`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "No pudimos enviar el enlace");
    return data;
  }

  function setLoginError(el, message) {
    if (!el) return;
    el.textContent = message;
    el.classList.remove("hidden");
  }

  async function sendLoginMagicLink(withSignup = false) {
    const business_name = withSignup ? ($("register-business")?.value || "").trim() : "";
    const owner_name = withSignup ? ($("register-owner")?.value || "").trim() : "";
    if (withSignup && (!business_name || !owner_name)) {
      setLoginError($("login-error-register"), "Completa el nombre del negocio y tu nombre");
      return;
    }
    const accept_legal = Boolean($("register-accept-legal")?.checked);
    const accept_marketing = Boolean($("register-accept-marketing")?.checked);
    if (withSignup && !accept_legal) {
      setLoginError(
        $("login-error-register"),
        "Para crear la cuenta debes aceptar los Términos y Condiciones y la Política de Tratamiento de Datos Personales."
      );
      return;
    }
    const data = await requestMagicLink({
      email: loginEmail,
      ...(withSignup ? { business_name, owner_name, accept_legal, accept_marketing } : {}),
    });
    if (data.needs_signup) {
      if (withSignup && data.message) {
        setLoginError($("login-error-register"), data.message);
        return;
      }
      $("register-email-display").textContent = loginEmail;
      showLoginStep("register");
      $("register-business")?.focus();
      return;
    }
    if (data.sent) {
      showMagicLinkSent(loginEmail, data.message, data.dev_link);
    }
  }

  async function completeAuth(data) {
    state.token = null;
    try {
      localStorage.removeItem(LEGACY_STORAGE_KEY);
    } catch {
      /* ignore */
    }
    showPanel();
    await loadInitial();
  }

  async function loadAuthProviders() {
    const stack = $("login-oauth");
    const divider = $("login-oauth-divider");
    const googleBtn = $("oauth-google");
    const githubBtn = $("oauth-github");

    googleBtn?.classList.add("hidden");
    githubBtn?.classList.add("hidden");
    stack?.classList.add("hidden");
    divider?.classList.add("hidden");

    if (!(await pingBackend(4000))) {
      setBackendOfflineBanner(true);
      googleBtn?.classList.remove("hidden");
      stack?.classList.remove("hidden");
      divider?.classList.remove("hidden");
      bindOAuthLink(googleBtn);
      bindOAuthLink(githubBtn);
      return;
    }
    setBackendOfflineBanner(false);

    try {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 5000);
      const res = await fetch(`${API}/auth/providers`, { signal: ctrl.signal });
      clearTimeout(timer);
      if (!res.ok) {
        googleBtn?.classList.remove("hidden");
        stack?.classList.remove("hidden");
        divider?.classList.remove("hidden");
        return;
      }
      const data = await res.json();
      let visible = false;
      if (data.google) {
        googleBtn?.classList.remove("hidden");
        visible = true;
      }
      if (data.github) {
        githubBtn?.classList.remove("hidden");
        visible = true;
      }
      if (visible) {
        stack?.classList.remove("hidden");
        divider?.classList.remove("hidden");
      }
      bindOAuthLink(googleBtn);
      bindOAuthLink(githubBtn);
    } catch {
      setBackendOfflineBanner(true);
      googleBtn?.classList.remove("hidden");
      stack?.classList.remove("hidden");
      divider?.classList.remove("hidden");
      bindOAuthLink(googleBtn);
      bindOAuthLink(githubBtn);
    }
  }

  $("login-continue-btn")?.addEventListener("click", async () => {
    loginEmail = ($("login-email")?.value || "").trim().toLowerCase();
    if (!loginEmail) {
      setLoginError(loginError, "Ingresa tu correo");
      return;
    }
    if (!(await ensureBackendOnline())) {
      setLoginError(loginError, BACKEND_OFFLINE_MSG);
      return;
    }
    const btn = $("login-continue-btn");
    btn.disabled = true;
    try {
      await sendLoginMagicLink(false);
    } catch (err) {
      setLoginError(loginError, err.message);
    } finally {
      btn.disabled = false;
    }
  });

  $("register-back-btn")?.addEventListener("click", () => {
    $("register-business").value = "";
    $("register-owner").value = "";
    $("register-accept-legal").checked = false;
    $("register-accept-marketing").checked = false;
    showLoginStep("email");
  });

  $("login-sent-back-btn")?.addEventListener("click", () => {
    $("login-dev-link-wrap")?.classList.add("hidden");
    resetLoginForm();
  });

  $("register-submit-btn")?.addEventListener("click", async () => {
    const errEl = $("login-error-register");
    const btn = $("register-submit-btn");
    btn.disabled = true;
    try {
      await sendLoginMagicLink(true);
    } catch (err) {
      setLoginError(errEl, err.message);
    } finally {
      btn.disabled = false;
    }
  });

  loginForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!loginStepEmail?.classList.contains("hidden")) {
      $("login-continue-btn")?.click();
    }
  });

  $("logout-btn").addEventListener("click", logout);
  $("wa-connect-btn")?.addEventListener("click", (e) => {
    e.preventDefault();
    if (useOfficialConnect()) connectEmbeddedSignup();
    else connectWhatsApp();
  });
  $("wa-setup-btn")?.addEventListener("click", (e) => {
    e.preventDefault();
    if (useOfficialConnect()) connectEmbeddedSignup();
    else connectWhatsApp();
  });
  $("wa-setup-alt-btn")?.addEventListener("click", (e) => {
    e.preventDefault();
    if (useOfficialConnect()) return;
    connectWhatsApp(preferredWaMode() === "code" ? "qr" : "code");
  });
  $("wa-meta-template-btn")?.addEventListener("click", () => {
    $("meta-template-dialog")?.showModal();
  });
  $("mt-cancel")?.addEventListener("click", () => $("meta-template-dialog")?.close());
  $("meta-template-form")?.addEventListener("submit", submitMetaTemplate);
  $("wa-meta-connect-btn")?.addEventListener("click", (e) => {
    e.preventDefault();
    connectMetaOfficial();
  });
  $("wa-embedded-btn")?.addEventListener("click", (e) => {
    e.preventDefault();
    connectEmbeddedSignup();
  });
  $("wa-migrate-official-btn")?.addEventListener("click", (e) => {
    e.preventDefault();
    startOfficialMigration();
  });
  $("wa-migrate-menu-btn")?.addEventListener("click", (e) => {
    e.preventDefault();
    startOfficialMigration();
  });
  initEmbeddedSignup();
  $("qr-mode-switch").addEventListener("click", () => {
    connectWhatsApp(waLink.mode === "code" ? "qr" : "code");
  });
  $("pair-other-number").addEventListener("click", showPairForm);
  $("pair-code").addEventListener("click", copyPairCode);
  $("pair-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const phone = $("pair-phone").value.trim();
    if (phone.replace(/\D/g, "").length < 10) {
      showQrError("Escribe el número completo, ej. 300 123 4567");
      return;
    }
    requestPairCode(phone);
  });
  $("guide-btn")?.addEventListener("click", (e) => {
    e.preventDefault();
    startTour();
  });

  /* Instalada desde la pantalla de inicio, el panel abre sin las barras del navegador. */
  const INSTALL_HINT_KEY = "omitel_install_hint";
  let installPrompt = null;
  const isStandalone = () => window.matchMedia?.("(display-mode: standalone)").matches || navigator.standalone === true;
  const isIos = () => /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const isPhone = () => window.matchMedia?.("(max-width: 768px) and (pointer: coarse)").matches;

  function canOfferInstall() {
    return !isStandalone() && Boolean(installPrompt || (isIos() && isPhone()));
  }

  function syncInstallButton() {
    $("install-app-btn")?.classList.toggle("hidden", !canOfferInstall());
  }

  function closeInstallCard() {
    const card = $("install-card");
    if (!card) return;
    card.classList.remove("is-open");
    setTimeout(() => card.remove(), 260);
  }

  function showInstallCard({ steps = false } = {}) {
    if ($("install-card") || $("morning-card")) return;
    const text = steps
      ? "Toca el botón Compartir (el cuadrito con la flecha hacia arriba) y elige «Agregar a inicio». Luego abre Omitel desde ese ícono."
      : "Instálalo en tu celular y ábrelo desde su ícono: a pantalla completa, sin las barras del navegador.";
    const card = document.createElement("div");
    card.id = "install-card";
    card.className = "morning-card install-card";
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-label", "Instalar Omitel");
    card.innerHTML = `
      <button type="button" class="morning-card-close" aria-label="Cerrar">×</button>
      <img class="install-card-icon" src="/static/panel/icon-192.png" alt="" width="44" height="44" />
      <p class="morning-card-hello">Usa Omitel como app</p>
      <p class="morning-card-text">${escapeHtml(text)}</p>
      <div class="morning-card-actions">
        ${steps ? "" : '<button type="button" class="btn primary small" data-install>Instalar</button>'}
        <button type="button" class="btn ghost small" data-later>${steps ? "Entendido" : "Ahora no"}</button>
      </div>`;
    card.addEventListener("click", (e) => {
      if (e.target.closest("[data-install]")) {
        closeInstallCard();
        installApp();
      } else if (e.target.closest(".morning-card-close, [data-later]")) {
        closeInstallCard();
      }
    });
    document.body.appendChild(card);
    card.getBoundingClientRect();
    card.classList.add("is-open");
  }

  async function installApp() {
    if (installPrompt) {
      const prompt = installPrompt;
      installPrompt = null;
      prompt.prompt();
      await prompt.userChoice.catch(() => null);
      syncInstallButton();
      return;
    }
    showInstallCard({ steps: true });
  }

  function maybeOfferInstall() {
    if (!isPhone() || !canOfferInstall() || !state.user) return;
    try {
      if (localStorage.getItem(INSTALL_HINT_KEY)) return;
      localStorage.setItem(INSTALL_HINT_KEY, "1");
    } catch {
      return;
    }
    showInstallCard({ steps: !installPrompt });
  }

  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    installPrompt = e;
    syncInstallButton();
  });
  window.addEventListener("appinstalled", () => {
    installPrompt = null;
    syncInstallButton();
    closeInstallCard();
    toast("Listo: abre Omitel desde el ícono en tu pantalla de inicio.");
  });
  $("install-app-btn")?.addEventListener("click", (e) => {
    e.preventDefault();
    installApp();
  });
  syncThemeColor(document.documentElement.getAttribute("data-theme"));
  syncInstallButton();
  setTimeout(maybeOfferInstall, 6000);
  async function unlinkWhatsApp() {
    const okToUnlink = await askConfirm({
      title: "¿Desvincular WhatsApp?",
      text: "La IA deja de atender hasta que lo vuelvas a conectar. Los chats del panel se conservan.",
      confirmLabel: "Desvincular",
      danger: true,
    });
    if (!okToUnlink) return;
    const buttons = ["wa-disconnect-btn", "wa-unlink-ready-btn"].map((id) => $(id)).filter(Boolean);
    buttons.forEach((btn) => {
      btn.disabled = true;
      btn.dataset.prev = btn.textContent;
      btn.textContent = "Desvinculando…";
    });
    try {
      await api("/whatsapp/disconnect", { method: "POST" }, 45000);
      await refreshWaStatus();
    } catch (err) {
      await refreshWaStatus();
      if (state.wa.status === "disconnected") {
        return;
      }
      alert(err.message || "No se pudo desvincular. Intenta de nuevo.");
    } finally {
      buttons.forEach((btn) => {
        btn.disabled = false;
        btn.textContent = btn.dataset.prev || "Desvincular";
      });
    }
  }
  $("wa-disconnect-btn").addEventListener("click", () => unlinkWhatsApp());
  $("wa-unlink-ready-btn")?.addEventListener("click", () => unlinkWhatsApp());
  $("wa-reset-chats-btn").addEventListener("click", async () => {
    const okToReset = await askConfirm({
      title: "¿Empezar limpio?",
      text: "Se borran del panel los chats que se importaron de otro celular.",
      confirmLabel: "Borrar y empezar limpio",
      danger: true,
    });
    if (!okToReset) return;
    try {
      await api("/whatsapp/reset-binding", { method: "POST" }, 30000);
      prepareForNewDevice();
      await triggerAutoSync();
    } catch (err) {
      alert(err.message);
    }
  });
  $("qr-modal-close").addEventListener("click", hideQrModal);
  $("qr-modal-backdrop").addEventListener("click", hideQrModal);
  $("refresh-chats").addEventListener("click", async () => {
    const btn = $("refresh-chats");
    btn.disabled = true;
    try {
      const stats = await api("/whatsapp/enrich-contacts", { method: "POST" }, 120000);
      setConversations(await fetchConversations());
      renderConversationList();
      if (stats.names_fixed || stats.phones_fixed) {
        alert(stats.message || `Actualizados: ${stats.names_fixed} nombres`);
      }
    } catch (err) {
      setConversations(await fetchConversations());
      renderConversationList();
      if (!String(err.message).includes("409")) alert(err.message);
    } finally {
      btn.disabled = false;
    }
  });

  let debugReport = null;
  let debugSyncReport = null;
  let debugTab = "sync";

  function setDebugTab(tab) {
    debugTab = tab;
    $("debug-tab-sync").classList.toggle("active", tab === "sync");
    $("debug-tab-names").classList.toggle("active", tab === "names");
    $("debug-sync-panel").classList.toggle("hidden", tab !== "sync");
    $("debug-names-panel").classList.toggle("hidden", tab !== "names");
    $("debug-run-btn").classList.toggle("hidden", tab !== "names");
    $("debug-run-sync-btn").classList.toggle("hidden", tab !== "sync");
  }

  function showDebugModal() {
    $("debug-modal").classList.remove("hidden");
    setDebugTab(debugTab);
  }

  function hideDebugModal() {
    $("debug-modal").classList.add("hidden");
  }

  function renderDebugSummary(report) {
    const t = report.timing_ms || {};
    const api = report.evolution_api || {};
    const app = report.app_db || {};
    const sync = report.sync_queue || {};
    const cards = [
      { label: "Tiempo total", value: `${t.total ?? "—"} ms` },
      { label: "findChats API", value: `${t.find_chats_api ?? "—"} ms · ${api.find_chats_count ?? 0} chats` },
      { label: "findContacts API", value: `${t.find_contacts_api ?? "—"} ms · ${api.find_contacts_count ?? 0} contactos` },
      { label: "Evolution DB", value: `${t.evolution_db ?? "—"} ms` },
      { label: "Conversaciones app", value: `${app.total_conversations ?? 0} (${app.with_real_name ?? 0} con nombre)` },
      { label: "Sin nombre", value: `${app.placeholder_names ?? 0} chats` },
      { label: "Cola sync", value: sync.pending_jobs ? `${sync.pending_jobs} pendiente(s)` : "vacía" },
    ];
    $("debug-summary").innerHTML = cards.map((c) => (
      `<div class="debug-stat"><strong>${escapeHtml(String(c.value))}</strong><span>${escapeHtml(c.label)}</span></div>`
    )).join("");
    $("debug-summary").classList.remove("hidden");
  }

  function renderDebugSample(report) {
    const rows = report.sample_missing_names || [];
    if (!rows.length) {
      $("debug-sample").innerHTML = '<p class="muted small">No hay chats sin nombre en la muestra (o todos tienen nombre).</p>';
      $("debug-sample").classList.remove("hidden");
      return;
    }
    const head = `
      <table class="debug-table">
        <thead>
          <tr>
            <th>Teléfono</th>
            <th>Nombre guardado</th>
            <th>findChats</th>
            <th>findContacts</th>
            <th>Resuelto</th>
            <th>Motivo</th>
          </tr>
        </thead>
        <tbody>
    `;
    const body = rows.map((row) => `
      <tr>
        <td>${escapeHtml(row.contact_phone || "—")}</td>
        <td>${escapeHtml(row.contact_name || "—")}</td>
        <td>${row.in_find_chats ? escapeHtml(row.find_chats_push_name || "sí") : "no"}</td>
        <td>${row.in_find_contacts ? escapeHtml(row.find_contacts_push_name || "sí") : "no"}</td>
        <td>${escapeHtml(row.resolved_name_api || row.resolved_name_db || "—")}</td>
        <td class="reason">${escapeHtml(row.reason || "—")}</td>
      </tr>
    `).join("");
    $("debug-sample").innerHTML = `${head}${body}</tbody></table>`;
    $("debug-sample").classList.remove("hidden");
  }

  function renderSyncDebug(report) {
    const wh = report.webhook || {};
    const urls = report.urls || {};
    const msgs = report.messages || {};
    const cards = [
      { label: "Último webhook", value: wh.last_received_at || "nunca" },
      { label: "Cola webhook", value: `${wh.queue_depth ?? 0} pendiente(s)` },
      { label: "Worker webhook", value: wh.worker_alive ? "activo" : "inactivo" },
      { label: "URL Evolution", value: wh.evolution_config?.url || "—" },
      { label: "URL esperada", value: urls.webhook_expected || "—" },
      { label: "Msgs últimos 15 min", value: msgs.last_15_minutes ?? 0 },
      { label: "Último mensaje", value: msgs.last_message_preview || "—" },
    ];
    $("debug-sync-summary").innerHTML = cards.map((c) => (
      `<div class="debug-stat"><strong>${escapeHtml(String(c.value))}</strong><span>${escapeHtml(c.label)}</span></div>`
    )).join("");
    $("debug-sync-summary").classList.remove("hidden");

    const trace = wh.recent_trace || [];
    if (!trace.length) {
      $("debug-sync-trace").innerHTML = '<p class="muted small">Sin webhooks registrados aún. Escribe desde el celular y vuelve a ejecutar.</p>';
    } else {
      const rows = trace.map((row) => `
        <tr>
          <td>${escapeHtml(row.at || "")}</td>
          <td>${escapeHtml(row.event || "")}</td>
          <td>${escapeHtml(row.result || "")}</td>
          <td>${escapeHtml(row.message_id || "")}</td>
          <td class="reason">${escapeHtml(row.detail || "")}</td>
        </tr>`).join("");
      $("debug-sync-trace").innerHTML = `
        <table class="debug-table">
          <thead><tr><th>Hora</th><th>Evento</th><th>Resultado</th><th>Msg ID</th><th>Detalle</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>`;
    }
    $("debug-sync-trace").classList.remove("hidden");
  }

  async function runSyncDebug() {
    const runBtn = $("debug-run-sync-btn");
    runBtn.disabled = true;
    $("debug-sync-summary").classList.add("hidden");
    $("debug-sync-trace").classList.add("hidden");
    try {
      const report = await api("/whatsapp/debug/sync", {}, 20000);
      debugSyncReport = report;
      renderSyncDebug(report);
      $("debug-json").value = JSON.stringify(report, null, 2);
      if (report.hints?.length) {
        console.info("Sync hints:", report.hints);
      }
      if (report.errors?.length) {
        devWarn("Sync errors:", report.errors);
      }
    } catch (err) {
      $("debug-json").value = JSON.stringify({ error: err.message }, null, 2);
      alert(err.message);
    } finally {
      runBtn.disabled = false;
    }
  }

  async function runChatsDebug() {
    const runBtn = $("debug-run-btn");
    const copyBtn = $("debug-copy-btn");
    runBtn.disabled = true;
    copyBtn.disabled = true;
    $("debug-loading").classList.remove("hidden");
    $("debug-summary").classList.add("hidden");
    $("debug-sample").classList.add("hidden");
    $("debug-json").value = "";
    try {
      const report = await api("/whatsapp/debug/chats?sample_limit=25", {}, 120000);
      debugReport = report;
      renderDebugSummary(report);
      renderDebugSample(report);
      $("debug-json").value = JSON.stringify(report, null, 2);
      if (report.errors && report.errors.length) {
        alert(`Diagnóstico con advertencias:\n${report.errors.join("\n")}`);
      }
    } catch (err) {
      $("debug-json").value = JSON.stringify({ error: err.message }, null, 2);
      alert(err.message);
    } finally {
      $("debug-loading").classList.add("hidden");
      runBtn.disabled = false;
      copyBtn.disabled = false;
    }
  }

  $("debug-chats").addEventListener("click", () => {
    showDebugModal();
    if (!debugSyncReport) runSyncDebug();
  });
  $("debug-tab-sync").addEventListener("click", () => setDebugTab("sync"));
  $("debug-tab-names").addEventListener("click", () => setDebugTab("names"));
  $("debug-run-sync-btn").addEventListener("click", runSyncDebug);
  $("debug-modal-close").addEventListener("click", hideDebugModal);
  $("debug-modal-backdrop").addEventListener("click", hideDebugModal);
  $("debug-close-btn").addEventListener("click", hideDebugModal);
  $("debug-run-btn").addEventListener("click", runChatsDebug);
  $("debug-copy-btn").addEventListener("click", async () => {
    const text = $("debug-json").value
      || (debugTab === "sync" && debugSyncReport ? JSON.stringify(debugSyncReport, null, 2) : "")
      || (debugReport ? JSON.stringify(debugReport, null, 2) : "");
    if (!text) {
      alert("Ejecuta el diagnóstico primero.");
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      $("debug-copy-btn").textContent = "¡Copiado!";
      setTimeout(() => { $("debug-copy-btn").textContent = "Copiar reporte"; }, 2000);
    } catch {
      $("debug-json").focus();
      $("debug-json").select();
      alert("Selecciona el JSON y cópialo manualmente (Cmd+C).");
    }
  });

  async function switchChatTab(tab) {
    setChatListTab(tab);
    state.activeId = null;
    emptyChat.classList.remove("hidden");
    activeChat.classList.add("hidden");
    let stopSkel = () => {};
    if (state.convCache) {
      setConversations(tab === "all" ? state.convCache : state.convCache.filter((c) => matchesInterestTab(c, tab)));
      renderConversationList();
    } else {
      stopSkel = showSkeleton(conversationList, "chats", 7, 0);
    }
    try {
      const rows = await fetchConversations();
      stopSkel();
      if (state.chatListTab !== tab) return;
      setConversations(rows);
      renderConversationList();
    } catch (err) {
      stopSkel();
      conversationList.innerHTML = `<li class="conversation-item"><span class="error">${escapeHtml(err.message)}</span></li>`;
    }
  }

  $("tab-chats-interested").addEventListener("click", () => switchChatTab("interested"));
  $("tab-chats-paid")?.addEventListener("click", () => switchChatTab("paid"));
  $("tab-chats-not-interested").addEventListener("click", () => switchChatTab("not_interested"));
  $("tab-chats-all").addEventListener("click", () => switchChatTab("all"));

  function closeActiveChat() {
    if (!state.activeId) return;
    $("chat-more-btn").closest(".chat-header").classList.remove("is-sheet-open");
    cancelVoiceNote();
    if (pendingImage) clearPendingImage();
    cacheMessages(state.activeId, state.messages);
    state.activeId = null;
    state.messages = [];
    state._messagesSig = "";
    emptyChat.classList.remove("hidden");
    activeChat.classList.add("hidden");
    renderConversationList();
    renderQuickShortcuts();
    renderStatusStrip();
    if (isPhoneLayout()) animateIn(document.querySelector(".sidebar"), { x: -24, opacity: 0.5, duration: 280, easing: EASE_DRAWER });
  }

  $("chat-back-btn").addEventListener("click", () => {
    if (history.state?.omitelChat) history.back();
    else closeActiveChat();
  });

  const chatSheet = { header: $("chat-more-btn").closest(".chat-header"), popping: false };
  const chatSheetOpen = () => chatSheet.header.classList.contains("is-sheet-open");
  function openChatSheet() {
    chatSheet.header.classList.add("is-sheet-open");
    $("chat-more-btn").setAttribute("aria-expanded", "true");
    if (!history.state?.omitelSheet) history.pushState({ ...(history.state || {}), omitelSheet: true }, "");
  }
  function closeChatSheet(fromHistory = false) {
    if (!chatSheetOpen()) return;
    chatSheet.header.classList.remove("is-sheet-open");
    $("chat-more-btn").setAttribute("aria-expanded", "false");
    if (!fromHistory && history.state?.omitelSheet) {
      chatSheet.popping = true;
      history.back();
    }
  }
  $("chat-more-btn").addEventListener("click", () => (chatSheetOpen() ? closeChatSheet() : openChatSheet()));
  $("chat-sheet-backdrop").addEventListener("click", () => closeChatSheet());
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && chatSheetOpen()) closeChatSheet();
  });

  window.addEventListener("popstate", () => {
    if (chatSheet.popping) {
      chatSheet.popping = false;
      return;
    }
    if (chatSheetOpen()) {
      closeChatSheet(true);
      return;
    }
    if (lightbox.popping) {
      lightbox.popping = false;
      return;
    }
    if (lightbox.el?.classList.contains("is-open")) {
      closeLightbox(true);
      return;
    }
    if (!history.state?.omitelChat) closeActiveChat();
  });

  const topbar = document.querySelector(".topbar");
  function setTopbarMenu(open) {
    topbar.classList.toggle("menu-open", open);
    $("topbar-menu-btn").setAttribute("aria-expanded", String(open));
  }
  $("topbar-menu-btn").addEventListener("click", () => setTopbarMenu(!topbar.classList.contains("menu-open")));
  topbar.addEventListener("click", (e) => {
    if (e.target.closest(".topbar-right button, .topbar-right a, .topbar-wa-actions button, .topbar-wa-actions a")) {
      setTopbarMenu(false);
    }
  });
  document.addEventListener("click", (e) => {
    if (topbar.classList.contains("menu-open") && !topbar.contains(e.target)) setTopbarMenu(false);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && topbar.classList.contains("menu-open")) setTopbarMenu(false);
  });

  $("mode-chats").addEventListener("click", () => switchPanelMode("chats"));
  $("mode-appointments").addEventListener("click", () => switchPanelMode("appointments"));
  $("calendar-plan-btn")?.addEventListener("click", () => {
    location.href = siteUrl("/mi-plan");
  });
  $("mode-inventory").addEventListener("click", () => switchPanelMode("inventory"));
  $("mode-orders").addEventListener("click", () => switchPanelMode("orders"));
  $("mode-quotes").addEventListener("click", () => switchPanelMode("quotes"));
  $("orders-panel").addEventListener("click", onOrdersClick);
  $("quote-add-line").addEventListener("click", () => {
    $("quote-lines").insertAdjacentHTML("beforeend", quoteLineHtml());
    refreshQuoteTotal();
  });
  $("quote-form").addEventListener("input", refreshQuoteTotal);
  $("quote-form").addEventListener("change", (e) => {
    const select = e.target.closest(".quote-line-product");
    if (select && select.value) {
      const product = (state.products || []).find((p) => p.id === select.value);
      const row = select.closest(".quote-line");
      if (product && row) {
        row.querySelector(".quote-line-name-input").value = product.name;
        row.querySelector(".quote-line-price").value = product.price_cop || 0;
      }
    }
    refreshQuoteTotal();
  });
  $("quote-lines").addEventListener("click", (e) => {
    const stock = e.target.closest(".quote-line-from-stock");
    if (stock) {
      const select = stock.closest(".quote-line")?.querySelector(".quote-line-product");
      stock.classList.add("hidden");
      select?.classList.remove("hidden");
      select?.focus();
      return;
    }
    const btn = e.target.closest(".quote-line-remove");
    if (!btn) return;
    if ($("quote-lines").children.length === 1) return;
    btn.closest(".quote-line").remove();
    refreshQuoteTotal();
  });
  async function saveQuoteDraft() {
    const payload = quotePayload();
    const saved = state.quoteDraft
      ? await api(`/sales-documents/${state.quoteDraft.id}`, { method: "PATCH", body: JSON.stringify(payload) })
      : await api("/sales-documents", { method: "POST", body: JSON.stringify(payload) });
    state.quoteDraft = saved;
    state.salesDocs = state.salesDocs || { documents: [] };
    state.salesDocs.documents = [saved, ...(state.salesDocs.documents || []).filter((doc) => doc.id !== saved.id)];
    return saved;
  }
  $("quote-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const status = $("quote-form-status");
    status.textContent = "Guardando…";
    try {
      const saved = await saveQuoteDraft();
      await loadQuotesPanel();
      openSplitPane($("quotes-panel"), "nueva", { animate: false });
      status.textContent = `Cotización ${saved.number} lista. Ya la puedes mandar.`;
      renderQuotePreview();
    } catch (err) {
      status.textContent = err.message || "No se pudo guardar.";
    }
  });
  $("quote-new-btn").addEventListener("click", () => resetQuoteForm());
  $("quote-open-pdf").addEventListener("click", async () => {
    if (!state.quoteDraft) return;
    try {
      await openSalesPdf(state.quoteDraft.id);
    } catch (err) {
      $("quote-form-status").textContent = err.message || "No se pudo abrir el PDF.";
    }
  });
  $("quote-send").addEventListener("click", async () => {
    const status = $("quote-form-status");
    const chat = $("quote-chat").value;
    if (!chat) {
      status.textContent = "Elige el chat al que se la mandas.";
      return;
    }
    const btn = $("quote-send");
    btn.disabled = true;
    status.textContent = "Enviando…";
    try {
      const saved = await saveQuoteDraft();
      const sent = await api(`/sales-documents/${saved.id}/send`, {
        method: "POST",
        body: JSON.stringify({ conversation_id: chat }),
      }, 30000);
      state.quoteDraft = sent;
      await loadQuotesPanel();
      openSplitPane($("quotes-panel"), "nueva", { animate: false });
      status.textContent = "Enviada por WhatsApp.";
      renderQuotePreview();
    } catch (err) {
      status.textContent = err.message || "No se pudo enviar.";
    } finally {
      btn.disabled = false;
    }
  });
  $("quote-assist-btn")?.addEventListener("click", async () => {
    const status = $("quote-assist-status");
    const text = $("quote-assist-text")?.value.trim() || "";
    if (!text) {
      status.textContent = "Escribe qué hay que cotizar.";
      return;
    }
    status.textContent = "Armando la cotización…";
    try {
      const draft = await api("/sales-documents/assist", {
        method: "POST",
        body: JSON.stringify({ text }),
      }, 30000);
      if (draft.client_name) {
        $("quote-client").value = draft.client_name;
        const nameField = document.querySelector('#quote-form [data-quote-field="nombre"], #quote-form [data-quote-field="razon_social"]');
        if (nameField && !nameField.value) nameField.value = draft.client_name;
      }
      if (draft.notes) $("quote-notes").value = draft.notes;
      $("quote-lines").innerHTML = (draft.items || []).map((line) => quoteLineHtml(line)).join("") || quoteLineHtml();
      refreshQuoteTotal();
      status.textContent = "Lista para revisar. El PDF está al lado.";
    } catch (err) {
      status.textContent = err.message || "No se pudo armar.";
    }
  });
  $("quote-logo-file")?.addEventListener("change", async () => {
    const input = $("quote-logo-file");
    const file = input.files && input.files[0];
    if (!file) return;
    const status = $("quote-identity-status");
    status.textContent = "Subiendo el logo…";
    try {
      const body = new FormData();
      body.append("file", file);
      const saved = await api("/sales-documents/logo", { method: "POST", body }, 30000);
      if (state.salesDocs) state.salesDocs.business = saved;
      state.quoteLogoStamp = String(Date.now());
      renderQuoteLogo(saved);
      renderQuotePreview();
      status.textContent = "Logo guardado. Sale en el PDF.";
    } catch (err) {
      status.textContent = err.message || "No se pudo subir el logo.";
    } finally {
      input.value = "";
    }
  });
  $("quote-logo-remove")?.addEventListener("click", async () => {
    const status = $("quote-identity-status");
    try {
      const saved = await api("/sales-documents/logo", { method: "DELETE" });
      if (state.salesDocs) state.salesDocs.business = saved;
      renderQuoteLogo(saved);
      renderQuotePreview();
      status.textContent = "Logo quitado.";
    } catch (err) {
      status.textContent = err.message || "No se pudo quitar el logo.";
    }
  });
  ["quote-brand-name", "quote-tagline", "quote-nit", "quote-biz-phone", "quote-address"].forEach((id) => {
    $(id)?.addEventListener("input", renderQuotePreview);
  });
  document.querySelectorAll('input[name="quote-model"]').forEach((input) => {
    input.addEventListener("change", renderQuotePreview);
  });
  $("quote-identity-save").addEventListener("click", async () => {
    const status = $("quote-identity-status");
    status.textContent = "Guardando…";
    try {
      const saved = await api("/sales-documents/identity", {
        method: "PUT",
        body: JSON.stringify({
          name: $("quote-brand-name").value.trim(),
          tagline: $("quote-tagline").value.trim(),
          nit: $("quote-nit").value.trim(),
          phone: $("quote-biz-phone").value.trim(),
          address: $("quote-address").value.trim(),
        }),
      });
      if (state.salesDocs) state.salesDocs.business = saved;
      status.textContent = "Datos guardados. Salen en el PDF.";
      renderQuotePreview();
    } catch (err) {
      status.textContent = err.message || "No se pudieron guardar.";
    }
  });
  $("quote-table-picks")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-quote-pick]");
    if (!btn) return;
    const line = selectedQuoteProfile()?.price_lines?.[Number(btn.dataset.quotePick)];
    if (!line) return;
    const rows = [...document.querySelectorAll("#quote-lines .quote-line")];
    const empty = rows.find((row) => !row.querySelector(".quote-line-name-input").value.trim());
    const target = empty || null;
    if (!target) $("quote-lines").insertAdjacentHTML("beforeend", quoteLineHtml());
    const row = target || $("quote-lines").lastElementChild;
    row.querySelector(".quote-line-name-input").value = line.name;
    row.querySelector(".quote-line-price").value = String(line.unit_price_cop || 0);
    refreshQuoteTotal();
  });
  $("quote-profile-pick")?.addEventListener("change", (e) => {
    const input = e.target.closest('input[name="quote-profile"]');
    if (!input) return;
    const profile = quoteProfiles().find((item) => item.id === input.value);
    state.quoteAttachments = [];
    applyQuoteProfile(profile, { resetLines: true });
  });
  $("quote-chat-toggle")?.addEventListener("click", () => {
    state.quoteChatOpen = true;
    placeQuoteChat(true, true);
    $("quote-chat")?.focus();
  });
  $("quote-chat")?.addEventListener("change", () => {
    state.quoteAttachments = (state.quoteAttachments || []).filter((file) => !file.message_id);
    loadQuoteMaterials();
  });
  $("quote-chat-files")?.addEventListener("change", (e) => {
    const box = e.target.closest("[data-quote-chat-file]");
    if (!box) return;
    const file = (state.quoteMaterials?.files || []).find((item) => item.message_id === box.dataset.quoteChatFile);
    if (!file) return;
    state.quoteAttachments = state.quoteAttachments || [];
    if (box.checked) {
      if (!state.quoteAttachments.some((item) => item.message_id === file.message_id)) {
        state.quoteAttachments.push({ message_id: file.message_id, label: file.label, filename: file.caption || file.label });
      }
    } else {
      state.quoteAttachments = state.quoteAttachments.filter((item) => item.message_id !== file.message_id);
    }
    renderQuoteFiles();
    renderQuotePreview();
  });
  $("quote-saved-files")?.addEventListener("input", (e) => {
    const input = e.target.closest("[data-quote-file-label]");
    if (!input) return;
    const file = state.quoteAttachments?.[Number(input.dataset.quoteFileLabel)];
    if (file) file.label = input.value.trim();
    renderQuoteDocNeed();
    renderQuotePreview();
  });
  $("quote-saved-files")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-quote-file-remove]");
    if (!btn) return;
    state.quoteAttachments.splice(Number(btn.dataset.quoteFileRemove), 1);
    renderQuoteFiles();
    renderQuotePreview();
  });
  $("quote-file-input")?.addEventListener("change", async () => {
    const input = $("quote-file-input");
    const file = input.files && input.files[0];
    if (!file) return;
    const status = $("quote-file-status");
    status.textContent = "Guardando el archivo…";
    try {
      const body = new FormData();
      body.append("file", file);
      const saved = await api("/sales-documents/files", { method: "POST", body }, 30000);
      const profile = selectedQuoteProfile();
      const missing = (profile?.fields || []).find((field) => field.kind === "document" && field.required && !(state.quoteAttachments || []).some((item) => item.label.toLowerCase() === field.label.toLowerCase()));
      state.quoteAttachments = state.quoteAttachments || [];
      state.quoteAttachments.push({
        file_id: saved.file_id,
        label: missing?.label || file.name.replace(/\.[^.]+$/, ""),
        filename: saved.filename,
      });
      renderQuoteFiles();
      renderQuotePreview();
      status.textContent = "Archivo listo. Queda guardado con la cotización.";
    } catch (err) {
      status.textContent = err.message || "No se pudo subir.";
    } finally {
      input.value = "";
    }
  });
  $("quote-profile-list")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-quote-profile-edit]");
    if (!btn) return;
    fillProfileForm(quoteProfiles().find((profile) => profile.id === btn.dataset.quoteProfileEdit));
  });
  $("quote-profile-fields")?.addEventListener("click", (e) => {
    const chip = e.target.closest(".quote-ask-chip");
    if (!chip) return;
    chip.classList.toggle("is-on");
  });
  $("quote-profile-add-field")?.addEventListener("click", () => {
    const input = $("quote-ask-extra");
    const label = input?.value.trim();
    if (!label) return;
    let key = label.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 40) || "dato";
    if (!/^[a-z]/.test(key)) key = `dato_${key}`.slice(0, 40);
    if ([...document.querySelectorAll("#quote-profile-fields .quote-ask-chip")].some((chip) => chip.dataset.askKey === key)) {
      input.value = "";
      return;
    }
    $("quote-profile-fields").insertAdjacentHTML("beforeend", askChipHtml({ key, label, kind: "text", required: false }, true));
    input.value = "";
  });
  $("quote-profile-add-price")?.addEventListener("click", () => {
    $("quote-profile-table").insertAdjacentHTML("beforeend", profilePriceHtml());
  });
  $("quote-profile-table")?.addEventListener("click", (e) => {
    const btn = e.target.closest(".quote-profile-price-remove");
    if (!btn) return;
    if ($("quote-profile-table").children.length === 1) return;
    btn.closest(".quote-profile-price").remove();
  });
  $("quote-profile-new")?.addEventListener("click", () => showMakerHome());
  $("quote-start-inventory")?.addEventListener("click", () => {
    const existing = quoteProfiles().find((profile) => profile.pricing === "inventory" && !(profile.fields || []).some((field) => field.kind === "document"));
    fillProfileForm(existing || { name: "Precio de lista", pricing: "inventory", use_chat: true, fields: [{ key: "nombre", label: "Nombre del cliente", kind: "text", required: true }] });
  });
  $("quote-start-company")?.addEventListener("click", () => {
    const existing = quoteProfiles().find((profile) => (profile.fields || []).some((field) => field.kind === "document"));
    fillProfileForm(existing || {
      name: "Persona jurídica",
      pricing: "inventory",
      use_chat: true,
      notes: "Esta propuesta queda sujeta a la documentación de la empresa.",
      fields: [
        { key: "razon_social", label: "Razón social", kind: "text", required: true },
        { key: "nit", label: "NIT", kind: "text", required: true },
        { key: "rut", label: "RUT", kind: "document", required: true },
        { key: "camara", label: "Cámara de comercio", kind: "document", required: true },
      ],
    });
  });
  $("quote-photo-input")?.addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    readQuotePhoto(file);
  });
  ["dragenter", "dragover"].forEach((name) => {
    $("quote-drop")?.addEventListener(name, (e) => {
      e.preventDefault();
      $("quote-drop").classList.add("is-over");
    });
  });
  ["dragleave", "drop"].forEach((name) => {
    $("quote-drop")?.addEventListener(name, (e) => {
      e.preventDefault();
      $("quote-drop").classList.remove("is-over");
    });
  });
  $("quote-drop")?.addEventListener("drop", (e) => {
    readQuotePhoto(e.dataTransfer?.files?.[0]);
  });
  $("quote-profile-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const status = $("quote-profile-status");
    status.textContent = "Guardando…";
    try {
      const id = $("quote-profile-id").value;
      const saved = await api(id ? `/sales-documents/profiles/${id}` : "/sales-documents/profiles", {
        method: id ? "PUT" : "POST",
        body: JSON.stringify(readProfileForm()),
      });
      await loadQuotesPanel();
      showMakerHome();
      $("quote-photo-status").textContent = "Cotizador guardado.";
    } catch (err) {
      status.textContent = err.message || "No se pudo guardar.";
    }
  });
  $("quote-profile-delete")?.addEventListener("click", async () => {
    const id = $("quote-profile-id").value;
    if (!id) return;
    const status = $("quote-profile-status");
    try {
      await api(`/sales-documents/profiles/${id}`, { method: "DELETE" });
      state.quoteProfileId = "";
      await loadQuotesPanel();
      showMakerHome();
      $("quote-photo-status").textContent = "Cotizador borrado.";
    } catch (err) {
      status.textContent = err.message || "No se pudo borrar.";
    }
  });
  $("quotes-panel").addEventListener("click", async (e) => {
    const pdf = e.target.closest("[data-doc-pdf]");
    const send = e.target.closest("[data-doc-send]");
    const remove = e.target.closest("[data-doc-delete]");
    if (remove) {
      $("quotes-status").textContent = "";
      try {
        await api(`/sales-documents/${remove.dataset.docDelete}`, { method: "DELETE" });
        if (state.quoteDraft?.id === remove.dataset.docDelete) resetQuoteForm();
        await loadQuotesPanel();
        $("quotes-status").textContent = "Cotización borrada.";
      } catch (err) {
        $("quotes-status").textContent = err.message || "No se pudo borrar.";
      }
      return;
    }
    if (!pdf && !send) return;
    const id = (pdf || send).dataset.docPdf || send.dataset.docSend;
    $("quotes-status").textContent = "";
    try {
      if (pdf) {
        await openSalesPdf(id);
        return;
      }
      const chat = $("quotes-panel").querySelector(`[data-doc-chat="${id}"]`)?.value;
      if (!chat) {
        $("quotes-status").textContent = "Elige el chat al que se la mandas.";
        return;
      }
      send.disabled = true;
      await api(`/sales-documents/${id}/send`, { method: "POST", body: JSON.stringify({ conversation_id: chat }) }, 30000);
      $("quotes-status").textContent = "Enviada por WhatsApp.";
      await loadQuotesPanel();
    } catch (err) {
      $("quotes-status").textContent = err.message || "No se pudo enviar.";
    } finally {
      if (send) send.disabled = false;
    }
  });
  $("mode-ai").addEventListener("click", () => switchPanelMode("ai"));
  $("agenda-google-btn")?.addEventListener("click", () => showCalendarModal());
  $("calendar-modal-close")?.addEventListener("click", hideCalendarModal);
  $("calendar-modal-backdrop")?.addEventListener("click", hideCalendarModal);
  $("calendar-connect-btn")?.addEventListener("click", () => connectAppointmentCalendar());
  $("calendar-disconnect-btn")?.addEventListener("click", () => disconnectAppointmentCalendar());
  $("calendar-meet")?.addEventListener("change", () => saveAppointmentCalendarMeet());
  $("schedule-save-btn")?.addEventListener("click", () => saveAppointmentSchedule());
  $("schedule-ai-booking")?.addEventListener("change", () => saveAppointmentSchedule());
  $("appointments-prev-day")?.addEventListener("click", () => {
    loadAppointmentsDay(shiftDateISO(state.appointmentsDate, -1));
  });
  $("appointments-next-day")?.addEventListener("click", () => {
    loadAppointmentsDay(shiftDateISO(state.appointmentsDate, 1));
  });
  $("appointments-today-btn")?.addEventListener("click", () => {
    loadAppointmentsDay(formatDateISO(new Date()));
  });
  $("appointments-slot-list")?.addEventListener("click", (event) => {
    if (event.target.closest("[data-appointments-retry]")) loadAppointmentsAgenda();
  });
  $("appointments-add-btn")?.addEventListener("click", () => openAppointmentModal());
  $("appointments-scope")?.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-scope]");
    if (!btn) return;
    state.appointmentsScope = btn.getAttribute("data-scope") || "day";
    loadAppointmentsAgenda();
  });
  $("appointment-form")?.addEventListener("submit", submitAppointmentForm);
  $("appointment-delete-btn")?.addEventListener("click", () => deleteCurrentAppointment());
  $("appointment-open-chat-btn")?.addEventListener("click", () => openAppointmentChat());
  $("appointment-modal-close")?.addEventListener("click", hideAppointmentModal);
  $("appointment-modal-backdrop")?.addEventListener("click", hideAppointmentModal);
  $("staff-add-btn")?.addEventListener("click", () => openStaffModal());
  $("staff-form")?.addEventListener("submit", submitStaffForm);
  $("staff-delete-btn")?.addEventListener("click", () => deleteCurrentStaff());
  $("staff-modal-close")?.addEventListener("click", hideStaffModal);
  $("staff-cancel-btn")?.addEventListener("click", hideStaffModal);
  $("staff-days")?.addEventListener("change", updateStaffDaysSummary);
  $("staff-active")?.addEventListener("change", updateStaffActiveHint);
  document.querySelectorAll('input[name="staff-hours-mode"]').forEach((r) => {
    r.addEventListener("change", () => setStaffHoursMode(r.value));
  });
  $("staff-modal-backdrop")?.addEventListener("click", hideStaffModal);
  $("biz-save-btn").addEventListener("click", () => saveAiSetup());
  ["appointments-panel", "orders-panel", "quotes-panel"].forEach((id) => {
    $(id).addEventListener("click", (e) => {
      const open = e.target.closest("[data-ai-open]");
      if (open) {
        if (id === "orders-panel") ordersAutoPane = false;
        return openSplitPane($(id), open.dataset.aiOpen);
      }
      if (e.target.closest(".ai-pane-back")) {
        if (id === "quotes-panel" && $(id).dataset.pane === "nueva" && !isPhoneLayout()) {
          $(id).dataset.pane = "";
          $(id).querySelectorAll(".ai-pane").forEach((pane) => pane.classList.remove("active"));
          $(id).querySelectorAll(".ai-row").forEach((row) => row.classList.remove("active"));
          return;
        }
        $(id).classList.remove("is-open");
      }
    });
  });
  $("ai-setup-panel").addEventListener("input", (e) => {
    if (!e.target.id?.startsWith("biz-")) return;
    if (e.target.matches("textarea")) fitBizTextareas();
    setBizSaveStatus("Guardando…");
    scheduleBizAutosave();
  });
  $("ai-setup-panel").addEventListener("focusout", (e) => {
    if (e.target.id?.startsWith("biz-")) flushBizAutosave();
  });
  window.addEventListener("beforeunload", flushBizAutosave);

  const TYPING_INPUT = 'textarea, [contenteditable="true"], input:not([type=checkbox], [type=radio], [type=button], [type=submit], [type=file], [type=range], [type=color])';
  const phoneLayout = window.matchMedia(PHONE_LAYOUT);
  phoneLayout.addEventListener("change", () => {
    if (!phoneLayout.matches || !state.activeId || state.panelMode !== "chats") return;
    if (!history.state?.omitelChat) history.pushState({ omitelChat: true }, "");
  });
  let keyboardTimer = null;
  document.addEventListener("focusin", (e) => {
    if (!phoneLayout.matches || !e.target.matches?.(TYPING_INPUT)) return;
    clearTimeout(keyboardTimer);
    document.body.classList.add("keyboard-open");
  });
  document.addEventListener("focusout", () => {
    clearTimeout(keyboardTimer);
    keyboardTimer = setTimeout(() => {
      if (!document.activeElement?.matches?.(TYPING_INPUT)) document.body.classList.remove("keyboard-open");
    }, 150);
  });
  $("ai-setup-panel").addEventListener("click", (e) => {
    const row = e.target.closest("[data-ai-open]");
    if (row) return openAiPane(row.dataset.aiOpen);
    if (e.target.closest(".ai-pane-back")) {
      flushBizAutosave();
      return closeAiPane();
    }
    if (e.target.closest(".ai-pane-save")) return saveAiSetup();
    if (e.target.closest("[data-go-inventory]")) switchPanelMode("inventory");
  });
  $("ai-ready-list").addEventListener("click", (e) => {
    if (e.target.closest(".ai-ready-import")) {
      if (state.canManageGlobal) importCatalogFromReadiness();
      return;
    }
    const btn = e.target.closest(".ai-ready-go");
    if (btn) goToReadinessField(btn.dataset.field);
  });
  $("ai-tips-list").addEventListener("click", (e) => {
    const btn = e.target.closest(".ai-tip-go");
    if (btn) onSalesTip(btn.dataset.action, btn);
  });
  $("try-ai-form").addEventListener("submit", (e) => {
    e.preventDefault();
    sendTryAi($("try-ai-input").value);
  });
  $("try-ai-input")?.addEventListener("input", syncTryAiComposer);
  $("try-ai-card").addEventListener("click", (e) => {
    const chip = e.target.closest(".try-ai-chip");
    if (chip) sendTryAi(chip.textContent);
  });
  $("try-ai-reset").addEventListener("click", () => {
    tryAi.turns.forEach((t) => t.media?.url && URL.revokeObjectURL(t.media.url));
    tryAi.turns = [];
    clearTryAiFile();
    $("try-ai-status").textContent = "";
    renderTryAi();
  });
  $("try-ai-attach")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const menu = $("try-ai-attach-menu");
    const open = menu.classList.toggle("hidden") === false;
    $("try-ai-attach").setAttribute("aria-expanded", open ? "true" : "false");
  });
  $("try-ai-attach-menu")?.addEventListener("click", (e) => {
    const option = e.target.closest("[data-try-attach]");
    if (!option) return;
    $("try-ai-attach-menu").classList.add("hidden");
    $("try-ai-attach").setAttribute("aria-expanded", "false");
    const kind = option.dataset.tryAttach;
    if (kind === "document") $("try-ai-file").click();
    else if (kind === "camera") $("try-ai-camera-input").click();
    else $("try-ai-gallery").click();
  });
  $("try-ai-camera")?.addEventListener("click", () => $("try-ai-camera-input").click());
  ["try-ai-gallery", "try-ai-camera-input", "try-ai-file"].forEach((id) => {
    $(id)?.addEventListener("change", () => {
      const file = $(id).files?.[0];
      if (file) setTryAiFile(file);
    });
  });
  $("try-ai-attachment-remove")?.addEventListener("click", () => clearTryAiFile());
  $("try-ai-mic")?.addEventListener("click", () => startTryAiVoice());
  $("try-ai-voice-cancel")?.addEventListener("click", () => stopTryAiVoice(false));
  $("try-ai-voice-send")?.addEventListener("click", () => stopTryAiVoice(true));
  document.addEventListener("click", (e) => {
    if (!e.target.closest("#try-ai-form")) $("try-ai-attach-menu")?.classList.add("hidden");
  });
  document.addEventListener("paste", (e) => {
    const pane = document.querySelector('[data-ai-pane="probar"]');
    if (!pane || !pane.classList.contains("active") || tryAi.busy) return;
    const file = [...(e.clipboardData?.files || [])][0];
    if (!file) return;
    e.preventDefault();
    setTryAiFile(file);
  });
  $("try-ai-form")?.addEventListener("dragover", (e) => {
    e.preventDefault();
    $("try-ai-form").classList.add("dragging");
  });
  $("try-ai-form")?.addEventListener("dragleave", () => $("try-ai-form").classList.remove("dragging"));
  $("try-ai-form")?.addEventListener("drop", (e) => {
    e.preventDefault();
    $("try-ai-form").classList.remove("dragging");
    const file = e.dataTransfer?.files?.[0];
    if (file) setTryAiFile(file);
  });
  $("owner-coach-send")?.addEventListener("click", () => sendOwnerCoach());
  $("owner-coach-apply")?.addEventListener("click", () => applyOwnerCoach());
  $("owner-coach-undo")?.addEventListener("click", () => undoOwnerCoach());
  $("owner-coach-try")?.addEventListener("click", () => {
    $("owner-coach-try").classList.add("hidden");
    openAiPane("probar");
    $("try-ai-input")?.focus();
  });
  $("owner-coach-go")?.addEventListener("click", () => {
    if (ownerCoach.next === "plan") {
      location.href = siteUrl("/mi-plan");
      return;
    }
    if (ownerCoach.next !== "whatsapp") return;
    switchPanelMode("chats");
    ($("wa-setup")?.getClientRects().length ? $("wa-setup") : $("wa-connect-btn"))?.scrollIntoView({ block: "center" });
  });
  $("owner-coach-cancel")?.addEventListener("click", () => {
    resetOwnerCoachPreview();
    setOwnerCoachStatus("");
    if (ownerCoach.priorReply) {
      showOwnerCoachThread();
      $("owner-coach-input").value = "";
      $("owner-coach-input").placeholder = "Escribe lo que falta";
    }
    $("owner-coach-input").focus();
  });
  $("owner-coach-restart")?.addEventListener("click", () => {
    resetOwnerCoachPreview();
    clearOwnerCoachThread();
    $("owner-coach-input").value = "";
    $("owner-coach-try")?.classList.add("hidden");
    setOwnerCoachStatus("");
    $("owner-coach-input").focus();
  });
  $("owner-coach-file-btn")?.addEventListener("click", () => $("owner-coach-file").click());
  $("owner-coach-file-clear")?.addEventListener("click", () => clearOwnerCoachFile());
  $("owner-coach-file")?.addEventListener("change", () => {
    setOwnerCoachFile($("owner-coach-file").files?.[0] || null);
  });
  $("owner-coach-input")?.addEventListener("paste", (e) => {
    const file = imageFromClipboard(e);
    if (!file || ownerCoach.proposalId) return;
    e.preventDefault();
    setOwnerCoachFile(file);
  });
  $("owner-coach-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      sendOwnerCoach();
    }
  });
  document.querySelector(".owner-coach")?.addEventListener("click", (e) => {
    const shot = e.target.closest("[data-coach-shot]");
    if (shot && !ownerCoach.proposalId) {
      $("owner-coach-file").click();
      return;
    }
    const chip = e.target.closest("[data-coach-chip]");
    if (!chip || ownerCoach.proposalId) return;
    clearOwnerCoachThread();
    resetOwnerCoachPreview();
    const input = $("owner-coach-input");
    input.value = chip.dataset.coachChip;
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  });
  $("ai-questions-card").addEventListener("click", (e) => {
    const item = e.target.closest(".ai-question");
    const chat = e.target.closest(".ai-question-chat");
    if (item && chat) {
      openChatById(chat.dataset.chatId);
      return;
    }
    if (!item || !state.canManageGlobal) return;
    if (e.target.closest(".ai-question-save")) saveAiQuestion(item);
    else if (e.target.closest(".ai-question-delete")) deleteAiQuestion(item);
    else if (e.target.closest(".ai-question-inventory")) switchPanelMode("inventory");
  });
  $("ai-questions-card").addEventListener("change", (e) => {
    const input = e.target.closest(".ai-question-photo-input");
    if (input && state.canManageGlobal) answerQuestionWithPhoto(input.closest(".ai-question"), input.files[0]);
  });
  $("business-name-cta").addEventListener("click", openBusinessNameSetup);
  $("alert-save-btn").addEventListener("click", () => saveInterestAlert());
  $("alert-test-btn").addEventListener("click", () => testInterestAlert());
  $("followup-hours").addEventListener("change", () => saveFollowup());
  $("alert-add-btn").addEventListener("click", () => addAlertRecipient());
  $("alert-recipients").addEventListener("click", (e) => {
    const btn = e.target.closest(".alert-remove");
    if (btn) {
      removeAlertRecipient(btn);
      checkAlertRecipients();
    }
  });
  $("alert-recipients").addEventListener("input", () => checkAlertRecipients());
  $("alert-recipients").addEventListener("change", () => checkAlertRecipients());
  $("ai-shortcuts-config-btn")?.addEventListener("click", () => openShortcutsModal());
  $("availability-add")?.addEventListener("click", addAvailabilityRow);
  $("site-connect-btn")?.addEventListener("click", startSiteConnection);
  $("site-disconnect")?.addEventListener("click", disconnectSite);
  $("shopify-connect-btn")?.addEventListener("click", connectShopify);
  $("shopify-sync")?.addEventListener("click", syncShopify);
  $("shopify-disconnect")?.addEventListener("click", disconnectShopify);
  $("sheets-connect-btn")?.addEventListener("click", connectSheets);
  $("sheets-sync")?.addEventListener("click", syncSheets);
  $("sheets-disconnect")?.addEventListener("click", disconnectSheets);
  $("siigo-connect-btn")?.addEventListener("click", connectSiigo);
  $("siigo-refresh")?.addEventListener("click", refreshSiigo);
  $("siigo-defaults-btn")?.addEventListener("click", saveSiigoDefaults);
  $("siigo-disconnect")?.addEventListener("click", disconnectSiigo);
  $("mail-provider")?.addEventListener("change", syncMailProvider);
  $("mail-connect-btn")?.addEventListener("click", connectMail);
  $("mail-save-btn")?.addEventListener("click", saveMailSettings);
  $("mail-disconnect")?.addEventListener("click", disconnectMail);
  $("mail-test-btn")?.addEventListener("click", testMail);
  $("availability-save")?.addEventListener("click", saveAvailability);
  $("flows-save")?.addEventListener("click", saveFlows);
  $("answer-rules-upload")?.addEventListener("click", () => $("answer-rules-file").click());
  $("answer-rules-file")?.addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (file) uploadAnswerRules(file);
  });
  $("answer-rules-delete")?.addEventListener("click", deleteAnswerRules);
  $("flows-list")?.addEventListener("click", onFlowsClick);
  $("flows-list")?.addEventListener("input", (e) => {
    if (e.target.classList.contains("flow-step-text")) autosizeFlowTexts(e.target.closest(".flow-step"));
    if (e.target.classList.contains("flow-topic")) {
      const first = e.target.value.split(",")[0].trim();
      e.target.closest(".flow-card").querySelector(".flow-bubble-in").textContent = `¿${first || "…"}?`;
    }
    setFlowsDirty(true);
  });
  $("flows-list")?.addEventListener("change", (e) => {
    if (!e.target.classList.contains("flow-active-input")) return;
    syncFlowsFromDom();
    renderFlows();
    setFlowsDirty(true);
  });
  $("flows-file-input")?.addEventListener("change", (e) => {
    uploadFlowFile(e.target.files[0]);
    e.target.value = "";
  });
  $("flows-templates")?.addEventListener("click", (e) => {
    const kind = e.target.closest("[data-flow-template]")?.dataset.flowTemplate;
    if (kind) addFlowFromTemplate(kind);
  });
  $("availability-list")?.addEventListener("click", (e) => {
    const li = e.target.closest(".availability-item");
    if (!li) return;
    if (e.target.closest(".availability-check")) checkAvailabilityRow(li);
    else if (e.target.closest(".availability-remove")) {
      li.remove();
      if (!$("availability-list").children.length) addAvailabilityRow();
    }
  });
  $("products-add-btn")?.addEventListener("click", addProductRow);
  $("products-import-btn")?.addEventListener("click", importProductsFromCatalog);
  $("products-upload-btn")?.addEventListener("click", () => $("products-upload-input").click());
  $("products-upload-input")?.addEventListener("change", (e) => previewProductsFile(e.target.files[0]));
  $("products-search")?.addEventListener("input", filterProducts);
  $("products-import-preview")?.addEventListener("click", (e) => {
    const action = e.target.closest("[data-import]")?.dataset.import;
    if (action === "cancel") {
      state.importPreview = null;
      renderImportPreview();
    } else if (action === "confirm") {
      confirmProductsImport(e.target.closest("button"));
    }
  });
  $("products-list")?.addEventListener("change", (e) => {
    const row = e.target.closest(".product-row");
    if (!row || !state.canManageGlobal) return;
    const photoInput = e.target.closest(".product-photo-input");
    if (photoInput) {
      uploadProductPhotos(row, photoInput.files);
      return;
    }
    queueProductSave(row);
  });
  $("products-list")?.addEventListener("click", (e) => {
    const toggle = e.target.closest(".product-toggle, .product-thumb");
    if (toggle) {
      toggleProductRow(toggle.closest(".product-row"));
      return;
    }
    const view = e.target.closest(".product-photo-view");
    if (view) {
      const row = view.closest(".product-row");
      const name = row.querySelector(".product-name").value.trim();
      const price = row.querySelector(".product-price").value.trim();
      openPhotoViewer(productPhotoUrl(view.dataset.name), [name, price].filter(Boolean).join(" — "));
      return;
    }
    if (!state.canManageGlobal) return;
    const photo = e.target.closest(".product-photo-remove");
    if (photo) {
      removeProductPhoto(photo.closest(".product-row"), photo.dataset.name);
      return;
    }
    const btn = e.target.closest(".product-remove");
    if (btn) removeProductRow(btn.closest(".product-row"));
  });
  $("shortcuts-add-btn").addEventListener("click", () => {
    if (state.shortcutsDraft.length >= 12) return;
    state.shortcutsDraft.push(newShortcutDraft());
    renderShortcutsEditor();
  });
  $("shortcuts-save-btn").addEventListener("click", () => saveQuickShortcuts());
  $("shortcuts-cancel-btn").addEventListener("click", closeShortcutsModal);
  $("shortcuts-modal-close").addEventListener("click", closeShortcutsModal);
  $("shortcuts-modal-backdrop").addEventListener("click", closeShortcutsModal);

  $("chat-search").addEventListener("input", (e) => {
    state.searchQuery = e.target.value.trim();
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(async () => {
      if (state.searchQuery) {
        try {
          state.searchPool = await fetchAllConversationsForSearch();
        } catch (err) {
          devWarn("search fetch failed", err);
          state.searchPool = state.conversations;
        }
      } else {
        state.searchPool = null;
      }
      renderConversationList();
    }, 200);
    renderConversationList();
  });

  const CHAT_IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp"];
  const CHAT_IMAGE_MAX_SIDE = 2560;
  const CHAT_IMAGE_SOFT_LIMIT = 1.5 * 1024 * 1024;

  function loadImage(blob) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(blob);
      const img = new Image();
      img.onload = () => resolve({ img, url });
      img.onerror = () => {
        URL.revokeObjectURL(url);
        reject(new Error("No se pudo leer la imagen. Prueba con otra foto."));
      };
      img.src = url;
    });
  }

  // Capturas de pantalla en PNG pesan varios MB: se pasan a JPEG y se achican antes de subir.
  async function prepareChatImage(file) {
    const { img, url } = await loadImage(file);
    const big = Math.max(img.naturalWidth, img.naturalHeight) > CHAT_IMAGE_MAX_SIDE;
    if (CHAT_IMAGE_TYPES.includes(file.type) && file.size <= CHAT_IMAGE_SOFT_LIMIT && !big) {
      return { blob: file, mimetype: file.type, previewUrl: url };
    }
    URL.revokeObjectURL(url);
    const scale = Math.min(1, CHAT_IMAGE_MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(img.naturalWidth * scale);
    canvas.height = Math.round(img.naturalHeight * scale);
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
    if (!blob) throw new Error("No se pudo preparar la foto.");
    return { blob, mimetype: "image/jpeg", previewUrl: URL.createObjectURL(blob) };
  }

  function clearPendingImage() {
    if (pendingImage) URL.revokeObjectURL(pendingImage.previewUrl);
    pendingImage = null;
    pendingFile = null;
    $("composer-attachment").classList.add("hidden");
    $("composer-attachment-img").removeAttribute("src");
    for (const id of ["attach-image-input", "camera-input", "attach-file-input"]) $(id).value = "";
    messageInput.placeholder = "Mensaje";
    syncComposerMode();
  }

  function showAttachmentCard({ title, hint, previewUrl }) {
    $("composer-attachment-img").classList.toggle("hidden", !previewUrl);
    if (previewUrl) $("composer-attachment-img").src = previewUrl;
    $("composer-attachment-doc").classList.toggle("hidden", Boolean(previewUrl));
    $("composer-attachment-title").textContent = title;
    $("composer-attachment-hint").textContent = hint;
    $("composer-attachment").classList.remove("hidden");
    animateIn($("composer-attachment"), { y: 8, duration: 200 });
    messageInput.placeholder = "Agrega un comentario (opcional)";
    messageInput.focus();
    syncComposerMode();
  }

  function canSendFromComposer(what) {
    if (!state.activeId) return false;
    if (!state.canWrite) {
      alert("Tu usuario no puede enviar mensajes. Pide acceso de agente o dueño.");
      return false;
    }
    if (sendForm.classList.contains("disabled")) {
      alert(`Conecta WhatsApp para enviar ${what}.`);
      return false;
    }
    return true;
  }

  const CHAT_FILE_MAX = 16 * 1024 * 1024;
  function setPendingFile(file) {
    if (!file || !canSendFromComposer("archivos")) return;
    if (file.size > CHAT_FILE_MAX) {
      alert("El archivo no puede superar 16 MB.");
      return;
    }
    clearPendingImage();
    pendingFile = { file, conversationId: state.activeId };
    showAttachmentCard({ title: file.name, hint: `${fileSizeLabel(file.size)} · toca enviar para mandarlo` });
  }

  function pickAttachment(file) {
    if (!file) return;
    if (file.type.startsWith("image/") && CHAT_IMAGE_TYPES.concat(["image/heic", "image/heif", "image/gif"]).includes(file.type)) {
      setPendingImage(file);
    } else {
      setPendingFile(file);
    }
  }

  async function setPendingImage(file) {
    if (!file || !canSendFromComposer("fotos")) return;
    if (!file.type.startsWith("image/")) {
      setPendingFile(file);
      return;
    }
    try {
      const prepared = await prepareChatImage(file);
      clearPendingImage();
      pendingImage = { ...prepared, conversationId: state.activeId };
      showAttachmentCard({
        title: "Foto lista para enviar",
        hint: "Escribe un comentario si quieres y toca enviar.",
        previewUrl: prepared.previewUrl,
      });
    } catch (err) {
      alert(err.message);
    }
  }

  // Vista Previa de macOS copia en TIFF junto a un PNG: se prefiere lo que el navegador sabe dibujar.
  const CLIPBOARD_IMAGE_PREFERENCE = ["image/png", "image/jpeg", "image/webp", "image/gif"];

  function imageFromClipboard(e) {
    const data = e.clipboardData;
    if (!data) return null;
    const files = Array.from(data.items || [])
      .filter((i) => i.kind === "file" && i.type.startsWith("image/"))
      .map((i) => i.getAsFile())
      .concat(Array.from(data.files || []).filter((f) => f.type.startsWith("image/")))
      .filter(Boolean);
    const rank = (f) => {
      const idx = CLIPBOARD_IMAGE_PREFERENCE.indexOf(f.type);
      return idx === -1 ? CLIPBOARD_IMAGE_PREFERENCE.length : idx;
    };
    return files.sort((a, b) => rank(a) - rank(b))[0] || null;
  }

  const isEditable = (el) => el instanceof HTMLElement && el.matches("input, textarea, select, [contenteditable]");

  // Safari solo dispara «paste» dentro de un campo editable: con Cmd/Ctrl+V fuera de la caja,
  // se enfoca la caja del mensaje antes de que llegue el pegado.
  document.addEventListener("keydown", (e) => {
    if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== "v" || e.altKey) return;
    if (activeChat.classList.contains("hidden") || isEditable(document.activeElement)) return;
    if (!state.activeId || !state.canWrite || sendForm.classList.contains("disabled")) return;
    messageInput.focus();
  });

  function blobToBase64(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  }

  document.addEventListener("paste", (e) => {
    if (activeChat.classList.contains("hidden")) return;
    if (isEditable(e.target) && e.target !== messageInput) return;
    const file = imageFromClipboard(e);
    if (!file) return;
    e.preventDefault();
    setPendingImage(file);
  });

  function setAttachMenu(open) {
    $("attach-menu").classList.toggle("hidden", !open);
    $("attach-menu-btn").classList.toggle("is-open", open);
    $("attach-menu-btn").setAttribute("aria-expanded", String(open));
    if (open) animateIn($("attach-menu"), { y: 10, scale: 0.96, duration: 200, origin: "bottom left" });
  }
  $("attach-menu-btn").addEventListener("click", () => setAttachMenu($("attach-menu").classList.contains("hidden")));
  $("attach-menu").addEventListener("click", (e) => {
    const opt = e.target.closest("[data-attach]");
    if (!opt) return;
    setAttachMenu(false);
    const input = { document: "attach-file-input", gallery: "attach-image-input", camera: "camera-input" }[opt.dataset.attach];
    $(input).click();
  });
  document.addEventListener("click", (e) => {
    if (!$("attach-menu").classList.contains("hidden") && !e.target.closest("#attach-menu, #attach-menu-btn")) setAttachMenu(false);
  });
  $("camera-btn").addEventListener("click", () => $("camera-input").click());
  $("attach-image-input").addEventListener("change", (e) => pickAttachment(e.target.files?.[0]));
  $("camera-input").addEventListener("change", (e) => setPendingImage(e.target.files?.[0]));
  $("attach-file-input").addEventListener("change", (e) => pickAttachment(e.target.files?.[0]));
  $("composer-attachment-remove").addEventListener("click", () => {
    clearPendingImage();
    messageInput.focus();
  });

  let dragDepth = 0;
  const hasDraggedFile = (e) => Array.from(e.dataTransfer?.types || []).includes("Files");
  activeChat.addEventListener("dragenter", (e) => {
    if (!hasDraggedFile(e)) return;
    e.preventDefault();
    dragDepth += 1;
    sendForm.classList.add("dragging");
  });
  activeChat.addEventListener("dragover", (e) => {
    if (hasDraggedFile(e)) e.preventDefault();
  });
  activeChat.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) sendForm.classList.remove("dragging");
  });
  activeChat.addEventListener("drop", (e) => {
    if (!hasDraggedFile(e)) return;
    e.preventDefault();
    dragDepth = 0;
    sendForm.classList.remove("dragging");
    pickAttachment(e.dataTransfer.files?.[0]);
  });

  function pushSentMessage(msg) {
    if (msg.conversation_id !== state.activeId) return;
    if (!state.messages.some((m) => m.id === msg.id)) {
      state.messages.push(msg);
      state._messagesSig = state.messages.map((m) => m.id || `${m.body}|${m.created_at}`).join("\n");
    }
    renderMessages();
  }

  let pendingSeq = 0;
  function addPending(conversationId, body, { media = null, file = null, quoted = null } = {}) {
    const tmp = {
      id: `tmp-${++pendingSeq}`,
      conversation_id: conversationId,
      direction: "out",
      body,
      source: "agent",
      created_at: new Date().toISOString(),
      status: "pending",
      pending: true,
      file,
      quoted_evolution_id: quoted ? waStem(quoted.evolution_message_id) : null,
      quoted_body: quoted ? quoted.body : null,
    };
    if (media) mediaCache.set(tmp.id, media);
    pendingOut.push(tmp);
    if (conversationId === state.activeId) renderMessages({ toBottom: true });
    return tmp;
  }

  const SEND_RETRY_MS = [1500, 3000, 6000, 10000, 15000];
  function sendKey() {
    return window.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  }

  /** Con la misma Idempotency-Key el servidor no lo envía dos veces aunque el primer intento sí haya salido. */
  async function sendWithRetry(tmp) {
    for (let attempt = 0; ; attempt++) {
      try {
        return await tmp.send({ "Idempotency-Key": tmp.key });
      } catch (err) {
        if (!err.network || attempt >= SEND_RETRY_MS.length) throw err;
        await waitForNetwork(SEND_RETRY_MS[attempt]);
      }
    }
  }

  async function deliverPending(tmp, send) {
    tmp.send = send;
    tmp.key = tmp.key || sendKey();
    try {
      const msg = await sendWithRetry(tmp);
      pendingOut.splice(pendingOut.indexOf(tmp), 1);
      const media = mediaCache.get(tmp.id);
      if (media && msg?.id) mediaCache.set(msg.id, media);
      if (voicePlayers.has(tmp.id) && msg?.id) voicePlayers.set(msg.id, voicePlayers.get(tmp.id));
      if (tmp.file && msg?.id) docFiles.set(msg.id, tmp.file);
      if (msg?.id) pushSentMessage(msg);
      else if (tmp.conversation_id === state.activeId) renderMessages();
    } catch (err) {
      tmp.status = "failed";
      if (tmp.conversation_id === state.activeId) renderMessages();
      // 403: lo impiden las reglas de WhatsApp (ventana de 24 h); reintentar no cambia nada.
      const hint = err.status === 403 ? "" : " Toca el mensaje para reintentar.";
      toast(`${err.message || "No se pudo enviar."}${hint}`, { tone: "error" });
    }
  }

  messagesEl.addEventListener("scroll", () => {
    pinnedToBottom = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 80;
  }, { passive: true });
  messagesEl.addEventListener("load", keepPinned, true);
  messagesEl.addEventListener("loadedmetadata", keepPinned, true);
  if ("ResizeObserver" in window) new ResizeObserver(keepPinned).observe(messagesEl);

  function messageForBubble(el) {
    const id = el?.closest(".msg")?.dataset.mid;
    return id ? state.messages.find((m) => m.id === id) : null;
  }

  messagesEl.addEventListener("click", (e) => {
    const quote = e.target.closest(".msg-quote");
    if (quote) {
      jumpToMessage(quote.dataset.quote);
      return;
    }
    const replyBtn = e.target.closest(".msg-reply-btn");
    if (replyBtn) {
      const m = messageForBubble(replyBtn);
      if (m) startReply(m);
    }
  });

  const swipe = { el: null, x: 0, y: 0, dx: 0, locked: false };
  messagesEl.addEventListener("touchstart", (e) => {
    const bubble = e.target.closest(".msg[data-mid]");
    if (!bubble || e.touches.length > 1 || e.target.closest(".voice-player, input, audio, video")) return;
    Object.assign(swipe, { el: bubble, x: e.touches[0].clientX, y: e.touches[0].clientY, dx: 0, locked: false });
  }, { passive: true });
  messagesEl.addEventListener("touchmove", (e) => {
    if (!swipe.el) return;
    const dx = e.touches[0].clientX - swipe.x;
    const dy = e.touches[0].clientY - swipe.y;
    if (!swipe.locked) {
      if (Math.abs(dy) > 10 && Math.abs(dy) > Math.abs(dx)) {
        swipe.el = null;
        return;
      }
      if (dx < 10) return;
      swipe.locked = true;
    }
    swipe.dx = Math.max(0, Math.min(dx, 90));
    swipe.el.style.transition = "none";
    swipe.el.style.transform = `translateX(${swipe.dx * 0.7}px)`;
    swipe.el.classList.toggle("is-swiping", swipe.dx > 56);
  }, { passive: true });
  messagesEl.addEventListener("touchend", () => {
    const { el, dx } = swipe;
    swipe.el = null;
    if (!el) return;
    el.style.transition = "transform 200ms var(--ease-out)";
    el.style.transform = "";
    el.classList.remove("is-swiping");
    if (dx > 56) {
      navigator.vibrate?.(10);
      const m = messageForBubble(el);
      if (m) startReply(m);
    }
  });

  $("reply-bar-close").addEventListener("click", clearReply);
  messageInput.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && replyTo) clearReply();
  });

  messagesEl.addEventListener("click", (e) => {
    const bubble = e.target.closest(".msg.is-failed");
    const tmp = bubble && pendingOut.find((p) => p.id === bubble.dataset.pending);
    if (!tmp || e.target.closest(".doc-card, .voice-player, .media-img, .msg-quote")) return;
    tmp.status = "pending";
    renderMessages();
    deliverPending(tmp, tmp.send);
  });

  window.addEventListener("offline", () => setNetPill(true));
  window.addEventListener("online", async () => {
    setNetPill(false);
    if (!state.user) return;
    if (!state.ws || state.ws.readyState > 1) connectWs();
    pullActiveChat();
    try {
      const rows = await fetchConversations();
      if (rows.length) {
        setConversations(rows);
        renderConversationList();
      }
    } catch {
      /* el sondeo normal lo vuelve a intentar */
    }
  });

  function resetComposerText() {
    messageInput.value = "";
    syncComposerMode();
    fitComposer();
  }

  const canRecordVoice = Boolean(navigator.mediaDevices?.getUserMedia && window.MediaRecorder);
  function syncComposerMode() {
    const hasContent = Boolean(messageInput.value.trim() || pendingImage || pendingFile);
    sendForm.classList.toggle("has-content", hasContent || !canRecordVoice);
  }
  messageInput.addEventListener("input", syncComposerMode);
  sendForm.addEventListener("submit", () => setTimeout(syncComposerMode, 0));

  const VOICE_MAX_MS = 5 * 60 * 1000;
  const voice = { rec: null, stream: null, chunks: [], startedAt: 0, timer: null, send: false };

  function voiceMimeType() {
    const options = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4", "audio/webm"];
    return options.find((t) => MediaRecorder.isTypeSupported?.(t)) || "";
  }

  function formatDuration(ms) {
    const total = Math.floor(ms / 1000);
    return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
  }

  function setVoiceUi(recording) {
    sendForm.classList.toggle("is-recording", recording);
    $("voice-bar").classList.toggle("hidden", !recording);
    if (recording) animateIn($("voice-bar"), { x: 16, duration: 200 });
  }

  async function startVoiceNote() {
    if (voice.rec || !canSendFromComposer("notas de voz")) return;
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      alert("Permite el micrófono en tu navegador para grabar notas de voz.");
      return;
    }
    const mimeType = voiceMimeType();
    const rec = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
    Object.assign(voice, { rec, stream, chunks: [], startedAt: Date.now(), send: false, conversationId: state.activeId });
    rec.ondataavailable = (e) => e.data?.size && voice.chunks.push(e.data);
    rec.onstop = () => finishVoiceNote(rec.mimeType || mimeType || "audio/webm");
    rec.start(250);
    $("voice-time").textContent = "0:00";
    voice.timer = setInterval(() => {
      const elapsed = Date.now() - voice.startedAt;
      $("voice-time").textContent = formatDuration(elapsed);
      if (elapsed >= VOICE_MAX_MS) stopVoiceNote(true);
    }, 250);
    setVoiceUi(true);
  }

  function stopVoiceNote(send) {
    if (!voice.rec) return;
    voice.send = send;
    clearInterval(voice.timer);
    if (voice.rec.state !== "inactive") voice.rec.stop();
    setVoiceUi(false);
  }

  function cancelVoiceNote() {
    stopVoiceNote(false);
  }

  async function finishVoiceNote(mimetype) {
    const { stream, chunks, send, startedAt, conversationId } = voice;
    stream?.getTracks().forEach((t) => t.stop());
    Object.assign(voice, { rec: null, stream: null, chunks: [] });
    if (!send) return;
    if (Date.now() - startedAt < 900) {
      toast("Nota muy corta. Toca el micrófono, habla y luego toca enviar.", { tone: "error" });
      return;
    }
    const blob = new Blob(chunks, { type: mimetype });
    const ext = mimetype.includes("mp4") ? "m4a" : mimetype.includes("ogg") ? "ogg" : "webm";
    const fd = new FormData();
    fd.append("file", blob, `nota.${ext}`);
    let base64 = "";
    try {
      base64 = await blobToBase64(blob);
    } catch {
      /* se descargará de WhatsApp */
    }
    const tmp = addPending(conversationId, "[audio]", {
      media: base64 ? { ok: true, base64, media_type: "audio", mimetype: mimetype.split(";")[0] } : null,
    });
    deliverPending(tmp, (h) => api(`/conversations/${conversationId}/messages/audio`, { method: "POST", body: fd, headers: h }, 60000));
  }

  $("voice-btn").addEventListener("click", startVoiceNote);
  $("voice-send").addEventListener("click", () => stopVoiceNote(true));
  $("voice-cancel").addEventListener("click", cancelVoiceNote);
  syncComposerMode();

  sendForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeId || !state.canWrite) return;
    const text = messageInput.value.trim();
    if (pendingFile) {
      const { file, conversationId } = pendingFile;
      const fd = new FormData();
      fd.append("file", file, file.name);
      fd.append("caption", text);
      clearPendingImage();
      resetComposerText();
      const tmp = addPending(conversationId, ["[document]", file.name, text].filter(Boolean).join("\n"), { file });
      deliverPending(tmp, (h) => api(`/conversations/${conversationId}/messages/file`, { method: "POST", body: fd, headers: h }, 60000));
      return;
    }
    if (pendingImage) {
      const image = pendingImage;
      const fd = new FormData();
      fd.append("file", image.blob, `foto.${image.mimetype.split("/")[1]}`);
      fd.append("caption", text);
      clearPendingImage();
      resetComposerText();
      let base64 = "";
      try {
        base64 = await blobToBase64(image.blob);
      } catch {
        /* se descargará de WhatsApp como cualquier otra foto */
      }
      const tmp = addPending(image.conversationId, text ? `[image]\n${text}` : "[image]", {
        media: base64 ? { ok: true, base64, media_type: "image", mimetype: image.mimetype } : null,
      });
      deliverPending(tmp, (h) => api(`/conversations/${image.conversationId}/messages/image`, { method: "POST", body: fd, headers: h }, 30000));
      return;
    }
    if (!text) return;

    const conversationId = state.activeId;
    const quoted = replyTo && replyTo.conversation_id === conversationId ? replyTo : null;
    resetComposerText();
    clearReply();
    const tmp = addPending(conversationId, text, { quoted });
    const payload = quoted ? { text, reply_to_message_id: quoted.id } : { text };
    deliverPending(tmp, (h) =>
      api(`/conversations/${conversationId}/messages`, { method: "POST", body: JSON.stringify(payload), headers: h })
    );
  });

  $("toggle-mode-manual").addEventListener("change", async (e) => {
    if (!state.activeId || !state.canWrite || state.wa.status !== "connected") {
      e.target.checked = !e.target.checked;
      return;
    }
    const mode = e.target.checked ? "manual" : "auto";
    try {
      const conv = await api(`/conversations/${state.activeId}/mode`, {
        method: "PATCH",
        body: JSON.stringify({ mode }),
      });
      upsertConversation(conv);
      if (conv.id === state.activeId) syncChatToggles(conv);
    } catch (err) {
      alert(err.message);
      e.target.checked = !e.target.checked;
    }
  });

  $("mark-interested-btn").addEventListener("click", () => setConversationInterest("interested"));
  $("mark-paid-btn")?.addEventListener("click", () => setConversationInterest("paid"));
  $("mark-not-interested-btn").addEventListener("click", () => setConversationInterest("not_interested"));
  $("chat-claim-btn")?.addEventListener("click", () => claimActiveChat());
  $("chat-assignee-pick")?.addEventListener("click", (e) => {
    const btn = e.target.closest?.(".assignee-pick-btn");
    if (!btn?.dataset?.userId) return;
    assignFreeChat(btn.dataset.userId);
  });
  $("chat-memory-view").addEventListener("click", () => editChatMemory(true));
  $("chat-memory-cancel").addEventListener("click", () => editChatMemory(false));
  $("chat-memory-form").addEventListener("submit", saveChatMemory);

  $("toggle-ai-chat").addEventListener("change", async (e) => {
    const enabled = !!e.target.checked;
    await patchConversationAi(enabled);
  });

  $("chat-delete-btn")?.addEventListener("click", async () => {
    if (!state.activeId || !state.canManageGlobal) return;
    const ok = await askConfirm({
      title: "¿Borrar este chat?",
      text: "Se eliminan los mensajes y los archivos de este contacto. No se puede deshacer.",
      confirmLabel: "Borrar",
      danger: true,
    });
    if (!ok) return;
    const id = state.activeId;
    try {
      await api(`/conversations/${id}`, { method: "DELETE" });
      state.conversations = state.conversations.filter((c) => c.id !== id);
      if (state.convCache) state.convCache = state.convCache.filter((c) => c.id !== id);
      state.activeId = null;
      renderConversationList();
      $("empty-chat")?.classList.remove("hidden");
      $("active-chat")?.classList.add("hidden");
    } catch (err) {
      alert(err.message);
    }
  });

  $("ai-retry-btn").addEventListener("click", async () => {
    if (!state.activeId || !state.canWrite) return;
    const btn = $("ai-retry-btn");
    btn.disabled = true;
    try {
      await api(`/conversations/${state.activeId}/ai/trigger`, { method: "POST" });
    } catch (err) {
      alert(err.message);
    } finally {
      btn.disabled = false;
    }
  });

  $("toggle-ai-global").addEventListener("change", syncAiSwitchLabel);
  $("toggle-ai-global").addEventListener("change", async (e) => {
    if (!state.canManageGlobal) return;
    const turningOn = !!e.target.checked;
    try {
      const tenant = await api("/tenants/me", {
        method: "PATCH",
        body: JSON.stringify({ ai_global_enabled: turningOn }),
      });
      state.tenant = tenant;
      onAiGlobalChanged(tenant.ai_global_enabled);
      if (turningOn && missingReadiness().length) {
        toast("IA encendida. Si quieres, completa lo que falta en Personalizar IA para cotizar mejor.", {
          tone: "ok",
          duration: 5000,
        });
      }
    } catch (err) {
      alert(err.message);
      e.target.checked = !e.target.checked;
    }
  });

  function fitComposer() {
    messageInput.style.height = "auto";
    messageInput.style.height = `${Math.min(messageInput.scrollHeight, 140)}px`;
  }
  messageInput.addEventListener("input", fitComposer);
  sendForm.addEventListener("submit", () => requestAnimationFrame(fitComposer));

  messageInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendForm.requestSubmit();
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && state.user) {
      refreshWaStatus();
      // Al volver a la pestaña se pone al día el chat abierto (en segundo plano no se consultaba).
      lastPullAt = 0;
      pullActiveChat();
    }
  });

  try {
    localStorage.removeItem(LEGACY_STORAGE_KEY);
  } catch {
    /* ignore */
  }

  if (isDevToolsEnabled()) {
    document.querySelectorAll(".dev-only").forEach((el) => el.classList.remove("hidden"));
  }

  showPanel();
  syncThemeToggles(getTheme());
  bindThemeToggle($("theme-toggle"));
  bindThemeToggle($("theme-toggle-login"));

  // Devuelve { user, status }. status 0 = no se pudo contactar el backend.
  async function probeSession(timeoutMs = 5000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const res = await fetch(`${API}/auth/me`, {
        credentials: "include",
        signal: controller.signal,
      });
      clearTimeout(timer);
      if (!res.ok) return { user: null, status: res.status };
      const text = await res.text();
      return { user: text ? JSON.parse(text) : null, status: 200 };
    } catch {
      clearTimeout(timer);
      return { user: null, status: 0 };
    }
  }

  async function tryRestoreSession() {
    let result = await probeSession(5000);
    // Reintenta si el backend no respondió (reload, red lenta) — sin botar al usuario.
    for (let i = 0; i < 2 && result.status === 0; i++) {
      setBackendOfflineBanner(true);
      await new Promise((resolve) => setTimeout(resolve, 600));
      result = await probeSession(5000);
    }

    if (result.status === 401) {
      redirectToSiteLogin();
      return;
    }
    if (!result.user) {
      // Backend caído: no tiene sentido mandar al login. Mostramos aviso y reintentamos.
      setBackendOfflineBanner(true);
      setTimeout(tryRestoreSession, 3000);
      return;
    }

    state.user = result.user;
    applyUserFromMe(result.user);
    setBackendOfflineBanner(false);
    renderWaUi();
    renderOnboarding();
    connectWs();
    try {
      await loadInitial();
    } catch (err) {
      console.error(err);
      renderWaUi();
    }
    await initEmbeddedSignup();
    await openChatFromLink();
    await openSiteConnectionResult();
    await openCalendarConnectionResult();
    await openSheetsConnectionResult();
  }

  // Las alertas de WhatsApp traen /panel?chat=<id>: se abre directo ese chat.
  async function openChatFromLink() {
    const params = new URLSearchParams(location.search);
    const id = params.get("chat");
    if (!id) return;
    params.delete("chat");
    const rest = params.toString();
    history.replaceState(history.state, "", `${location.pathname}${rest ? `?${rest}` : ""}${location.hash}`);
    await openChatById(id);
  }

  async function openChatById(id) {
    if (!/^[0-9a-f-]{36}$/i.test(id || "")) return;
    try {
      switchPanelMode("chats");
      if (!state.conversations.some((c) => c.id === id)) await switchChatTab("all");
      await selectConversation(id);
    } catch (err) {
      devWarn("No se pudo abrir el chat del enlace:", err.message);
    }
  }

  tryRestoreSession().catch((err) => console.error(err));

  window.addEventListener("pageshow", (event) => {
    if (event.persisted && !state.user) {
      tryRestoreSession().catch((err) => console.error(err));
    }
  });
})();
