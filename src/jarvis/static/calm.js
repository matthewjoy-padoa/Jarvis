// Une page qui ne saute pas, et un clavier qui répond pareil partout (les deux interfaces, chargé par base.html avant les autres scripts).
// 1. Un bloc relu par htmx n'est remplacé que s'il a changé, jamais sous la main, et il garde où on en était.
// 2. Ce qui est derrière une fenêtre est hors d'atteinte (inert) ; à la fermeture, le focus revient d'où il venait.
// 3. Échap ferme ce qui est au-dessus, une chose à la fois. « ? » montre les raccourcis.
// 4. Une demande de Claude est annoncée une fois aux lecteurs d'écran.
(() => {
  const root = document.documentElement;

  // ── 1. Blocs relus ──
  // Ce qu'un bloc montre, écrit d'une seule façon : deux textes égaux, rien à redessiner. Comparé à ce qui est à l'écran, pas à la
  // réponse d'avant : un bouton qu'un script a changé depuis (« En cours ») est bien remis par la relecture. Laissés de côté : ce que
  // htmx et rail.js posent eux-mêmes, l'état déplié (gardé plus bas) et le contenu gardé d'une relecture à l'autre (hx-preserve).
  const OWN = new Set(["class", "open", "hx-swap-oob", "data-armed", "data-th"]), MARKS = /^(htmx|is-(stacked|title|blank)$)/;
  function print(node) {
    if (node.nodeType === 3) return node.data.replace(/\s+/g, " ").trim();
    if (node.nodeType !== 1) return "";
    const names = [...node.classList].filter((c) => !MARKS.test(c)).sort().join(" ");
    const attrs = [...node.attributes].filter((a) => !OWN.has(a.name)).map((a) => `${a.name}=${JSON.stringify(a.value)}`).sort().join(" ");
    return `<${node.localName} ${names} ${attrs}>${node.hasAttribute("hx-preserve") ? "" : inside(node)}</>`;
  }
  const inside = (node) => [...node.childNodes].map(print).filter(Boolean).join("\n");
  function same({ target, serverResponse, requestConfig: { elt } }) {
    const asked = (name) => elt.closest(`[${name}]`)?.getAttribute(name) || "";
    const fresh = document.createElement("template"), swap = asked("hx-swap").split(" ")[0] || "innerHTML";
    fresh.innerHTML = serverResponse;
    const aside = [...fresh.content.querySelectorAll("[hx-swap-oob]")];  // morceaux à placer ailleurs dans la page, par identifiant
    if (!aside.every((el) => { const shown = document.getElementById(el.id); return shown && el.getAttribute("hx-swap-oob") === "true" && print(shown) === print(el); })) return false;
    if (swap === "none") return true;
    aside.forEach((el) => el.remove());
    const select = elt.getAttribute("hx-select"), content = select ? { childNodes: fresh.content.querySelectorAll(select) } : fresh.content;
    return swap === "outerHTML" ? inside(content) === print(target) : swap === "innerHTML" && inside(content) === inside(target);
  }

  // Une main sur le bloc : du texte qu'on y sélectionne, un champ où l'on écrit, une fenêtre ouverte, un bouton qu'on presse.
  let pressed = null;
  addEventListener("pointerdown", (e) => { pressed = e.target; }, true);
  ["pointerup", "pointercancel", "blur"].forEach((name) => addEventListener(name, () => { pressed = null; }, true));
  const FIELD = "textarea, select, input:not([type=hidden], [type=checkbox], [type=radio], [type=button], [type=submit]), [contenteditable]";
  function inHand(block) {
    const picked = getSelection();
    return (!picked.isCollapsed && (block.contains(picked.anchorNode) || block.contains(picked.focusNode)))
      || block.contains(pressed) || !!block.querySelector("dialog[open]")
      || [...block.querySelectorAll(FIELD)].some((f) => f === document.activeElement || (f.defaultValue !== undefined && f.value !== f.defaultValue));
  }

  // Le même élément dans le nouveau bloc : son rôle, son adresse, son texte sans les nombres, et la ligne où il est. S'il y en a plusieurs
  // et que leur nombre a changé, on ne devine pas : le focus sur le « Lancer » d'une autre ligne lancerait un autre DAG.
  const bare = (text) => (text || "").replace(/[\d\s]+/g, " ").trim();
  function mark(el) {
    const form = el.closest("form"), line = el.closest("li, tr, article")?.querySelector("a, strong");
    return [el.localName, el.id, ...["name", "value", "href", "aria-label", "data-keep-open", "data-keep-scroll", "hx-get"].map((a) => el.getAttribute(a)),
      el.matches("a, button, summary") ? bare(el.textContent) : bare(el.className), form && `${form.getAttribute("hx-post")} ${new URLSearchParams(new FormData(form))}`, line && bare(line.textContent)].join("|");
  }
  const alike = (block, tag, key) => [block, ...block.querySelectorAll(tag)].filter((el) => el.localName === tag && mark(el) === key);
  function spot(block, el) {
    const key = mark(el), all = alike(block, el.localName, key);
    return { tag: el.localName, key, at: all.indexOf(el), count: all.length };
  }
  function twin(block, { tag, key, at, count }) {
    const all = alike(block, tag, key);
    return all.length === count ? all[at] : null;
  }

  const touched = new WeakSet();  // blocs dépliés ou repliés à la main
  document.addEventListener("click", (e) => { const s = e.target.closest?.("summary"); if (s) touched.add(s.parentElement); }, true);
  let kept = null;
  function keep(block, reread) {
    const held = document.activeElement, open = {}, folds = [], scrolls = [];
    block.querySelectorAll("details").forEach((d) => {
      if (d.dataset.keepOpen) { if (d.open || touched.has(d)) open[d.dataset.keepOpen] = [d.open, touched.has(d)]; }
      else if (reread && touched.has(d) && d.querySelector("summary")) folds.push([spot(block, d.querySelector("summary")), d.open]);
    });
    // Le fil de Claude place lui-même sa lecture (claude.js). [data-keep-scroll] (journal d'un run) calé en bas y reste.
    [block, ...block.querySelectorAll(reread ? "*" : "[data-keep-scroll]")].forEach((el) => {
      if (!(el.scrollTop || el.scrollLeft) || el.matches(".cl-thread")) return;
      const low = el.dataset.keepScroll && el.scrollHeight - el.scrollTop - el.clientHeight < 8;
      scrolls.push([spot(block, el), low ? 1e9 : el.scrollTop, el.scrollLeft]);
    });
    kept = { block, before: block.previousElementSibling, parent: block.parentElement, open, folds, scrolls, focus: held !== document.body && block.contains(held) && spot(block, held) };
  }
  function restore() {
    const { before, parent, open, folds, scrolls, focus } = kept, block = kept.block.isConnected ? kept.block : before ? before.nextElementSibling : parent?.firstElementChild;
    kept = null;
    if (!block) return;
    block.querySelectorAll("details[data-keep-open]").forEach((d) => {
      const [was, byHand] = open[d.dataset.keepOpen] || [];
      if (was === undefined) return;
      d.open = was;
      if (byHand) touched.add(d);
    });
    folds.forEach(([where, was]) => { const d = twin(block, where)?.parentElement; if (d) { d.open = was; touched.add(d); } });
    scrolls.forEach(([where, top, left]) => twin(block, where)?.scrollTo({ top, left, behavior: "instant" }));
    if (focus && (!document.activeElement || document.activeElement === document.body)) twin(block, focus)?.focus({ preventScroll: true });
  }

  document.addEventListener("htmx:beforeSwap", (e) => {
    const { target, shouldSwap, isError, requestConfig: { elt, path, triggeringEvent } } = e.detail, when = elt.getAttribute("hx-trigger") || "";
    kept = null;
    if (!shouldSwap || isError) return;
    // Relu tout seul (toutes les n secondes, ou sur un évènement de la page), pas demandé par un clic.
    const reread = /\bevery\b|from:body/.test(when) && !triggeringEvent?.isTrusted;
    if (reread && same(e.detail)) {
      e.detail.shouldSwap = false;
      htmx.trigger(target, "htmx:afterSettle");  // qui s'accorde à chaque relecture (cockpit.js : « En cours » ou « Lancer ») continue
    } else if (reread && inHand(target)) {
      e.detail.shouldSwap = false;
      if (/\bevery\b/.test(when)) return;  // la relecture suivante fera foi
      const again = () => { if (elt.isConnected) inHand(target) ? setTimeout(again, 1000) : htmx.ajax("GET", path, { source: elt, target }); };
      setTimeout(again, 1000);
    } else keep(target, reread);
  });
  // À la descente : avant les autres scripts, qui trouvent le bloc comme on l'avait laissé.
  document.addEventListener("htmx:afterSwap", () => { if (kept) restore(); }, true);

  // ── 2. Fenêtres ──
  // De la plus haute à la plus basse : la classe posée sur <html> par son script, et la fenêtre. Un panneau (Claude, notes, todo) laisse
  // la page utilisable ; sur téléphone il la couvre, donc elle est derrière.
  const WINDOWS = [["palette-open", ".palette"], ["drawer-open", ".drawer"], ["rail-open", ".ck-rail"]], PANELS = "#claude-panel, #notes, #todo, #term";
  const phone = matchMedia("(max-width: 860px)");
  const layer = (el) => el.closest?.(`.palette, .drawer, ${PANELS}`) || (root.matches(".rail-open") && el.closest?.(".ck-rail")) || root;
  const content = document.getElementById("contenu"), last = new Map();  // dernier élément actif de la page et de chaque fenêtre
  addEventListener("focusin", (e) => { last.set(layer(e.target), e.target); });
  addEventListener("focusout", (e) => { if (!e.relatedTarget && document.hasFocus() && !e.target.closest("[inert]")) last.delete(layer(e.target)); });
  const giveBack = (to) => {
    const from = last.get(to), now = document.activeElement;  // plus là : le début de la page, ou la fenêtre elle-même
    const back = from?.isConnected ? from : to === root ? from && content : to.querySelector("[role=dialog]");
    if (back && (!now || now === document.body || now.closest("[inert], [hidden]"))) back.focus({ preventScroll: true });
  };
  let front = null, panel = null;
  function stack() {
    const top = document.querySelector(WINDOWS.find(([name]) => root.classList.contains(name))?.[1] || "#none"), was = front;
    const shown = [...document.querySelectorAll(PANELS)].find((p) => !p.hidden) || null, left = panel;
    front = top; panel = shown;
    [...document.body.children].forEach((el) => {
      if (el.matches("script, #announce, [hidden]")) return;  // une fenêtre fermée reste prête à s'ouvrir par-dessus
      const behind = top ? !el.contains(top) : phone.matches && !!shown && el.matches("main, .footer");
      if (el.inert !== behind) el.inert = behind;
    });
    if (was && was !== top) { last.delete(was); giveBack(top || shown || root); }
    else if (left && left !== shown) { last.delete(left); giveBack(top || shown || root); }
  }
  const watch = new MutationObserver(stack);
  watch.observe(root, { attributes: true, attributeFilter: ["class"] });
  document.querySelectorAll(PANELS).forEach((p) => watch.observe(p, { attributes: true, attributeFilter: ["hidden"] }));
  phone.addEventListener("change", stack);

  // ── 3. Échap et « ? » ──
  const MENUS = "details:is([data-client-switch], [data-ck-menu], .remind-menu, .cl-menu, .filter.multi)[open], #notif-panel:not([hidden])";
  function closeTop(from) {
    const menus = [...document.querySelectorAll(MENUS)].filter((m) => !m.closest("[inert]")), menu = menus.find((m) => m.contains(from)) || menus.pop();
    if (menu?.matches("details")) { menu.open = false; menu.querySelector("summary").focus(); return true; }
    if (menu) {
      const bell = document.querySelector(".bell");
      menu.hidden = true;
      bell.setAttribute("aria-expanded", "false");
      bell.focus();
      return true;
    }
    if (root.matches(".drawer-open")) { document.querySelector(".drawer-close").click(); return true; }
    const open = [...document.querySelectorAll(PANELS)].filter((p) => !p.hidden), one = open.find((p) => p.contains(from)) || (from.matches?.(FIELD) ? null : open.pop());
    if (one) { one.id === "term" ? window.jarvisConsole.close() : one.querySelector("[data-claude-close], [data-notes-close], [data-todo-close]").click(); return true; }
    if (root.matches(".rail-open")) { document.querySelector("[data-rail-open]").click(); return true; }
    return false;
  }
  const help = document.getElementById("keys");
  addEventListener("keydown", (e) => {
    if (e.target.closest?.("#shell-pane")) return;  // un vrai terminal : toutes les touches sont à lui
    const plain = !e.metaKey && !e.ctrlKey && !e.altKey && !e.isComposing;
    if (document.querySelector("dialog:modal")) {  // le navigateur la ferme ; derrière elle, plus de raccourci d'une lettre
      if (plain && (e.key === "Escape" || (e.key.length === 1 && !e.target.closest?.(FIELD)))) e.stopImmediatePropagation();
      return;
    }
    if (!plain || root.matches(".palette-open")) return;  // la palette a son propre Échap (palette.js)
    if (e.key === "Escape" && closeTop(e.target)) { e.preventDefault(); e.stopImmediatePropagation(); }
    else if (e.key === "?" && !e.target.closest?.(FIELD) && !root.matches(".drawer-open")) { e.preventDefault(); help.showModal(); }
  }, true);
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-skip]")) { e.preventDefault(); content.focus(); }  // sans toucher à l'adresse : son « # » porte les filtres
    else if (e.target.closest("[data-keys-open]")) help.showModal();
    else if (e.target === help || e.target.closest("[data-keys-close]")) help.close();
  });

  // ── 4. Demande de Claude ── annoncée dès que son encart arrive (relu toutes les 3 s), ou par la notification sur les autres pages.
  const SAID = "jarvis-demandes-dites", announce = document.getElementById("announce");
  let said = [];
  try { said = JSON.parse(sessionStorage.getItem(SAID) || "[]"); } catch (e) { /* stockage refusé : une fois par page */ }
  function say(run, ask, text, quiet) {
    const key = `${run}:${ask}`;
    if (said.includes(key)) return;
    said = [...said, key].slice(-60);
    try { sessionStorage.setItem(SAID, JSON.stringify(said)); } catch (e) { /* rien */ }
    if (!quiet) announce.textContent = text;
  }
  // Reconnue à l'adresse de sa réponse, pas à son habillage : l'écran d'un client, une carte et le fil de Claude la montrent chacun à leur façon.
  const asks = (quiet) => document.querySelectorAll('form[hx-post*="/autorisation"]').forEach((form) => {
    const [, run, ask] = form.getAttribute("hx-post").match(/(\d+)(?:\/autorisation)?\/([^/?]+)(?:\?|$)/) || [], box = form.closest("section, article, li, [role=group]");
    if (run) say(run, ask, bare((box?.querySelector("p, strong") || box)?.textContent) || "Claude demande une autorisation", quiet);
  });
  document.addEventListener("htmx:afterSwap", () => asks(false));
  document.addEventListener("jarvis:notifs", (e) => e.detail.forEach((n) => {
    const [, run, ask] = String(n.key).match(/^agent:(\d+):autorisation:(.+)$/) || [];
    if (run) say(run, ask, n.title);
  }));
  asks(true);  // déjà dans la page à son ouverture : elle se lit avec le reste
})();
