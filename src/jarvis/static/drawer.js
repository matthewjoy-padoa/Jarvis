// Fenêtre de détail des tickets : un lien [data-ticket] s'ouvre dans une fenêtre centrée (htmx) au lieu de changer de page.
// Toute la carte (ou ligne) [data-ticket-card] est cliquable : elle ouvre le lien [data-ticket] qu'elle contient (ou, à défaut,
// son lien [data-row-link], ex. une PR GitHub, avec la cible de ce lien : nouvel onglet), sauf si le
// clic vise un autre élément interactif (lien, bouton, bloc dépliable, champ) ou sélectionne du texte.
// Ctrl/Cmd-clic : nouvel onglet. Échap, la croix ou le fond ferment la fenêtre, et la vident : ses morceaux relus s'arrêtent.
// Un lancement qui attend l'ouverture de la base (_base_first.html) survit à la fermeture et à une autre carte : il passe
// au-dessus de la carte (.drawer-waiting), où il part et dit son résultat.
// « Lancer le jalon » (form[data-closes]) ferme la fenêtre dès le clic. C'est parti (évènement ck-lance, main._gone) : elle reste
// fermée, et le résultat se lit en tête de « En cours ». Sinon (refus, base à ouvrir, réseau coupé) elle revient, avec la raison.
(function () {
  let drawer, body, waiting, lastFocus, launching;
  function build() {
    drawer = document.createElement("div");
    drawer.className = "drawer modal";
    drawer.hidden = true;
    drawer.innerHTML = '<div class="drawer-backdrop" data-close></div>' +
      '<aside class="drawer-panel" role="dialog" aria-modal="true" aria-label="Détail du ticket" tabindex="-1">' +
      '<button type="button" class="drawer-close secondary" data-close aria-label="Fermer">✕</button>' +
      '<div class="drawer-waiting dag-out" role="status"></div>' +
      // une carte demandée remplace celle qui arrivait encore ; ce qu'elle contient garde ses propres règles (hx-disinherit)
      '<div class="drawer-body" hx-sync="this:replace" hx-disinherit="hx-sync"></div></aside>';
    document.body.append(drawer);
    body = drawer.querySelector(".drawer-body");
    waiting = drawer.querySelector(".drawer-waiting");
    drawer.addEventListener("click", (e) => { if (e.target.closest("[data-close]")) close(); });
  }
  function keepWaiting() {
    waiting.querySelectorAll(":scope > :not(.is-opening)").forEach((old) => old.remove());  // parti ou refusé : déjà lu
    waiting.append(...body.querySelectorAll(".base-first.is-opening"));
  }
  function show(visible) {
    drawer.hidden = !visible;
    document.documentElement.classList.toggle("drawer-open", visible);
  }
  function open(url) {
    if (!drawer) build();
    keepWaiting();
    lastFocus = document.activeElement;
    launching = null;  // sa carte n'est plus là : rien à faire revenir
    body.innerHTML = '<p class="muted">Chargement…</p>';
    show(true);
    // Le focus va à l'élément [autofocus] du ticket s'il y en a un (bloc agent demandé par la palette), sinon au panneau.
    htmx.ajax("GET", url, { source: body, target: body, swap: "innerHTML" })
      .then(() => (body.querySelector("[autofocus]") || drawer.querySelector(".drawer-panel")).focus(),
        () => {});  // réseau coupé (errors.js le dit dans la carte), ou carte remplacée par une autre
  }
  function close() {
    if (!drawer || drawer.hidden) return;
    show(false);
    clear();
    if (lastFocus) lastFocus.focus();
  }
  function clear() {
    keepWaiting();
    htmx.trigger(body, "htmx:abort");  // une carte encore en route n'arrive plus
    if (!body.querySelector("form.htmx-request")) body.replaceChildren();  // sauf un envoi en cours, qui attend sa réponse
  }
  document.addEventListener("htmx:beforeSend", (e) => {
    if (!body?.contains(e.target) || !e.target.matches("form[data-closes]")) return;
    launching = e.target;
    show(false);
    if (lastFocus) lastFocus.focus();  // maintenant, et plus à la réponse : on écrit peut-être déjà ailleurs
  });
  document.addEventListener("ck-lance", (e) => {
    if (!body?.contains(e.target)) return;  // parti de .drawer-waiting : la carte ouverte dessous n'y est pour rien
    launching = null;
    const card = body.firstElementChild;
    setTimeout(() => {  // une fois la réponse écrite dans la carte
      if (body.firstElementChild !== card) return;  // une autre carte a pris la place
      const said = body.querySelector("form[data-closes] + .dag-out > .result");
      if (said) document.getElementById("ck-running-out")?.append(said);
      if (drawer.hidden) clear(); else close();  // encore ouverte : partie d'un bouton de « base à ouvrir »
    });
  });
  document.addEventListener("htmx:afterRequest", (e) => {
    if (!launching || e.target !== launching) return;
    launching = null;
    show(true);
  });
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
    open(a.getAttribute("href"));
  });
  // Menu « Me le rappeler » d'une fiche (cloche) : un clic ailleurs le referme.
  document.addEventListener("click", (e) => {
    document.querySelectorAll("details.remind-menu[open]").forEach((m) => { if (!m.contains(e.target)) m.open = false; });
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
})();
