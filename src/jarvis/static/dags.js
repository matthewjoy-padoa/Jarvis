// Page « Tous les DAGs » (dags.html) : filtres et recherche sur la liste, et enchaînement des DAGs cochés, dans l'ordre
// des coches. Le lancement d'un DAG seul est celui de dag.js (un clic, aperçu seulement pour la prod) ; ici, sa ligne dit « En cours ».
(function () {
  const root = document.querySelector("[data-dags]");
  if (!root) return;
  const rows = [...root.querySelectorAll("[data-dg-row]")];
  if (!rows.length) return;
  const search = root.querySelector("[data-dg-search]"), shown = root.querySelector("[data-dg-shown]"), none = root.querySelector("[data-dg-none]");
  const fold = (text) => text.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();

  // --- Filtres : un choix par famille (type, dernier run, jalon), plus la recherche ; null : tous. -----------------
  const picked = { kind: null, state: null, milestone: null };
  function apply() {
    const words = fold(search.value).split(/\s+/).filter(Boolean);
    let count = 0;
    rows.forEach((row) => {
      const text = fold(row.dataset.text);
      const keep = Object.entries(picked).every(([key, value]) => value === null || row.dataset[key] === value) && words.every((w) => text.includes(w));
      row.hidden = !keep;
      count += keep;
    });
    shown.textContent = count;
    none.hidden = count > 0;
  }
  root.addEventListener("click", (e) => {
    const facet = e.target.closest("[data-dg-facet]");
    if (!facet) return;
    const key = facet.dataset.dgFacet;
    picked[key] = "all" in facet.dataset ? null : facet.dataset.value;
    root.querySelectorAll(`[data-dg-facet="${key}"]`).forEach((b) => b.classList.toggle("active", b === facet));
    apply();
  });
  search.addEventListener("input", apply);

  // --- États en direct : le dernier run de chaque DAG, relu dans Airflow toutes les dix secondes (page visible seulement) :
  // l'état de la ligne et son bouton, et les compteurs du filtre « Dernier run ». ---------------------------------------------
  const DOTS = JSON.parse(root.dataset.dots), SENT = 30000;  // SENT : le temps qu'Airflow montre un DAG tout juste lancé
  async function refreshStates() {
    if (document.hidden || !root.dataset.states) return;
    let states;
    try { states = await (await fetch(root.dataset.states, { headers: { Accept: "application/json" } })).json(); } catch { return; }
    rows.forEach((row) => {
      const [state, note, word, when, busy] = states[row.dataset.dag] || [];
      if (!state || !(state in DOTS)) return;
      row.querySelector("[data-dg-dot]").className = `ck-dot key g-${DOTS[state]}`;
      row.dataset.state = state;
      row.querySelector("[data-dg-state]").title = note || "";
      row.querySelector("[data-dg-word]").textContent = word;
      row.querySelector("[data-dg-when]").textContent = when;
      if (busy || Date.now() - (row.dataset.sent || 0) > SENT) row.toggleAttribute("data-busy", busy);
    });
    root.querySelectorAll('[data-dg-facet="state"][data-value]').forEach((button) => {
      const count = rows.filter((row) => row.dataset.state === button.dataset.value).length;
      button.querySelector("[data-dg-count]").textContent = count;
      button.parentElement.hidden = !count && !button.classList.contains("active");
    });
    apply();
  }
  setInterval(refreshStates, 10000);
  document.addEventListener("visibilitychange", refreshStates);

  // « Lancer » d'une ligne : « En cours » dès le clic. Réponse vide : le DAG est parti ; sinon le refus s'écrit sous la ligne.
  document.addEventListener("htmx:beforeRequest", (e) => {
    if (e.target.matches?.(".dg-run")) e.target.closest(".dg-row").toggleAttribute("data-busy", true);
  });
  document.addEventListener("htmx:afterRequest", (e) => {
    if (!e.target.matches?.(".dg-run")) return;
    const row = e.target.closest(".dg-row"), gone = e.detail.successful && !e.detail.xhr.responseText.trim();
    if (gone) row.dataset.sent = Date.now();
    row.toggleAttribute("data-busy", gone);
  });

  // --- Enchaînement : l'ordre des coches est l'ordre de passage ; gardé le temps de la visite (changer de stack recharge). ---
  const form = root.querySelector("[data-dg-chain]"), steps = form.querySelector("[data-dg-steps]"), go = form.querySelector("[data-dg-go]");
  const label = form.querySelector("[data-dg-go-label]"), counter = form.querySelector("[data-dg-count]"), clear = form.querySelector("[data-dg-clear]");
  const hint = form.querySelector("[data-dg-hint]"), max = Number(root.dataset.max) || 20, memory = `jarvis.dags.chaine.${root.dataset.slug}`;
  const byDag = new Map(rows.map((row) => [row.dataset.dag, row]));
  // Ordre conseillé : chaque ligne porte son rang (data-rank, dag_page.advised_ranks) ; trier les DAGs cochés par ce rang
  // donne l'ordre qui respecte les dépendances entre ressources. Absent : le catalogue ne les connaît pas, rien n'est proposé.
  const advice = form.querySelector("[data-dg-advice]"), adviceText = form.querySelector("[data-dg-advice-text]"), toAdvised = form.querySelector("[data-dg-advised]");
  const advisedOrder = () => [...order].sort((a, b) => Number(byDag.get(a).dataset.rank) - Number(byDag.get(b).dataset.rank));
  // Doublons : un DAG coché fait déjà le travail d'un autre (data-covers, dag_page.covers). Lancés tous les deux, la ressource
  // tournerait deux fois.
  const dups = form.querySelector("[data-dg-dups]"), dupsText = form.querySelector("[data-dg-dups-text]");
  const covers = (dag, other) => (byDag.get(dag).dataset.covers || "").split(" ").includes(other);
  const duplicates = () => order.filter((dag) => order.some((group) => group !== dag && covers(group, dag)));
  let order = [];
  try { order = JSON.parse(sessionStorage.getItem(memory) || "[]").filter((dag) => byDag.has(dag)); } catch { order = []; }

  function render() {
    rows.forEach((row) => {
      const at = order.indexOf(row.dataset.dag);
      row.querySelector("input[name=dag_id]").checked = at >= 0;
      row.querySelector(".dg-rank").textContent = at >= 0 ? at + 1 : "";
      row.classList.toggle("is-picked", at >= 0);
    });
    steps.replaceChildren(...order.map((dag, i) => {
      const row = byDag.get(dag), item = document.createElement("li");
      const rank = document.createElement("b"), name = document.createElement("code"), kind = document.createElement("small"), drop = document.createElement("button");
      rank.textContent = i + 1;
      name.textContent = row.dataset.name;
      kind.textContent = row.dataset.kindLabel;
      drop.type = "button";
      drop.textContent = "×";
      drop.dataset.dgRemove = dag;
      drop.setAttribute("aria-label", `Retirer ${row.dataset.kindLabel} ${row.dataset.name} de l'enchaînement`);
      item.append(rank, name, kind, drop);
      return item;
    }));
    const twice = duplicates();
    dups.hidden = !twice.length;
    if (twice.length) {
      const say = (dag) => `${byDag.get(dag).dataset.kindLabel} ${byDag.get(dag).dataset.name}`.replace("groupe groupe", "groupe");
      dupsText.textContent = twice.map((dag) => `${say(dag)} : déjà fait par ${say(order.find((g) => g !== dag && covers(g, dag)))}.`).join(" ");
    }
    if (advice) {
      const advised = advisedOrder(), same = advised.every((dag, i) => dag === order[i]);
      advice.hidden = order.length < 2;
      advice.classList.toggle("is-off", !same);
      adviceText.textContent = same ? "Dans l'ordre conseillé." : `Ordre conseillé : ${advised.map((dag) => byDag.get(dag).dataset.name).join(" → ")}`;
      toAdvised.hidden = same;
    }
    form.elements.ordre.value = order.join(",");
    counter.textContent = order.length || "";
    clear.hidden = !order.length;
    hint.hidden = order.length >= 2;
    go.disabled = order.length < 2;
    label.textContent = order.length >= 2 ? `Lancer les ${order.length} à la suite sur ${root.dataset.stack}` : `Lancer à la suite sur ${root.dataset.stack}`;
    try { sessionStorage.setItem(memory, JSON.stringify(order)); } catch { /* stockage refusé : l'ordre vit le temps de la page */ }
  }
  root.addEventListener("change", (e) => {
    if (e.target.name !== "dag_id") return;
    const dag = e.target.value, at = order.indexOf(dag);
    if (e.target.checked && at < 0 && order.length < max) order.push(dag);
    if (!e.target.checked && at >= 0) order.splice(at, 1);
    render();  // au-delà du maximum, la case se décoche d'elle-même
  });
  form.addEventListener("click", (e) => {
    const drop = e.target.closest("[data-dg-remove]");
    if (drop) order = order.filter((dag) => dag !== drop.dataset.dgRemove);
    else if (e.target.closest("[data-dg-clear]")) order = [];
    else if (e.target.closest("[data-dg-advised]")) order = advisedOrder();
    else if (e.target.closest("[data-dg-undup]")) { const twice = new Set(duplicates()); order = order.filter((dag) => !twice.has(dag)); }
    else return;
    render();
  });
  // Enchaînement parti : la sélection a servi, on repart d'une liste vide (un refus la laisse en place, pour corriger).
  document.body.addEventListener("htmx:afterSwap", (e) => {
    if (e.detail.requestConfig?.elt === form && e.detail.target.querySelector?.(".result.ok")) { order = []; render(); }
  });
  render();
})();
