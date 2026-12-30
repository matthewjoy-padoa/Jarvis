"""Notifications du Mac même sans onglet Jarvis ouvert (Web Push), tout installé côté serveur (la VM).

Le navigateur s'abonne une fois (service worker static/sw.js) ; Jarvis pousse ensuite chaque nouvelle notification au
service de push du navigateur (Google pour Chrome, Apple pour Safari), qui la remet au Mac même onglet fermé et tunnel coupé.
Le contenu est chiffré de bout en bout (RFC 8291) : le service de push ne voit qu'un message illisible.

Fichiers, dans data/push/ (exclu de git) : vapid.pem (clé privée du serveur, créée au premier lancement),
abonnements.json (un par navigateur), etat.json (dernière notification poussée).
"""

import base64
import json
import logging
import threading
from pathlib import Path

from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from py_vapid import Vapid
from pywebpush import WebPushException, webpush

from jarvis.safe_write import read_json, write_json
from jarvis.sources.notifications import Notification, NotificationStore

# Contact exigé par VAPID (RFC 8292) : une URL https sans chemin (py_vapid refuse les chemins), pas besoin d'adresse e-mail.
CONTACT = "https://github.com"
MAX_PER_ROUND = 5  # au-delà, seules les plus récentes partent : pas de rafale après une longue coupure
TTL = 12 * 3600  # une notification non remise en 12 h (Mac éteint) est abandonnée
GONE = (404, 410)  # abonnement expiré ou révoqué côté navigateur : on l'oublie

log = logging.getLogger("uvicorn.error")
_lock = threading.Lock()
_round = threading.Lock()  # un seul tour d'envoi à la fois : deux enverraient la même notification


class WebPush:
    def __init__(self, folder: Path, send=webpush):
        self.folder = folder
        self.key_path = folder / "vapid.pem"
        self.subs_path = folder / "abonnements.json"
        self.state_path = folder / "etat.json"
        self._send = send  # remplaçable dans les tests

    def _vapid(self) -> Vapid:
        with _lock:
            if not self.key_path.is_file():
                self.folder.mkdir(parents=True, exist_ok=True)
                vapid = Vapid()
                vapid.generate_keys()
                vapid.save_key(str(self.key_path))
                self.key_path.chmod(0o600)
            return Vapid.from_file(str(self.key_path))

    def public_key(self) -> str:
        """Clé publique du serveur (applicationServerKey du navigateur), en base64url sans remplissage."""
        raw = self._vapid().public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    def subscriptions(self) -> list[dict]:
        return read_json(self.subs_path, [])

    def subscribe(self, sub: dict) -> None:
        if not isinstance(sub, dict) or not isinstance(sub.get("keys"), dict) or not str(sub.get("endpoint") or "").startswith("https://"):
            raise ValueError("abonnement incomplet (adresse https du service de push et clés attendues)")
        with _lock:
            subs = [s for s in self.subscriptions() if s["endpoint"] != sub["endpoint"]]
            write_json(self.subs_path, subs + [{"endpoint": sub["endpoint"], "keys": sub["keys"]}])

    def unsubscribe(self, endpoint: str) -> None:
        with _lock:
            write_json(self.subs_path, [s for s in self.subscriptions() if s["endpoint"] != endpoint])

    def send(self, note: Notification) -> int:
        """Pousse une notification à chaque navigateur abonné ; renvoie le nombre de remises acceptées."""
        return self._deliver(note)[0]

    def _deliver(self, note: Notification) -> tuple[int, bool]:
        """(remises acceptées, un service de push au moins était injoignable)."""
        payload = json.dumps({"title": note.title, "body": note.detail, "tag": note.key, "link": note.link,
                              "urgent": note.level == "urgent", "id": note.id}, ensure_ascii=False)
        vapid, ok, gone, unreachable = self._vapid(), 0, [], False
        for sub in self.subscriptions():
            try:
                self._send(subscription_info=sub, data=payload, vapid_private_key=vapid,
                           vapid_claims={"sub": CONTACT}, ttl=TTL, timeout=10, headers={"Urgency": "high"})  # remise tout de suite, même appareil en veille
                ok += 1
            except WebPushException as e:
                status = getattr(e.response, "status_code", None)
                if status in GONE:
                    gone.append(sub["endpoint"])
                log.warning("Web Push refusé (%s) : %s", status, str(e)[:200])
            except Exception as e:  # OSError : réseau coupé, service injoignable ; le reste (clé illisible…) ne s'arrangera pas seul
                unreachable = unreachable or isinstance(e, OSError)
                log.warning("Web Push impossible : %s", str(e)[:200])
        for endpoint in gone:
            self.unsubscribe(endpoint)
        return ok, unreachable

    def pump(self, store: NotificationStore, quiet: bool = False) -> list[Notification]:
        """Pousse les notifications arrivées depuis le dernier tour. Au tout premier tour, mémorise sans rien pousser ; de même
        avec « quiet » : Jarvis est à l'écran, elles y sont déjà.
        Réseau coupé (reçue par personne) : celle-là et les suivantes repartent au tour suivant."""
        with _round:
            return self._pump(store, quiet)

    def _pump(self, store: NotificationStore, quiet: bool) -> list[Notification]:
        notes = store.all()
        latest = max((n.id for n in notes), default=0)
        state = read_json(self.state_path, {})
        if state.get("last_id") == latest:
            return []
        if quiet or "last_id" not in state or not self.subscriptions():
            write_json(self.state_path, {"last_id": latest})  # sans abonné ou déjà à l'écran, rien à rattraper plus tard
            return []
        fresh = sorted((n for n in notes if n.id > state["last_id"]), key=lambda n: n.id)[-MAX_PER_ROUND:]
        for i, note in enumerate(fresh):
            ok, unreachable = self._deliver(note)
            if unreachable and not ok:
                write_json(self.state_path, {"last_id": note.id - 1})
                return fresh[:i]
        write_json(self.state_path, {"last_id": latest})
        return fresh
