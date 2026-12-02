// Plaquettes de prévention (fiche d'un client, _plaquettes.html) : glisser-déposer des fichiers du Mac vers Jarvis.
// On glisse le CSV et les PDF, un dossier ou un zip sur la zone (ou on clique pour les choisir) : ils partent d'un coup à
// l'adresse de la zone (data-brochures-drop), avec une barre d'avancement, puis le bloc est remplacé par la réponse.
// Écoutes posées sur le document : le bloc est rechargé par htmx, la zone change à chaque dépôt.
(function () {
  const zoneOf = (e) => e.target instanceof Element && e.target.closest("[data-brochures-drop]");

  // Fichiers d'un dépôt, dossiers glissés compris (parcourus en entier). Les entrées se demandent tout de suite : le
  // navigateur vide le dépôt dès que l'événement est fini.
  async function dropped(transfer) {
    const entries = [...transfer.items].map((item) => item.webkitGetAsEntry && item.webkitGetAsEntry()).filter(Boolean);
    if (!entries.length) return [...transfer.files];
    const files = [];
    const walk = async (entry) => {
      if (entry.isFile) return files.push(await new Promise((ok, ko) => entry.file(ok, ko)));
      const reader = entry.createReader();
      for (;;) {  // readEntries rend les entrées par paquets : jusqu'au paquet vide
        const batch = await new Promise((ok, ko) => reader.readEntries(ok, ko));
        if (!batch.length) break;
        for (const child of batch) await walk(child);
      }
    };
    for (const entry of entries) await walk(entry);
    return files;
  }

  function send(zone, files) {
    const state = zone.querySelector("[data-drop-state]"), bar = zone.querySelector(".brochures-progress");
    const say = (text, failed) => { state.textContent = text; zone.classList.toggle("is-failed", !!failed); };
    files = files.filter((f) => !f.name.startsWith("."));
    if (!files.length) return say("Aucun fichier dans ce dépôt.", true);
    if (zone.classList.contains("is-sending")) return;
    const body = new FormData();
    files.forEach((f) => body.append("fichiers", f, f.name));
    const request = new XMLHttpRequest();
    const done = (text, failed) => { zone.classList.remove("is-sending"); bar.hidden = true; say(text, failed); };
    request.open("POST", zone.dataset.brochuresDrop);
    request.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      bar.firstElementChild.style.width = Math.round((e.loaded / e.total) * 100) + "%";
      say(e.loaded < e.total ? `Envoi de ${files.length} fichier${files.length > 1 ? "s" : ""} · ${Math.round((e.loaded / e.total) * 100)} %` : "Jarvis range les fichiers…");
    };
    request.onerror = () => done("Envoi interrompu : Jarvis n'a pas répondu. Réessaie.", true);
    request.onload = () => {
      const block = document.getElementById("plaquettes");
      if (request.status !== 200 || !block) return done(request.status === 403 ? "Refusé : le dépôt n'est possible qu'en local (transfert de port)." : `Dépôt refusé (${request.status}).`, true);
      block.outerHTML = request.responseText;
      window.htmx && window.htmx.process(document.getElementById("plaquettes"));
    };
    zone.classList.add("is-sending");
    bar.hidden = false;
    bar.firstElementChild.style.width = "0";
    say(`Envoi de ${files.length} fichier${files.length > 1 ? "s" : ""}…`);
    request.send(body);
  }

  document.addEventListener("dragover", (e) => {
    const zone = zoneOf(e);
    if (!zone) return;
    e.preventDefault();  // sans ça, le navigateur ouvrirait le fichier à la place de la page
    zone.classList.add("is-over");
  });
  document.addEventListener("dragleave", (e) => {
    const zone = zoneOf(e);
    if (zone && !zone.contains(e.relatedTarget)) zone.classList.remove("is-over");
  });
  document.addEventListener("drop", async (e) => {
    const zone = zoneOf(e);
    if (!zone) return;
    e.preventDefault();
    zone.classList.remove("is-over");
    send(zone, await dropped(e.dataTransfer));
  });
  document.addEventListener("change", (e) => {
    const zone = zoneOf(e);
    if (zone && e.target.matches("input[type=file]")) send(zone, [...e.target.files]);
  });
})();
