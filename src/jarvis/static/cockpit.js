// Écran d'un client (cockpit) : le bouton au bout d'une ligne d'injection suit la liste « En cours », relue toutes les
// 5 secondes (_cockpit_running.html). data-running de la liste : les ressources dont un DAG tourne d'après Airflow.
// Chaque ligne porte ses deux boutons (data-ck-line : ses ressources), « En cours » et « Lancer » ; un seul est montré.
// Sans cela, le bouton gardait l'état du chargement de l'écran : « En cours » longtemps après la fin du DAG.
(() => {
  function sync(list) {
    const running = new Set((list.dataset.running || "").split(" ").filter(Boolean));
    document.querySelectorAll("[data-ck-line]").forEach((button) => {
      const busy = button.dataset.ckLine.split(" ").some((resource) => running.has(resource));
      button.hidden = button.classList.contains("ck-running") !== busy;
    });
  }
  document.addEventListener("htmx:afterSettle", (e) => {
    if (e.target.id !== "ck-running") return;
    sync(e.target);
    // « Continuer » accepté : la liste relue montre l'enchaînement reparti, le message a servi. Un refus reste, lui.
    document.querySelectorAll("#ck-running-out > .result.ok").forEach((done) => done.remove());
  });

  // « Lancer » au bout d'une ligne ou d'un groupe : le bouton dit « En cours » dès le clic. Réponse vide : le DAG est parti.
  // Sinon (refus, erreur), le texte s'affiche et le bouton redevient « Lancer ».
  const launcher = (e) => e.target.matches?.(".ck-relaunch, .ck-group-run") ? e.target : null;
  document.addEventListener("htmx:beforeRequest", (e) => {
    const button = launcher(e)?.querySelector("button");
    if (!button) return;
    button.dataset.idle = button.innerHTML;
    button.textContent = "En cours";
    button.classList.replace("ck-run", "ck-running");
  });
  document.addEventListener("htmx:afterRequest", (e) => {
    const form = launcher(e), button = form?.querySelector("button[data-idle]");
    if (!button) return;
    const gone = e.detail.successful && !e.detail.xhr.responseText.trim();
    if (gone && form.matches(".ck-relaunch")) return;  // sa liste se relit aussitôt, avec la ligne du DAG en cours
    button.innerHTML = button.dataset.idle;
    delete button.dataset.idle;
    button.classList.replace("ck-running", "ck-run");
    if (gone) {  // un groupe : « En cours » prend la place du bouton jusqu'à la fin du DAG (sync, plus haut)
      form.hidden = true;
      form.closest(".ck-row").querySelector(".ck-group-busy").hidden = false;
    }
  });
})();
