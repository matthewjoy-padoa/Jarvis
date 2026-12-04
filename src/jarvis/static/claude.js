// Claude : écrire à un agent comme dans une messagerie. Panneau flottant (bouton [data-claude-open] de la barre d'outils, touche « c » hors d'un
// champ, Échap ou la croix ferment) et page /claude, qui montrent la même conversation. Le panneau se remplit par htmx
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
    document.querySelector("html.notes-open [data-notes-close]")?.click();  // le bloc-notes s'ouvre au même endroit : un seul à la fois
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
    if (e.target.closest("[data-claude-open]")) panel.hidden ? open() : close();
    else if (e.target.closest("[data-claude-close]")) close();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !panel.hidden && panel.contains(e.target)) { e.stopPropagation(); close(); return; }
    const field = e.target.closest && e.target.closest("input, textarea, select, [contenteditable]");
    if (field || e.metaKey || e.ctrlKey || e.altKey || e.key !== "c") return;
    if (root.matches(".palette-open, .drawer-open, .term-open")) return;
    e.preventDefault();
    panel.hidden ? open() : close();
  });
  document.addEventListener("DOMContentLoaded", () => { const url = saved(); if (url && url.startsWith("/claude/panneau")) open(url, true); });
})();
