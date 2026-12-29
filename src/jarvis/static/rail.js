// Menu de gauche du cockpit sur téléphone : « Menu » l'ouvre par-dessus la page, Échap, un lien ou un écran redevenu large le
// ferment ; « Claude », en bas de l'écran, ouvre le même panneau que le bouton du menu.
(() => {
  const root = document.documentElement, button = document.querySelector("[data-rail-open]");
  if (!button) return;
  // Sur ordinateur, le menu se ferme (bouton du haut, touche m) : il reste une bande d'icônes. Le choix est gardé par le navigateur.
  const toggle = document.querySelector("[data-rail-toggle]");
  const fold = (closed) => {
    root.classList.toggle("rail-closed", closed);
    toggle.setAttribute("aria-expanded", String(!closed));
    toggle.title = (toggle.ariaLabel = closed ? "Ouvrir le menu" : "Fermer le menu") + " (touche m)";
    if (!closed) document.querySelectorAll(".ck-rail [data-peek]").forEach((el) => { el.title = el.dataset.peek; delete el.dataset.peek; });
  };
  const flip = () => {
    const closed = !root.classList.contains("rail-closed");
    fold(closed);
    try { closed ? localStorage.setItem("menu-ferme", "1") : localStorage.removeItem("menu-ferme"); } catch (e) { /* stockage refusé : le choix vaut pour cette page */ }
  };
  fold(root.classList.contains("rail-closed"));
  toggle.addEventListener("click", flip);
  document.addEventListener("keydown", (e) => {
    if (e.key !== "m" || e.metaKey || e.ctrlKey || e.altKey || e.target.closest?.("input, textarea, select, [contenteditable]") || root.matches(".palette-open, .drawer-open, .term-open")) return;
    flip();
  });
  // Menu fermé : au survol (ou au clavier), une bulle dit la page et où elle en est (GET /menu/apercu/<page>), gardée 20 secondes.
  const TARGETS = ".ck-home, .ck-rail-toggle, .ck-find, .ck-nav a, .ck-tools .ck-tool", rail = document.getElementById("rail");
  const bubble = Object.assign(document.createElement("div"), { className: "ck-peek", id: "rail-peek", hidden: true });
  bubble.setAttribute("role", "tooltip");
  document.body.append(bubble);
  const read = new Map();
  let over = null, timer = 0;
  const place = () => { const r = over.getBoundingClientRect(); bubble.style.top = Math.max(8, Math.min(r.top + r.height / 2 - 18, innerHeight - bubble.offsetHeight - 8)) + "px"; };
  const leave = () => { clearTimeout(timer); if (over) over.removeAttribute("aria-describedby"); over = null; bubble.hidden = true; };
  const peek = async (el) => {
    const again = !bubble.hidden;
    leave();
    if (!root.classList.contains("rail-closed") || innerWidth < 861) return;
    over = el;
    if (el.title) { el.dataset.peek = el.title; el.removeAttribute("title"); }  // sinon la bulle du navigateur s'ajoute à celle-ci
    await new Promise((done) => { timer = setTimeout(done, again ? 0 : 90); });
    if (over !== el || (el.matches("summary") && el.parentNode.open) || el.getAttribute("aria-expanded") === "true" && !el.matches(".ck-rail-toggle")) return;
    const home = el.matches(".ck-home"), key = el.dataset.page || "";
    const name = document.createElement("strong"), more = document.createElement("div");
    name.textContent = home ? el.querySelector(".client-name").textContent : key ? el.querySelector("span").textContent : el.dataset.peek || el.ariaLabel;
    bubble.replaceChildren(name, more);
    bubble.hidden = false;
    el.setAttribute("aria-describedby", bubble.id);
    place();
    if (!key) return;
    const kept = read.get(key), fresh = kept && Date.now() - kept.at < 20000;
    if (kept) more.innerHTML = kept.html;
    if (!fresh) {
      if (again) await new Promise((done) => setTimeout(done, 90));  // la souris balaie la bande : on ne lit que là où elle s'arrête
      if (over !== el) return;
      const answer = await fetch(`/menu/apercu/${key}?client=${encodeURIComponent(rail.dataset.client || "")}`).catch(() => null);
      if (!answer?.ok) return;
      read.set(key, { at: Date.now(), html: await answer.text() });
      more.innerHTML = read.get(key).html;
    }
    if (over === el) place();
  };
  rail.addEventListener("pointerover", (e) => {
    if (e.pointerType === "touch") return;
    const el = e.target.closest(TARGETS);
    if (el !== over) el ? peek(el) : leave();
  });
  rail.addEventListener("pointerleave", leave);
  rail.addEventListener("focusin", (e) => { const el = e.target.closest(TARGETS); if (el && el.matches(":focus-visible")) peek(el); });
  rail.addEventListener("focusout", leave);
  rail.addEventListener("click", leave);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") leave(); });
  const show = (on) => { root.classList.toggle("rail-open", on); button.setAttribute("aria-expanded", String(on)); };
  button.addEventListener("click", () => show(!root.classList.contains("rail-open")));
  document.getElementById("rail-body").addEventListener("click", (e) => {
    if (e.target.closest("[data-palette-open], [data-claude-open], [data-todo-open], [data-notes-open], [data-console-open], a[data-ticket]")) show(false);
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") show(false); });
  matchMedia("(min-width: 861px)").addEventListener("change", () => show(false));
  document.querySelector(".ck-route-more")?.addEventListener("click", (e) => {
    const route = e.target.closest(".ck-route");
    route.classList.add("is-open");
    route.querySelector("li a").focus();
  });
  document.querySelector("[data-claude-tab]")?.addEventListener("click", () => document.querySelector("[data-claude-open]")?.click());
})();
