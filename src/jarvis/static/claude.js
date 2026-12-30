// Claude : écrire à un agent comme dans une messagerie. Panneau flottant (bouton [data-claude-open] : dans le menu de gauche,
// en bas de page dans l'ancienne interface ; touche « c » hors d'un champ, Échap ou la croix ferment) et page /claude, qui montrent la même conversation. Le panneau se remplit par htmx
// (/claude/panneau…) et se rouvre où il en était après un changement de page, tant que l'onglet reste ouvert.
(function () {
  const root = document.documentElement;

  // Champ d'écriture : Entrée envoie, Maj Entrée va à la ligne (pas pendant une saisie composée) ; il grandit avec le texte.
  document.addEventListener("keydown", (e) => {
    const area = e.target.closest && e.target.closest("[data-composer] textarea");
    if (area && e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!e.repeat && !area.form.querySelector("[type=submit]:disabled")) area.form.requestSubmit(); }
  });
  const grow = (area) => { area.style.height = "auto"; area.style.height = Math.min(area.scrollHeight, innerHeight * .4) + "px"; };
  document.addEventListener("input", (e) => { if (e.target.matches && e.target.matches("[data-composer] textarea")) grow(e.target); });

  // Le fil reste calé en bas, sauf si on est remonté lire : là, il garde sa place. À l'ouverture, puis à chaque remplacement
  // par htmx : le fil est redessiné en entier toutes les 3 s tant que Claude travaille (_claude_thread.html), et un élément
  // neuf arrive tout en haut. Sa place est remise dès « afterSwap », avant que le navigateur ne peigne. Ce qui défile : le
  // fil, ou la page entière quand elle est étroite (hors du panneau).
  const narrow = matchMedia("(max-width: 820px)");
  const thread = () => document.querySelector(".cl-thread");
  const scroller = (t) => narrow.matches && !t.closest(".claude-panel") ? root : t;
  const where = () => {
    const t = thread(), s = t && scroller(t);
    return t && { run: t.dataset.clRun, top: s.scrollTop, end: s.scrollHeight - s.scrollTop - s.clientHeight < 80 };
  };
  const place = (at) => {  // at : où en était la lecture (where) ; rien, ou une autre session : en bas
    const t = thread(), s = t && scroller(t);
    if (t) s.scrollTop = at && !at.end && at.run === t.dataset.clRun ? at.top : s.scrollHeight;
  };
  let before = null;
  document.addEventListener("htmx:beforeSwap", () => { before = where(); });
  document.addEventListener("htmx:afterSwap", (e) => { if (e.target.closest && e.target.closest(".cl, .claude-panel")) place(before); });
  document.addEventListener("submit", (e) => { if (e.target.matches("[data-composer]")) place(); });  // message envoyé : on le voit partir, en bas

  // Conversation d'un agent dans sa carte (_agent_chat.html) : ouverte sur le début de son dernier message. Tant qu'il travaille, elle
  // reste calée en bas, sauf si on est remonté lire ; ton message parti, on le voit partir ; sa réponse arrivée, on la lit du début.
  const chat = () => [...document.querySelectorAll(".ck-chat-list")].pop();
  const low = (l) => l.scrollHeight - l.scrollTop - l.clientHeight < 80;
  const settle = (l) => {
    const last = l.lastElementChild, y = last ? last.getBoundingClientRect().top - l.getBoundingClientRect().top + l.scrollTop - 16 : 0;
    l.scrollTop = last && !last.matches("[data-working]") ? y : l.scrollHeight;
  };
  let read = null;  // la conversation avant le remplacement : était-on en bas ?
  const opened = () => { const l = chat(); if (l && !l.dataset.placed) { l.dataset.placed = "1"; settle(l); } };
  document.addEventListener("htmx:beforeSwap", () => { const l = chat(); read = l && { list: l, low: low(l) }; });
  document.addEventListener("htmx:afterSwap", (e) => {
    opened();
    const l = chat(), verb = e.detail.requestConfig && e.detail.requestConfig.verb;
    if (!l || !read || read.list !== l || !e.detail.requestConfig.path.includes("/agents/")) return;
    if (verb === "post" ? e.detail.target === l : read.low && /\/direct/.test(e.detail.requestConfig.path)) settle(l);
  });
  // Sa carte ouverte seule en page : elle prend toute la hauteur restante, sous les barres et le bandeau, au-dessus des onglets du téléphone.
  const alone = document.querySelector(".ticket-page > .is-chat");
  if (alone) {
    const fill = () => {
      const tabs = document.querySelector(".ck-tabbar"), below = tabs ? tabs.offsetHeight : 0;
      alone.style.height = Math.max(520, innerHeight - alone.getBoundingClientRect().top - scrollY - below - 16) + "px";
    };
    addEventListener("resize", fill);
    fill();
  }
  opened();

  // Dossier de travail d'une nouvelle discussion : le dernier choisi est repris (par navigateur), s'il est encore proposé.
  const FOLDER = "jarvis-claude-dossier";
  const pick = () => document.querySelectorAll("[data-cl-folder]").forEach((s) => {
    let last = null;
    try { last = localStorage.getItem(FOLDER); } catch (e) { /* stockage refusé : le premier de la liste */ }
    if (last && [...s.options].some((o) => o.value === last)) s.value = last;
  });
  document.addEventListener("change", (e) => {
    if (e.target.matches && e.target.matches("[data-cl-folder]")) try { localStorage.setItem(FOLDER, e.target.value); } catch (err) { /* rien */ }
  });
  document.addEventListener("htmx:afterSettle", pick);
  pick();

  // Volet des sessions de la page : recherche par nom, groupes repliés retenus par ce navigateur, un seul menu « ⋯ » ouvert
  // (fermé par un clic ailleurs ou Échap). Le volet est rendu à jour par le serveur après chaque action : on le range à nouveau.
  const FOLDED = "jarvis-claude-plie", search = document.querySelector("[data-cl-search]");
  const folded = () => { try { return new Set(JSON.parse(localStorage.getItem(FOLDED) || "[]")); } catch (e) { return new Set(); } };
  const tidy = () => {
    const q = search ? search.value.trim().toLowerCase() : "", shut = folded();
    let shown = 0;
    document.querySelectorAll(".cl [data-cl-group]").forEach((group) => {
      let n = 0;
      group.querySelectorAll(".cl-row").forEach((row) => { row.hidden = !!q && !row.dataset.clName.includes(q); n += !row.hidden; });
      group.hidden = !n;
      group.open = !!q || !shut.has(group.dataset.clGroup);  // une recherche montre tout ce qui correspond, même dans un groupe replié
      shown += n;
    });
    const none = document.querySelector(".cl .cl-nomatch");
    if (none) none.hidden = !q || shown > 0;
  };
  if (search) {
    search.addEventListener("input", tidy);
    document.addEventListener("htmx:afterSettle", (e) => { if (e.target.id === "cl-side-list") tidy(); });
    tidy();
  }
  document.addEventListener("toggle", (e) => {  // « toggle » ne remonte pas : écouté à la descente
    const t = e.target;
    if (!t.matches) return;
    if (t.matches(".cl-menu") && t.open) {
      document.querySelectorAll(".cl-menu[open]").forEach((m) => { if (m !== t) m.open = false; });
      const box = t.querySelector(".cl-menu-box"), list = t.closest(".cl-side-list");
      const out = () => box.getBoundingClientRect().bottom > list.getBoundingClientRect().bottom;
      t.classList.remove("cl-menu-up");
      if (box && list && out()) {  // pas la place dessous : le menu s'ouvre vers le haut, ou le volet défile jusqu'à lui
        t.classList.add("cl-menu-up");
        if (box.getBoundingClientRect().top < list.getBoundingClientRect().top) { t.classList.remove("cl-menu-up"); box.scrollIntoView({ block: "nearest" }); }
      }
    }
    if (t.matches(".cl [data-cl-group]") && search && !search.value.trim()) {
      const shut = folded();
      t.open ? shut.delete(t.dataset.clGroup) : shut.add(t.dataset.clGroup);
      try { localStorage.setItem(FOLDED, JSON.stringify([...shut])); } catch (e) { /* stockage refusé : les groupes se rouvrent au rechargement */ }
    }
  }, true);
  const shutMenus = (but) => document.querySelectorAll(".cl-menu[open]").forEach((m) => { if (!but || !m.contains(but)) m.open = false; });
  document.addEventListener("click", (e) => shutMenus(e.target));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") shutMenus(); });

  // Page /claude : elle tient dans la fenêtre, quel que soit ce qui la précède (bandeau de mise à jour) ; le fil défile, pas la page.
  // Rechargée par Jarvis (fin du tour, arrêt, session renommée : HX-Refresh), elle retrouve aussi la place où on lisait.
  const box = document.querySelector(".cl");
  if (box) {
    const fit = () => { box.style.height = narrow.matches ? "" : Math.max(440, innerHeight - box.getBoundingClientRect().top - scrollY - 24) + "px"; };
    const READ = "jarvis-claude-lecture";
    let read = null;
    try {
      const nav = performance.getEntriesByType("navigation")[0];
      if (nav && nav.type === "reload") read = JSON.parse(sessionStorage.getItem(READ));
    } catch (e) { /* stockage refusé : le fil s'ouvre en bas */ }
    addEventListener("pagehide", () => { try { sessionStorage.setItem(READ, JSON.stringify(where())); } catch (e) { /* rien */ } });
    addEventListener("resize", fit);
    fit();
    place(read);
  }

  // Panneau flottant (absent de la page /claude, qui est la même chose en grand).
  const panel = document.getElementById("claude-panel"), body = document.getElementById("claude-body");
  const fab = document.querySelector("[data-claude-open]");
  if (!panel || !body || !fab) return;
  const KEY = "jarvis-claude";  // adresse du contenu du panneau tant qu'il est ouvert (sessionStorage : par onglet)
  const saved = (url) => {
    try {
      if (url === undefined) return sessionStorage.getItem(KEY);
      if (url) sessionStorage.setItem(KEY, url); else sessionStorage.removeItem(KEY);
    } catch (e) { /* stockage refusé : le panneau ne se rouvre pas tout seul, rien de plus */ }
    return null;
  };
  let opener = null;  // d'où le panneau a été ouvert : le focus y revient à la fermeture
  function open(url, quiet) {
    opener = quiet ? null : document.activeElement;
    panel.style.animation = quiet ? "none" : "";  // rouvert après un changement de page : il est déjà là, sans effet d'arrivée
    panel.hidden = false;
    fab.setAttribute("aria-expanded", "true");
    root.classList.add("claude-open");
    htmx.ajax("GET", url || "/claude/panneau", { target: "#claude-body", swap: "innerHTML" }).catch(() => {});  // échec : dit par errors.js
  }
  function close() {
    panel.hidden = true;
    fab.setAttribute("aria-expanded", "false");
    root.classList.remove("claude-open");
    body.innerHTML = "";  // plus de fil dans la page : son rafraîchissement s'arrête
    saved("");
    if (opener && opener !== document.body && opener.isConnected) opener.focus();
    if (!opener || document.activeElement !== opener) fab.focus();
  }
  body.addEventListener("htmx:afterSettle", () => {
    const state = body.querySelector("[data-claude-url]");
    if (!state) return;
    saved(state.dataset.claudeUrl);
    const big = panel.querySelector("[data-claude-expand]");
    if (big) big.href = state.dataset.claudePage;
  });
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-claude-open]")) panel.hidden ? open(fab.dataset.claudeUrl) : close();  // la session qui travaille ou attend, s'il y en a une
    else if (e.target.closest("[data-claude-close]")) close();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !panel.hidden && !root.matches(".palette-open, .drawer-open, .term-open") && (panel.contains(e.target) || e.target === document.body || e.target === fab || e.target === opener)) { e.stopPropagation(); close(); return; }
    const field = e.target.closest && e.target.closest("input, textarea, select, [contenteditable]");
    if (field || e.metaKey || e.ctrlKey || e.altKey || e.key !== "c") return;
    if (root.matches(".palette-open, .drawer-open, .term-open")) return;
    e.preventDefault();
    panel.hidden ? open(fab.dataset.claudeUrl) : close();
  });
  // Dans le menu du cockpit, le bouton dit où en est Claude (claude_status), relu toutes les 10 s : une session qui finit ou qui
  // demande quelque chose s'y voit sans recharger la page. Rien n'est redessiné tant que rien n'a changé, ni quand l'onglet est caché.
  let shown = "";
  const tell = async () => {
    if (document.hidden) return;
    const r = await fetch("/claude/etat").catch(() => null);
    if (!r || !r.ok) return;
    const raw = await r.text();
    if (raw === shown) return;
    shown = raw;
    const next = new DOMParser().parseFromString(raw, "text/html").querySelector("[data-claude-open]");
    fab.className = next.className;
    fab.title = next.title;
    if (next.dataset.claudeUrl) fab.dataset.claudeUrl = next.dataset.claudeUrl; else delete fab.dataset.claudeUrl;
    const tab = document.querySelector("[data-claude-tab] em"), unread = next.querySelector(".ck-nav-n");  // barre du bas, sur téléphone
    if (tab) tab.textContent = unread ? unread.firstChild.data : "";
    fab.replaceChildren(...next.childNodes);
  };
  if (fab.matches(".ck-claude")) {
    setInterval(tell, 10000);
    document.addEventListener("htmx:afterRequest", (e) => { if (e.detail.successful && e.detail.requestConfig.verb !== "get") setTimeout(tell, 400); });  // autorisation donnée depuis le cockpit
  }
  document.addEventListener("DOMContentLoaded", () => { const url = saved(); if (url && url.startsWith("/claude/panneau")) open(url, true); });
})();
