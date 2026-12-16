// Volet « Ma todo » du cockpit : icône [data-todo-open] de la barre (ou touche « t » hors d'un champ) ; Échap ou la croix
// ferment. Le contenu est relu à chaque ouverture (/ma-todo, _todo_panel.html), sur le client en cours.
(function () {
  const panel = document.getElementById("todo"), body = document.getElementById("todo-body");
  const button = document.querySelector("[data-todo-open]");
  if (!panel || !body || !button) return;
  function open() {
    panel.hidden = false;
    button.setAttribute("aria-expanded", "true");
    htmx.trigger(body, "todo-open");
  }
  function close() {
    panel.hidden = true;
    button.setAttribute("aria-expanded", "false");
    button.focus();
  }
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-todo-open]")) panel.hidden ? open() : close();
    else if (e.target.closest("[data-todo-close]")) close();
  });
  document.addEventListener("keydown", (e) => {
    // Une fenêtre ouverte par-dessus (ticket, recherche, console) : Échap la ferme elle, et « t » lui appartient.
    if (document.documentElement.matches(".palette-open, .drawer-open, .term-open")) return;
    if (e.key === "Escape" && !panel.hidden) { close(); return; }
    const field = e.target.closest && e.target.closest("input, textarea, select, [contenteditable]");
    if (field || e.metaKey || e.ctrlKey || e.altKey || e.key !== "t") return;
    e.preventDefault();
    panel.hidden ? open() : close();
  });
})();
