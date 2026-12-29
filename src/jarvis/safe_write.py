"""Écriture sûre des fichiers de Jarvis (data/ et config/ : notifications, annuaire, états des synchros, caches, agents,
suivis de DAG, fiches, configuration des clients, .env…).

Le contenu va d'abord dans un fichier temporaire au nom unique du même dossier, forcé sur le disque (fsync), puis remplace
l'ancien d'un bloc (os.replace) : un arrêt brutal pendant l'écriture (Jarvis tué, VM coupée) laisse l'ancien fichier intact
au lieu d'un fichier à moitié écrit, que Jarvis relirait comme vide ; un lecteur voit l'ancien contenu ou le nouveau, jamais
un mélange. Le fichier écrit n'est lisible que par son propriétaire (600), comme le reste des données.

À la lecture (read_json, read_items), un fichier d'état abîmé (retouché à la main, disque en faute) est mis de côté.
"""
import json
import logging
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

log = logging.getLogger("uvicorn.error")


def write_text(path: Path, text: str) -> None:
    """Écrit text (UTF-8) dans path, d'un bloc ; crée le dossier au besoin."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")  # créé en 600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_json(path: Path, data, *, indent: int | None = None, sort_keys: bool = False, default=None) -> None:
    """Écrit data en JSON (accents gardés) dans path, d'un bloc. json.dumps en une fois : l'encodeur C, pas json.dump."""
    write_text(path, json.dumps(data, ensure_ascii=False, indent=indent, sort_keys=sort_keys, default=default))


def aside(path: Path) -> Path:
    """Où mettre de côté un fichier abîmé : « <nom>.illisible-<date> », à réparer à la main (cherché par main._set_aside_notes)."""
    return path.with_suffix(f".illisible-{datetime.now():%Y%m%d-%H%M%S}")


def read_json(path: Path, default):
    """Contenu JSON de path ; default s'il manque. Abîmé, ou d'une autre forme que default (liste, objet) : mis de côté
    (« <nom>.illisible-<date> », à réparer à la main), comme l'historique des agents, et Jarvis repart de default."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, type(default)):
            return data
    except FileNotFoundError:
        return default
    except ValueError:  # JSON ou UTF-8 invalide
        pass
    kept = aside(path)
    try:
        path.replace(kept)
    except FileNotFoundError:  # une autre page l'a mis de côté au même moment
        return default
    log.warning(f"{path.name} illisible : mis de côté sous {kept.name}, Jarvis repart d'un fichier vide.")
    return default


def read_items(path: Path, parse) -> list:
    """Liste JSON de path, chaque élément passé à parse : l'historique que Jarvis relit au démarrage, puis réécrit. Un élément
    abîmé ne fait pas perdre les autres ; le fichier d'origine est alors gardé à côté, sinon la réécriture l'effacerait."""
    found, broken = [], 0
    try:
        items = read_json(path, [])
    except OSError as e:  # droits, disque : Jarvis démarre quand même
        log.warning(f"{path.name} ne peut pas être lu : {e}")
        return []
    for item in items:
        try:
            found.append(parse(item))
        except (AttributeError, KeyError, TypeError, ValueError):
            broken += 1
    if broken:
        shutil.copy2(path, kept := aside(path))
        log.warning(f"{path.name} : {broken} élément(s) illisible(s), laissé(s) de côté. L'original est gardé sous {kept.name}.")
    return found
