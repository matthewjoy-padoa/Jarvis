// Bloc-notes flottant : bouton [data-notes-open] (ou touche « n » hors d'un champ) ; Échap ou la croix ferment.
// Le contenu est relu à chaque ouverture (/perso/notes) ; chaque zone s'enregistre seule (htmx, comme sur la fiche).
(function () {
  const panel = document.getElementById("notes"), body = document.getElementById("notes-body");
  const fab = document.querySelector("[data-notes-open]");
  if (!panel || !body || !fab) return;
  function open() {
    panel.hidden = false;
    fab.setAttribute("aria-expanded", "true");
    document.documentElement.classList.add("notes-open");
    body.addEventListener("htmx:afterSwap", () => { const first = body.querySelector("textarea"); if (first) first.focus(); }, { once: true });
    htmx.trigger(body, "notes-open");
  }
  function close() {
    panel.hidden = true;
    fab.setAttribute("aria-expanded", "false");
    document.documentElement.classList.remove("notes-open");
    fab.focus();
  }
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-notes-open]")) panel.hidden ? open() : close();
    else if (e.target.closest("[data-notes-close]")) close();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !panel.hidden && panel.contains(e.target)) { e.stopPropagation(); close(); return; }
    const field = e.target.closest && e.target.closest("input, textarea, select, [contenteditable]");
    if (field || e.metaKey || e.ctrlKey || e.altKey || e.key !== "n") return;
    if (document.documentElement.matches(".palette-open, .drawer-open, .term-open")) return;
    e.preventDefault();
    panel.hidden ? open() : close();
  });
  // To-do list (_todo.html) : chaque action renvoie la liste, qui se remplace elle-même. La même liste peut être affichée
  // deux fois (ici et sur la fiche) : l'autre copie reçoit la même réponse. Si l'enregistrement échoue (Jarvis injoignable,
  // erreur), la case revient comme avant ; le message, lui, vient d'errors.js, comme pour toute action qui écrit.
  const todoBox = (elt) => elt?.closest?.(".todo-box");
  document.addEventListener("htmx:beforeRequest", (e) => {
    const box = todoBox(e.detail.elt);
    if (!box) return;
    document.querySelectorAll(".todo-box").forEach((other) => {
      if (other !== box && other.dataset.todoSlug === box.dataset.todoSlug) other.dataset.todoStale = "1";
    });
  });
  document.addEventListener("htmx:afterRequest", (e) => {
    // État d'enregistrement commun : un seul par zone (le panneau, le bloc « Mes notes » de la fiche), pour les notes et
    // les to-do lists qu'elle contient ([data-save-scope] → [data-save-status]) : « Enregistré », discret, qui s'efface
    // (CSS) ; les échecs y sont écrits par errors.js. Une liste remplacée n'est plus dans la page : htmx envoie alors cet
    // événement au premier parent encore présent (e.target), qui est dans la zone.
    const status = e.target.closest?.("[data-save-scope]")?.querySelector("[data-save-status]");
    if (status && e.detail.successful && (e.detail.requestConfig?.verb || "get").toLowerCase() !== "get") {
      status.className = "save-status";
      void status.offsetWidth;  // relance l'effacement à chaque enregistrement
      status.className = "save-status ok";
      status.textContent = "Enregistré";
      status.removeAttribute("title");
    }
    // To-do list, repérée par son adresse (sa copie dans l'autre zone, case remise après un échec).
    if (!(e.detail.pathInfo?.requestPath || "").startsWith("/perso/todo")) return;
    const stale = document.querySelectorAll(".todo-box[data-todo-stale]");
    if (e.detail.successful) {
      if (!stale.length) return;
      const tpl = document.createElement("template");
      tpl.innerHTML = e.detail.xhr.responseText;
      const fresh = tpl.content.querySelector(".todo-box");
      if (!fresh) return;
      fresh.querySelectorAll("[autofocus]").forEach((el) => el.removeAttribute("autofocus"));  // le curseur reste où il est
      stale.forEach((other) => {
        const copy = fresh.cloneNode(true);
        other.replaceWith(copy);
        htmx.process(copy);
      });
      return;
    }
    stale.forEach((other) => delete other.dataset.todoStale);
    if (todoBox(e.detail.elt) && e.detail.elt.matches("input[type=checkbox]")) e.detail.elt.checked = !e.detail.elt.checked;
  });
  // Notes. Chaque zone porte l'empreinte du texte qu'elle a lu (data-empreinte), envoyée avec l'enregistrement : si la note
  // a changé ailleurs depuis (autre onglet, autre appareil), Jarvis garde les deux textes et renvoie celui à mettre devant
  // ({avant}). La même note peut être affichée deux fois (ici et sur la fiche) : même texte, même empreinte.
  const NOTES = "textarea[hx-post^='/perso/note']";
  const copies = (url) => [...document.querySelectorAll(NOTES)].filter((area) => area.getAttribute("hx-post") === url);
  const saved = new WeakMap();  // dernier texte enregistré de chaque zone (au départ : celui de la page)
  const typed = (area) => area.value !== (saved.has(area) ? saved.get(area) : area.defaultValue);
  const busy = new Map();  // adresse → zone à renvoyer une fois l'enregistrement en cours fini (null : aucune)
  document.addEventListener("input", (e) => {
    if (!e.target.matches?.(NOTES)) return;
    copies(e.target.getAttribute("hx-post")).forEach((other) => {
      if (other === e.target) return;
      other.value = e.target.value;
      other.dataset.empreinte = e.target.dataset.empreinte;
    });
  });
  document.addEventListener("htmx:configRequest", (e) => {
    if (e.detail.elt.matches?.(NOTES)) e.detail.parameters.empreinte = e.detail.elt.dataset.empreinte;
  });
  // Un seul enregistrement à la fois par note : le suivant attend la nouvelle empreinte, sinon la page se croirait en
  // conflit avec elle-même.
  document.addEventListener("htmx:beforeRequest", (e) => {
    const area = e.detail.elt, xhr = e.detail.xhr;
    if (!area.matches?.(NOTES)) return;
    const url = area.getAttribute("hx-post"), sent = area.value;
    if (busy.has(url)) { busy.set(url, area); e.preventDefault(); return; }
    busy.set(url, null);
    xhr.addEventListener("loadend", () => {
      const again = busy.get(url), mark = xhr.status >= 200 && xhr.status < 300 && xhr.getResponseHeader("X-Note-Empreinte");
      busy.delete(url);
      if (mark) {
        const before = xhr.status === 200 ? JSON.parse(xhr.responseText).avant : "", now = area.value;
        // Une copie relue entre-temps avec un autre texte garde son ancienne empreinte : les deux textes seront réunis.
        new Set([area, ...copies(url).filter((other) => other.value === now)]).forEach((zone) => {
          zone.dataset.empreinte = mark;
          saved.set(zone, before + sent);
          if (before) putBefore(zone, before);
        });
      }
      if (again?.isConnected) htmx.trigger(again, "change");
    });
  });
  function putBefore(area, before) {
    const from = area.selectionStart, to = area.selectionEnd;
    area.value = before + area.value;
    area.setSelectionRange(from + before.length, to + before.length);  // le curseur reste sur le même mot
    const status = area.closest("[data-save-scope]")?.querySelector("[data-save-status]");
    if (!status) return;
    status.className = "save-status both";
    status.textContent = "Modifiée aussi ailleurs : les deux textes sont gardés";
    status.title = "Le texte enregistré par l'autre page est en haut de la note, le tien en dessous.";
  }
  // Page qui revient au premier plan : une note sans frappe en attente se met à jour si elle a changé ailleurs.
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    new Set([...document.querySelectorAll(NOTES)].map((area) => area.getAttribute("hx-post"))).forEach(async (url) => {
      const seen = new Map(copies(url).map((area) => [area, area.dataset.empreinte]));
      try {
        const answer = await fetch(url), mark = answer.headers.get("X-Note-Empreinte");
        if (!answer.ok || !mark) return;
        const text = (await answer.json()).texte;
        if (busy.has(url)) return;
        copies(url).forEach((area) => {
          // Frappe en attente, déjà à jour, ou enregistrée pendant la lecture (réponse dépassée) : on n'y touche pas.
          if (typed(area) || area.dataset.empreinte === mark || area.dataset.empreinte !== seen.get(area)) return;
          area.value = text;
          area.dataset.empreinte = mark;
          saved.set(area, text);
        });
      } catch (err) { /* Jarvis injoignable : la note reste telle quelle, l'enregistrement le dira */ }
    });
  });
})();
