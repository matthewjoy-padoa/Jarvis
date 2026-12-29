// Fenêtre de détail des tickets : un lien [data-ticket] s'ouvre dans une fenêtre centrée (htmx) au lieu de changer de page.
// Toute la carte (ou ligne) [data-ticket-card] est cliquable : elle ouvre le lien [data-ticket] qu'elle contient (ou, à défaut,
// son lien [data-row-link], ex. une PR GitHub, avec la cible de ce lien : nouvel onglet), sauf si le
// clic vise un autre élément interactif (lien, bouton, bloc dépliable, champ) ou sélectionne du texte.
// Ctrl/Cmd-clic : nouvel onglet. Échap, la croix ou le fond ferment la fenêtre, et la vident : ses morceaux relus s'arrêtent.
// Cockpit : la fenêtre garde la liste d'où l'on vient (ses lignes visibles, dans leur ordre et avec leurs filtres) : « 4 / 17 »,
// ‹ › et les touches ← → passent à la ligne voisine sans revenir à la page.
// Un lancement qui attend l'ouverture de la base (_base_first.html) survit à la fermeture et à une autre carte : il passe
// au-dessus de la carte (.drawer-waiting), où il part et dit son résultat.
(function () {
  let drawer, body, waiting, lastFocus, nav;
  let trail = [], at = -1;  // les liens de la liste d'où l'on vient, et la place de la carte ouverte
  function build() {
    drawer = document.createElement("div");
    drawer.className = "drawer modal";
    drawer.hidden = true;
    drawer.innerHTML = '<div class="drawer-backdrop" data-close></div>' +
      '<aside class="drawer-panel" role="dialog" aria-modal="true" aria-label="Détail du ticket" tabindex="-1">' +
      '<button type="button" class="drawer-close secondary" data-close aria-label="Fermer">✕</button>' +
      '<div class="drawer-nav" role="group" aria-label="Dans la liste" hidden>' +
      '<button type="button" class="quiet" data-step="-1" aria-label="Précédent" title="Précédent (←)">‹</button><span aria-live="polite"></span>' +
      '<button type="button" class="quiet" data-step="1" aria-label="Suivant" title="Suivant (→)">›</button></div>' +
      '<div class="drawer-waiting dag-out" role="status"></div>' +
      // une carte demandée remplace celle qui arrivait encore ; ce qu'elle contient garde ses propres règles (hx-disinherit)
      '<div class="drawer-body" hx-sync="this:replace" hx-disinherit="hx-sync"></div></aside>';
    document.body.append(drawer);
    body = drawer.querySelector(".drawer-body");
    waiting = drawer.querySelector(".drawer-waiting");
    nav = drawer.querySelector(".drawer-nav");
    drawer.addEventListener("click", (e) => {
      if (e.target.closest("[data-close]")) close();
      const step = e.target.closest("[data-step]");
      if (step) go(Number(step.dataset.step));
    });
  }
  const pathOf = (a) => new URL(a.href, location.href).pathname;
  // Les lignes visibles de la liste qui porte ce lien : une par ligne (son premier lien), chaque carte une fois. Une liste du
  // cockpit (.ck-next) se lit d'un bout à l'autre, toutes ses sections à la suite.
  function follow(link) {
    const list = document.documentElement.dataset.interface === "cockpit" && !link.closest(".drawer")
      && (link.closest(".ck-next") || link.closest("[data-filterable], .ck-strips, .ck-lines"));
    const seen = new Set();
    const main = (a) => { const row = a.closest("[data-ticket-card]"); return !row || row.querySelector("a[data-ticket]") === a; };
    trail = list ? [...list.querySelectorAll("a[data-ticket]")].filter((a) => a.checkVisibility() && main(a) && !seen.has(pathOf(a)) && seen.add(pathOf(a))) : [];
    at = trail.findIndex((a) => pathOf(a) === pathOf(link));
  }
  function showPlace() {
    nav.hidden = at < 0 || trail.length < 2;
    drawer.classList.toggle("has-list", !nav.hidden);
    nav.querySelector("span").textContent = `${at + 1} / ${trail.length}`;
    nav.querySelector('[data-step="-1"]').disabled = at <= 0;
    nav.querySelector('[data-step="1"]').disabled = at >= trail.length - 1;
  }
  // Une réponse commencée dans la carte : passer à la voisine l'effacerait.
  const begun = () => [...body.querySelectorAll("textarea, input:not([type=hidden])")].find((el) => el.value !== el.defaultValue || el.checked !== el.defaultChecked);
  function go(step) {
    if (nav.hidden || !trail[at + step]) return;
    const field = begun();
    if (field) return field.focus();
    at += step;
    open(trail[at].getAttribute("href"), true);
    lastFocus = trail[at];  // à la fermeture, on retrouve la ligne qu'on lisait
  }
  function keepWaiting() {
    waiting.querySelectorAll(":scope > :not(.is-opening)").forEach((old) => old.remove());  // parti ou refusé : déjà lu
    waiting.append(...body.querySelectorAll(".base-first.is-opening"));
  }
  function open(url, moving = false) {  // moving : d'une ligne à l'autre, la carte lue reste en place jusqu'à la suivante
    if (!drawer) build();
    keepWaiting();
    const panel = drawer.querySelector(".drawer-panel");
    if (!moving) {
      if (!panel.contains(document.activeElement)) lastFocus = document.activeElement;
      body.innerHTML = '<p class="muted">Chargement…</p>';
    }
    showPlace();
    drawer.hidden = false;
    document.documentElement.classList.add("drawer-open");
    // Le focus va à l'élément [autofocus] du ticket s'il y en a un (bloc agent demandé par la palette), sinon au panneau.
    htmx.ajax("GET", url, { source: body, target: body, swap: "innerHTML" })
      .then(() => {
        if (moving) panel.scrollTop = 0;
        if (!moving || !panel.contains(document.activeElement) || document.activeElement.disabled) (body.querySelector("[autofocus]") || panel).focus();
      },
        () => {});  // réseau coupé (errors.js le dit dans la carte), ou carte remplacée par une autre
  }
  function close() {
    if (!drawer || drawer.hidden) return;
    drawer.hidden = true;
    document.documentElement.classList.remove("drawer-open");
    keepWaiting();
    htmx.trigger(body, "htmx:abort");  // une carte encore en route n'arrive plus
    if (!body.querySelector("form.htmx-request")) body.replaceChildren();  // sauf un envoi en cours, qui attend sa réponse
    // une liste du cockpit se relit toutes les 10 secondes : la ligne lue a pu être remplacée par sa copie
    if (lastFocus && !lastFocus.isConnected && lastFocus.href) lastFocus = [...document.querySelectorAll("a[data-ticket]")].find((a) => a.checkVisibility() && pathOf(a) === pathOf(lastFocus));
    if (lastFocus) lastFocus.focus();
  }
  // Un bloc <details> fermé prend toute la largeur de la carte : seul son bouton (summary) lui appartient.
  // Déplié, son contenu (texte du retour, brief de l'agent) reste à lui : on y lit, on y sélectionne, on y écrit.
  const INTERACTIVE = "a, button, summary, input, select, textarea, label, form, details[open] > :not(summary)";
  document.addEventListener("click", (e) => {
    if (e.button !== 0) return;
    let a = e.target.closest("a[data-ticket]");
    if (!a) {
      const card = e.target.closest("[data-ticket-card]");
      if (!card || e.target.closest(INTERACTIVE) || String(window.getSelection())) return;
      a = card.querySelector("a[data-ticket], a[data-row-link]");
      if (!a) return;
      if (!a.hasAttribute("data-ticket")) {  // lien simple (agent, PR GitHub) : le navigateur applique sa cible
        if (e.metaKey || e.ctrlKey) window.open(a.href, "_blank", "noopener"); else a.click();
        return;
      }
      if (e.metaKey || e.ctrlKey) { window.open(a.href, "_blank", "noopener"); return; }
    }
    if (e.metaKey || e.ctrlKey || e.shiftKey || !window.htmx) return;
    e.preventDefault();
    follow(a);
    open(a.getAttribute("href"));
    if (!a.closest(".drawer")) lastFocus = a;  // la ligne d'où l'on vient, même si le clic visait la carte à côté du lien
  });
  // Menu « Me le rappeler » d'une fiche (cloche) : un clic ailleurs le referme.
  document.addEventListener("click", (e) => {
    document.querySelectorAll("details.remind-menu[open]").forEach((m) => { if (!m.contains(e.target)) m.open = false; });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") close();
    const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (!step || !drawer || drawer.hidden || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || e.target.closest("input, textarea, select, [contenteditable]")) return;
    if (e.target.matches("[tabindex='0']") && e.target.scrollWidth > e.target.clientWidth) return;  // texte large : les flèches le font défiler
    e.preventDefault();
    go(step);
  });
})();
