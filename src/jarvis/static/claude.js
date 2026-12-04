// Claude : écrire à un agent comme dans une messagerie. Panneau flottant (champ « Demande à Claude… » [data-claude-open] en bas
// de chaque page, touche « c » hors d'un champ, Échap ou la croix ferment) et page /claude, qui montrent la même conversation. Le panneau se remplit par htmx
// (/claude/panneau…) et se rouvre où il en était après un changement de page, tant que l'onglet reste ouvert.
(function () {
  const root = document.documentElement;

  // Champ d'écriture : Entrée envoie, Maj Entrée va à la ligne (pas pendant une saisie composée) ; il grandit avec le texte.
  document.addEventListener("keydown", (e) => {
    const area = e.target.closest && e.target.closest("[data-composer] textarea");
    if (area && e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); area.form.requestSubmit(); }
  });
  const grow = (area) => { area.style.height = "auto"; area.style.height = Math.min(area.scrollHeight, innerHeight * .4) + "px"; };
  document.addEventListener("input", (e) => { if (e.target.matches && e.target.matches("[data-composer] textarea")) grow(e.target); });

  // Le fil reste calé en bas, sauf si on est remonté lire : à l'ouverture, puis à chaque rafraîchissement (agent au travail).
  const narrow = matchMedia("(max-width: 820px)");
  const end = () => document.querySelectorAll(".cl-thread").forEach((t) => {
    if (narrow.matches && !t.closest(".claude-panel")) scrollTo(0, root.scrollHeight);  // page étroite : c'est elle qui défile
    else t.scrollTop = t.scrollHeight;
  });
  let follow = true;
  document.addEventListener("htmx:beforeSwap", (e) => {
    const t = e.detail.target;
    follow = !(t.classList && t.classList.contains("cl-thread")) || t.scrollHeight - t.scrollTop - t.clientHeight < 80;
  });
  document.addEventListener("htmx:afterSettle", (e) => { if (follow && e.target.closest && e.target.closest(".cl, .claude-panel")) end(); });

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
  const box = document.querySelector(".cl");
  if (box) {
    const fit = () => { box.style.height = narrow.matches ? "" : Math.max(440, innerHeight - box.getBoundingClientRect().top - scrollY - 24) + "px"; };
    addEventListener("resize", fit);
    fit();
    end();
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
  function open(url, quiet) {
    panel.style.animation = quiet ? "none" : "";  // rouvert après un changement de page : il est déjà là, sans effet d'arrivée
    panel.hidden = false;
    fab.setAttribute("aria-expanded", "true");
    root.classList.add("claude-open");
    htmx.ajax("GET", url || "/claude/panneau", { target: "#claude-body", swap: "innerHTML" });
  }
  function close() {
    panel.hidden = true;
    fab.setAttribute("aria-expanded", "false");
    root.classList.remove("claude-open");
    body.innerHTML = "";  // plus de fil dans la page : son rafraîchissement s'arrête
    saved("");
    fab.focus();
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
    if (e.key === "Escape" && !panel.hidden && panel.contains(e.target)) { e.stopPropagation(); close(); return; }
    const field = e.target.closest && e.target.closest("input, textarea, select, [contenteditable]");
    if (field || e.metaKey || e.ctrlKey || e.altKey || e.key !== "c") return;
    if (root.matches(".palette-open, .drawer-open, .term-open")) return;
    e.preventDefault();
    panel.hidden ? open(fab.dataset.claudeUrl) : close();
  });
  document.addEventListener("DOMContentLoaded", () => { const url = saved(); if (url && url.startsWith("/claude/panneau")) open(url, true); });
})();
