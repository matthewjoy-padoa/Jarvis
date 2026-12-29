// Enregistrements ratés. Une action htmx qui écrit (POST : note tapée, rappel, épingle, tâche, lancement…) et échoue
// — Jarvis injoignable, ou réponse en erreur — ne remplace rien : sans ce script, on croit que c'est fait. Le message
// va dans la zone de résultat de l'action (hx-target qui ne contient pas l'élément : .dag-out, #…-out), sinon juste après
// le formulaire ou le bouton. Notes et to-do lists : « Non enregistré », court, dans leur état commun ([data-save-scope] →
// [data-save-status], voir notes.js), la raison au survol.
// Il disparaît au prochain essai. Les rafraîchissements en fond (GET) restent silencieux ; une carte ou un panneau qu'on
// vient d'ouvrir et qui n'arrive pas le dit à sa place, avec « Réessayer » (sinon : « Chargement… » pour toujours).
(function () {
  const writes = (e) => (e.detail.requestConfig?.verb || "get").toLowerCase() !== "get";
  // Où écrire le message de cette action : [conteneur, avant quel nœud (null : à la fin), zone de résultat à vider ?].
  function spot(elt, target) {
    if (target && target.isConnected && target !== elt && !target.contains(elt)) return [target, null, true];
    const after = elt.closest("form") || elt;
    return [after.parentNode, after.nextSibling, false];
  }
  function clear(elt, target) {
    const [where] = spot(elt, target);
    where?.querySelectorAll(":scope > .request-error").forEach((p) => p.remove());
  }
  function reason(xhr) {
    if (!xhr || !xhr.status) return "Non pris en compte : Jarvis ne répond pas. Réessaie dans un instant.";
    let detail = "";
    try { detail = JSON.parse(xhr.responseText).detail; } catch (err) { /* réponse HTML ou vide */ }
    return typeof detail === "string" && detail
      ? `Non pris en compte : ${detail}.`.replace(/\.\.$/, ".")
      : `Non pris en compte : Jarvis a répondu par une erreur (${xhr.status}). Recharge la page.`;
  }
  // Vide une zone de résultat, sauf d'un DAG qui attend l'ouverture de la base (_base_first.html) : l'effacer l'annulerait.
  const empty = (zone) => [...zone.childNodes].forEach((old) => { if (!old.matches?.(".is-opening")) old.remove(); });
  document.addEventListener("htmx:beforeRequest", (e) => {
    if (!writes(e)) return;
    const { elt, target } = e.detail;
    // [data-results] : zone partagée par plusieurs boutons, chaque réponse s'y ajoute (hx-swap="beforeend") ; la précédente s'en va
    if (target?.matches("[data-results]") && !target.contains(elt)) empty(target);
    clear(elt, target);
  });
  document.addEventListener("htmx:afterRequest", (e) => {
    if (e.detail.successful || !writes(e) || !e.detail.elt?.isConnected) return;
    const status = e.detail.elt.closest("[data-save-scope]")?.querySelector("[data-save-status]");
    if (status) {
      status.className = "save-status ko";
      status.textContent = "Non enregistré";
      status.title = reason(e.detail.xhr);
      return;
    }
    const [where, before, output] = spot(e.detail.elt, e.detail.target);
    if (!where) return;
    if (output) empty(where);  // zone de résultat : le message remplace l'ancien résultat
    else where.querySelectorAll(":scope > .request-error").forEach((p) => p.remove());
    const p = document.createElement("p");
    p.className = "result ko request-error";
    p.setAttribute("role", "alert");
    p.textContent = reason(e.detail.xhr);
    where.insertBefore(p, before);
  });

  const PANELS = ".drawer-body, #claude-body, #notes-body, #todo-body";
  function unread(e) {
    const { target, xhr, requestConfig } = e.detail;
    if (writes(e) || !target?.matches?.(PANELS)) return;
    const p = document.createElement("p"), again = document.createElement("button");
    p.className = "result ko request-error";
    p.setAttribute("role", "alert");
    p.textContent = xhr?.status ? `Impossible de charger : Jarvis a répondu par une erreur (${xhr.status}). ` : "Impossible de charger : Jarvis ne répond pas. ";
    again.type = "button";
    again.className = "secondary";
    again.textContent = "Réessayer";
    again.addEventListener("click", () => htmx.ajax("GET", requestConfig.path, { source: target, target, swap: "innerHTML" }).catch(() => {}));
    p.append(again);
    target.replaceChildren(p);
  }
  document.addEventListener("htmx:responseError", unread);
  document.addEventListener("htmx:sendError", unread);

  // Message envoyé à Claude, la page s'en va (HX-Redirect, HX-Refresh) : d'ici là, une seconde Entrée ouvrirait un second agent.
  // Pendant l'envoi lui-même, c'est hx-sync="this:drop" sur le formulaire. Levé après quelques secondes : la page a pu rester.
  document.addEventListener("htmx:beforeRequest", (e) => { if (e.detail.elt.matches?.("form[data-leaving]")) e.preventDefault(); });
  document.addEventListener("htmx:afterRequest", (e) => {
    const { elt, xhr } = e.detail;
    if (!elt?.matches?.("form") || !(xhr.getResponseHeader("HX-Redirect") || xhr.getResponseHeader("HX-Refresh"))) return;
    elt.dataset.leaving = "";
    setTimeout(() => delete elt.dataset.leaving, 5000);
  });
})();

// ⌘ Entrée (ou Ctrl Entrée) dans le texte d'un formulaire [data-send-on-enter] l'envoie, comme dans une messagerie :
// « Nouvel agent » et « Continuer ». Écouteur délégué : il vaut aussi pour un formulaire arrivé par htmx.
document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || !(e.metaKey || e.ctrlKey)) return;
  const area = e.target.closest && e.target.closest("[data-send-on-enter] textarea");
  if (area) { e.preventDefault(); if (!e.repeat) area.form.requestSubmit(); }
});
