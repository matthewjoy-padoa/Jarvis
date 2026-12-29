// Fenêtre « Modifier » des liens du client (_client_links.html) : une ligne vide attend toujours en bas de la liste ; « × » retire une
// ligne, enregistrée avec le reste ; « Annuler » ou Échap rend la liste d'avant.
(() => {
  const EMPTY = (row) => ![...row.querySelectorAll("input:not([type=hidden])")].some((i) => i.value.trim());
  const spare = (list) => { if (![...list.children].some(EMPTY)) list.append(list.parentNode.querySelector("[data-blank]").content.firstElementChild.cloneNode(true)); };
  document.addEventListener("input", (e) => { const list = e.target.closest(".ck-lnk-dialog ul"); if (list) spare(list); });
  document.addEventListener("click", (e) => {
    const box = e.target.closest(".ck-lnk");
    if (!box) return;
    const drop = e.target.closest(".ck-lnk-drop");
    if (drop) {
      const row = drop.closest("li"), list = row.parentNode, next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      spare(list);
      (next?.isConnected ? next : list.lastElementChild).querySelector("[name=label]").focus();
    }
    if (e.target.closest("[data-lnk-cancel]")) box.querySelector("dialog").close();
  });
  document.addEventListener("close", (e) => {  // fermée sans enregistrer : la prochaine ouverture repart de ce qui est enregistré
    if (!e.target.matches?.(".ck-lnk-dialog")) return;
    e.target.querySelector("ul").replaceChildren(e.target.querySelector("[data-saved]").content.cloneNode(true));
    e.target.querySelector(".result")?.remove();
  }, true);
})();
