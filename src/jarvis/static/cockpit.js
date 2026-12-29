// Écran d'un client (cockpit) : le bouton « Lancer », et une autorisation demandée pendant qu'on lit.
(() => {
  // « Lancer » : le bouton dit « En cours » dès le clic. Réponse vide : le DAG est parti, la liste se relit aussitôt avec sa
  // ligne. Sinon (refus, erreur), le texte s'affiche et le bouton redevient « Lancer ».
  let launchedAt = 0;
  const launcher = (e) => e.target.matches?.(".ck-relaunch") ? e.target.querySelector("button") : null;
  document.addEventListener("htmx:beforeRequest", (e) => {
    const button = launcher(e);
    if (!button) return;
    launchedAt = Date.now();
    button.dataset.idle = button.textContent;
    button.textContent = "En cours";
    button.classList.replace("secondary", "ck-going");
  });
  document.addEventListener("htmx:afterRequest", (e) => {
    const button = launcher(e);
    if (!button?.dataset.idle || (e.detail.successful && !e.detail.xhr.responseText.trim())) return;
    button.textContent = button.dataset.idle;
    delete button.dataset.idle;
    button.classList.replace("ck-going", "secondary");
  });

  // Une autorisation arrivée après l'ouverture de l'écran se pose en bas, par-dessus (is-arriving) : dans la liste, elle
  // pousserait la ligne qu'on allait cliquer. Déjà là à l'ouverture, elle est à sa place, en tête de « On t'attend ».
  const asks = () => [...document.querySelectorAll("#ck-asks .ck-ask")];
  const known = new Set(asks().map((ask) => ask.dataset.ask));
  document.addEventListener("htmx:afterSwap", () => {
    const wait = document.querySelector(".ck-wait");
    if (!wait) return;
    asks().forEach((ask) => ask.classList.toggle("is-arriving", !known.has(ask.dataset.ask)));
    wait.querySelector("[data-ck-waiting]").textContent = wait.querySelectorAll(".ck-strip").length;
  });
  // « Injections » relue sous la souris, ou juste après un lancement : les lignes déjà là gardent leur place. Le tri du
  // serveur (ce qui coince ou tourne d'abord) reprend à une relecture suivante.
  // Les groupes, eux, gardent l'ordre de l'orchestrator : rien à retenir.
  let order = [];
  const lines = (box) => [...box.querySelectorAll(":scope > .ck-lines:only-of-type > .ck-line:not(.ck-grp)")];
  const name = (line) => line.querySelector(".ck-line-text a")?.textContent;
  document.addEventListener("htmx:beforeSwap", (e) => {
    if (e.target.id !== "ck-next-injections") return;
    order = [];
    if (!e.detail.shouldSwap) return;  // rien de neuf, ou bloc en main (calm.js)
    const held = Date.now() - launchedAt < 8000 || e.target.closest(".ck-next-scroll").matches(":hover, :focus-within");
    if (held) order = lines(e.target).map(name);
  });
  document.addEventListener("htmx:afterSwap", () => {
    const box = order.length && document.getElementById("ck-next-injections"), found = box ? lines(box) : [];
    const wanted = [...new Set([...order.map((title) => found.find((line) => name(line) === title)).filter(Boolean), ...found])];
    order = [];
    if (wanted.every((line, i) => line === found[i])) return;
    const focused = document.activeElement;
    found[0].parentElement.prepend(...wanted);
    if (document.activeElement !== focused) focused.focus({ preventScroll: true });  // une ligne déplacée perd le focus
  });
  // Changer d'environnement, de jalon ou « Moi / Tous » recharge l'écran : il se rouvre là où on lisait.
  const place = "ck-place";
  document.addEventListener("click", (e) => {
    if (e.target.closest(".ck-client-page a[data-view]")) sessionStorage.setItem(place, scrollY);
  });
  scrollTo(0, sessionStorage.getItem(place) ?? scrollY);
  sessionStorage.removeItem(place);
  // « Continuer » accepté : la liste relue ne montre plus l'enchaînement, le message a servi. Un refus reste, lui.
  document.addEventListener("htmx:afterSettle", (e) => {
    const out = { "ck-next-actions": "#ck-wait-out", "ck-running": "#ck-running-out" }[e.target.id];
    if (out) document.querySelectorAll(`${out} > .result.ok`).forEach((done) => done.remove());
  });
})();
