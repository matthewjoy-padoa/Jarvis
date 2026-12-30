// Notifications : panneau de la cloche, et notifications du Mac.
// - Web Push (static/sw.js) : Jarvis pousse lui-même chaque notification, reçue même onglet fermé. Le navigateur
//   s'abonne dès que la permission est donnée ; l'abonnement est renvoyé au serveur à chaque chargement.
// - Sinon (navigateur sans push) : API Notification tant qu'un onglet est ouvert.
// Rien n'arrive sur le Mac tant que Jarvis est à l'écran (onglet visible, fenêtre active) : la cloche suffit.
(function () {
  const KEY = "deploy-hub-last-notif";
  let pushActive = false; // vrai : le service worker affiche les notifications, l'onglet ne le fait pas en double

  const toBytes = (b64) => Uint8Array.from(atob(b64.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - b64.length % 4) % 4)), (c) => c.charCodeAt(0));
  const sameKey = (buf, bytes) => !!buf && buf.byteLength === bytes.length && new Uint8Array(buf).every((b, i) => b === bytes[i]);

  // « Désactiver sur ce navigateur » (Réglages) : ni Web Push ni notification d'onglet, jusqu'à « Activer ». La permission
  // du navigateur ne se retire pas par une page : c'est ce choix, gardé ici, qui coupe les notifications.
  const OFF = "jarvis-notifs-off";
  const off = () => { try { return localStorage.getItem(OFF) === "1"; } catch (e) { return false; } };
  const setOff = (value) => { try { value ? localStorage.setItem(OFF, "1") : localStorage.removeItem(OFF); } catch (e) {} };

  async function unsubscribePush() {
    setOff(true);
    pushActive = false;
    try {
      const reg = "serviceWorker" in navigator ? await navigator.serviceWorker.getRegistration("/") : null;
      const sub = reg && reg.pushManager ? await reg.pushManager.getSubscription() : null;
      if (!sub) return;
      await fetch("/notifications/push/desabonnement", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ endpoint: sub.endpoint }) });
      await sub.unsubscribe();
    } catch (e) {
      console.warn("Désabonnement des notifications du Mac incomplet :", e);
    }
  }

  async function subscribePush() {
    if (off()) return false;
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || Notification.permission !== "granted") return false;
    try {
      const reg = await navigator.serviceWorker.register("/sw.js");
      await navigator.serviceWorker.ready;
      const key = toBytes((await (await fetch("/notifications/push/cle")).json()).key);
      let sub = await reg.pushManager.getSubscription();
      if (sub && !sameKey(sub.options.applicationServerKey, key)) { await sub.unsubscribe(); sub = null; } // clé du serveur changée
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
      const r = await fetch("/notifications/push/abonnement", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(sub) });
      pushActive = r.ok;
    } catch (e) {
      console.warn("Notifications du Mac par Web Push indisponibles :", e);
      pushActive = false;
    }
    return pushActive;
  }
  const get = () => { try { return localStorage.getItem(KEY); } catch (e) { return null; } };
  const set = (v) => { try { localStorage.setItem(KEY, String(v)); } catch (e) {} };

  // Panneau : ouvert au clic sur la cloche, fermé en cliquant ailleurs ou avec Échap.
  document.addEventListener("click", (e) => {
    const panel = document.getElementById("notif-panel"), bell = document.querySelector(".bell");
    if (!panel || !bell) return;
    if (bell.contains(e.target)) {
      panel.hidden = !panel.hidden;
      bell.setAttribute("aria-expanded", String(!panel.hidden));
    } else if (!panel.contains(e.target)) {
      panel.hidden = true;
      bell.setAttribute("aria-expanded", "false");
    }
  });
  // Clic sur une notification : le lien s'ouvre normalement ; la notification est marquée comme lue en arrière-plan
  // (sendBeacon survit au changement de page). Ne pas mettre hx-post sur le lien : htmx y bloquerait la navigation.
  document.addEventListener("click", (e) => {
    const link = e.target.closest && e.target.closest("a[data-read-id]");
    if (!link) return;
    const data = new FormData();
    data.append("id", link.dataset.readId);
    if (!(navigator.sendBeacon && navigator.sendBeacon("/notifications/lu", data))) {
      fetch("/notifications/lu", { method: "POST", body: data, keepalive: true });
    }
    link.closest(".notif")?.classList.remove("unread");
    if (link.target === "_blank") htmx.trigger(document.body, "notifs-changed");
  });
  document.addEventListener("keydown", (e) => {
    const p = document.getElementById("notif-panel");
    if (e.key !== "Escape" || !p || p.hidden) return;
    p.hidden = true;
    document.querySelector(".bell")?.setAttribute("aria-expanded", "false");
  });

  // Réglages → « Notifications du Mac » : état de ce navigateur et bouton d'activation. Dans le panneau de la cloche,
  // un simple lien vers ce réglage tant que la permission n'a pas été demandée.
  const STATES = {
    granted: ["activées", "g-done", ""],
    denied: ["bloquées", "g-ko", "Ce navigateur les a refusées pour Jarvis : autorise les notifications de ce site dans ses réglages (cadenas de la barre d'adresse), puis recharge la page."],
    default: ["à activer", "", ""],
    none: ["indisponibles", "g-ko", "Ce navigateur ne sait pas afficher de notifications."],
  };
  const NATIVE = !!window.__jarvisNative; // Jarvis.app (deploy/mac/Jarvis.swift) : macOS décide, pas un navigateur
  function showState(root) {
    const permission = "Notification" in window ? Notification.permission : "none";
    root.querySelectorAll("[data-notifs-todo]").forEach((el) => { el.hidden = permission !== "default"; });
    root.querySelectorAll("[data-browser-notifs]").forEach((box) => {
      let [label, group, help] = STATES[permission];
      const stopped = permission === "granted" && off();
      if (permission === "granted" && NATIVE) help = "Elles arrivent tant que Jarvis.app tourne, même fenêtre fermée.";
      else if (permission === "granted" && !pushActive) { label = "activées, onglet ouvert"; help = "Sans Web Push dans ce navigateur, elles n'arrivent que tant qu'un onglet Jarvis est ouvert."; }
      if (permission === "denied" && NATIVE) help = "macOS les a coupées pour Jarvis : le bouton ouvre son réglage, active « Autoriser les notifications ». L'état se met à jour ici tout seul.";
      if (stopped) { label = "désactivées"; group = ""; help = NATIVE ? "Désactivées dans Jarvis.app." : "Désactivées sur ce navigateur."; }
      const badge = box.querySelector("[data-notifs-state]"), text = box.querySelector("[data-notifs-help]"), btn = box.querySelector("[data-enable-browser-notifs]");
      const stop = box.querySelector("[data-disable-browser-notifs]");
      if (stop) { stop.hidden = !(permission === "granted" && !stopped); if (NATIVE) stop.textContent = "Désactiver dans Jarvis.app"; }
      badge.textContent = label;
      badge.className = "badge" + (group ? " " + group : "");
      text.textContent = help;
      text.hidden = !help;
      btn.hidden = !(permission === "default" || stopped || (permission === "denied" && NATIVE)); // l'app ouvre le réglage de macOS
    });
  }
  document.addEventListener("click", (e) => {
    const btn = e.target.closest && e.target.closest("[data-enable-browser-notifs]");
    if (btn && "Notification" in window) { setOff(false); Notification.requestPermission().then(subscribePush).then(() => showState(document)); }
    const stop = e.target.closest && e.target.closest("[data-disable-browser-notifs]");
    if (stop) unsubscribePush().then(() => showState(document));
  });
  document.addEventListener("htmx:afterSwap", (e) => { if (e.target.querySelectorAll) showState(e.target); });
  document.addEventListener("jarvis:permission", () => showState(document)); // Jarvis.app : permission changée dans macOS

  // Liaison avec Jarvis (live_notes.py) : il envoie chaque notification dès qu'elle est écrite ; la page lui dit si elle est à
  // l'écran, et rien n'est affiché sur le Mac tant qu'une page l'est. Coupée (Jarvis relancé, réseau), elle reprend seule.
  const atFront = () => document.visibilityState === "visible" && document.hasFocus();
  let link = null, seen = get();
  function tellFront() {
    if (link && link.readyState === WebSocket.OPEN) link.send(atFront() ? "1" : "0");
  }
  function connect() {
    const query = new URLSearchParams({ devant: atFront() ? "1" : "0" });
    if (seen !== null) query.set("vu", seen); // sans : première visite, on part de la plus récente sans rien notifier
    link = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/notifications/direct?${query}`);
    link.onopen = tellFront; // changé pendant la connexion
    link.onmessage = (e) => receive(JSON.parse(e.data));
    link.onclose = () => { link = null; setTimeout(connect, 2000); };
  }
  function receive({ vu, montrer, notes }) {
    const shown = Number(get() || 0); // commun aux onglets : le premier qui affiche une notification le fait pour tous
    seen = vu;
    set(vu);
    if (!notes.length) return;
    htmx.trigger(document.body, "notifs-changed");
    document.dispatchEvent(new CustomEvent("jarvis:notifs", { detail: notes })); // booster.js : booster InteCG gagné
    if (!montrer || pushActive || off() || !("Notification" in window) || Notification.permission !== "granted") return;
    notes.filter((n) => n.id > shown).slice(-5).forEach((n) => {
      const note = new Notification(n.title, { body: n.detail, tag: n.key, requireInteraction: n.level === "urgent" });
      note.onclick = () => { window.focus(); if (n.link) location.href = n.link; note.close(); };
    });
  }
  window.addEventListener("focus", tellFront);
  window.addEventListener("blur", tellFront);
  document.addEventListener("visibilitychange", tellFront);
  document.addEventListener("DOMContentLoaded", () => { showState(document); subscribePush().then(() => showState(document)); connect(); });
})();
