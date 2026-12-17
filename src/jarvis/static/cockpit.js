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
  document.addEventListener("htmx:afterSettle", (e) => { if (e.target.id === "ck-running") sync(e.target); });
})();
