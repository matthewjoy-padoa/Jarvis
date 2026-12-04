"""Hook « PermissionRequest » de Claude Code pour les discussions de Jarvis (sources/claude_runner.py).

Claude Code le lance quand une action demande une autorisation (modifier un fichier, lancer une commande qui n'est pas
déjà permise). Il dépose la demande dans le dossier JARVIS_ASK_DIR, que Jarvis affiche dans la discussion, attend la
réponse (Autoriser, Toujours, Refuser) que Jarvis écrit à côté, et la rend à Claude Code. Sans réponse à temps, ou si
Jarvis a retiré la demande (discussion arrêtée), l'action est refusée. Lancé hors de Jarvis (variable absente), il ne
dit rien : Claude Code décide comme d'habitude. Bibliothèque standard seulement : il tourne sans l'environnement de Jarvis.
"""

import json
import os
import sys
import time
import uuid
from pathlib import Path

# Lus aussi par claude_runner.py, pour que les deux côtés ne puissent pas diverger.
FOLDER_ENV = "JARVIS_ASK_DIR"  # dossier des demandes de la discussion, donné par Jarvis au process claude
WAIT = 55 * 60  # secondes d'attente de ta réponse ; le délai laissé au hook par Claude Code est un peu plus long (ASK_TIMEOUT)
ASK = ".json"  # une demande : <identifiant>.json
ANSWER = ".reponse"  # sa réponse : <identifiant>.reponse, écrite par Jarvis (ClaudeRunner.answer)


def decide(decision: dict) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}))


def main() -> None:
    folder = os.environ.get(FOLDER_ENV)
    if not folder:
        return
    payload = json.load(sys.stdin)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    ask = folder / f"{uuid.uuid4().hex}{ASK}"
    answer = ask.with_suffix(ANSWER)
    draft = ask.with_suffix(".tmp")  # écrite à côté puis renommée : Jarvis ne lit jamais une demande à moitié écrite
    draft.write_text(json.dumps({"tool": payload.get("tool_name"), "input": payload.get("tool_input"),
                                 "suggestions": payload.get("permission_suggestions")}, ensure_ascii=False), encoding="utf-8")
    draft.replace(ask)
    deadline = time.monotonic() + WAIT
    try:
        while not answer.is_file():
            if not ask.is_file():
                return decide({"behavior": "deny", "message": "La discussion a été arrêtée dans Jarvis."})
            if time.monotonic() > deadline:
                return decide({"behavior": "deny", "message": "Pas de réponse à la demande d'autorisation dans Jarvis."})
            time.sleep(0.4)
        decision = json.loads(answer.read_text(encoding="utf-8"))
    finally:
        ask.unlink(missing_ok=True)
        answer.unlink(missing_ok=True)
    decide(decision)


if __name__ == "__main__":
    main()
