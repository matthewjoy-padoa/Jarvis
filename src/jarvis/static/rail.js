// Menu de gauche du cockpit sur téléphone : « Menu » l'ouvre par-dessus la page, Échap (calm.js), un lien ou un écran redevenu large le
// ferment ; « Claude », en bas de l'écran, ouvre le même panneau que le bouton du menu.
(() => {
  const root = document.documentElement, button = document.querySelector("[data-rail-open]");
  if (!button) return;
  const show = (on) => { root.classList.toggle("rail-open", on); button.setAttribute("aria-expanded", String(on)); };
  button.addEventListener("click", () => show(!root.classList.contains("rail-open")));
  document.getElementById("rail-body").addEventListener("click", (e) => {
    if (e.target.closest("[data-palette-open], [data-claude-open], [data-todo-open], [data-notes-open], [data-console-open], a[data-ticket]")) show(false);
  });
  matchMedia("(min-width: 861px)").addEventListener("change", () => show(false));
  document.querySelector(".ck-route-more")?.addEventListener("click", (e) => {
    const route = e.target.closest(".ck-route");
    route.classList.add("is-open");
    route.querySelector("li a").focus();
  });
  document.querySelector("[data-claude-tab]")?.addEventListener("click", () => document.querySelector("[data-claude-open]")?.click());
})();
// Tableau de plus de trois colonnes sur téléphone (mobile.css, .is-stacked) : chaque valeur porte le nom de sa colonne, celle au texte le
// plus long fait le titre de la ligne. Refait quand htmx apporte un tableau.
(() => {
  const label = (scope) => scope.querySelectorAll("main table:has(thead):not(.is-stacked, .md table), .drawer table:has(thead):not(.is-stacked, .md table)").forEach((table) => {
    const heads = [...table.tHead.rows[0].cells].map((th) => th.textContent.trim()), rows = [...table.tBodies].flatMap((body) => [...body.rows]);
    if (heads.length < 4) return;
    const length = heads.map((_, i) => rows.reduce((sum, row) => sum + (row.cells[i]?.textContent.trim().length || 0), 0)), title = length.indexOf(Math.max(...length));
    table.classList.add("is-stacked");
    rows.forEach((row) => row.cells.length === heads.length && [...row.cells].forEach((td, i) => {
      td.classList.toggle("is-title", i === title);
      td.classList.toggle("is-blank", !td.textContent.trim() && !td.querySelector("button, input, svg, img"));
      if (i !== title && heads[i].length > 1) td.dataset.th = heads[i];
    }));
  });
  label(document);
  document.addEventListener("htmx:afterSettle", () => label(document));
})();
