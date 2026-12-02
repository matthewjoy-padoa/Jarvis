"""Historique des chiffres d'un client : une ligne de compteurs par jour, gardée à chaque synchro qui réécrit sa fiche.

La fiche ne dit que l'état du moment. Ce fichier garde celui des jours passés, pour que l'état des lieux et le bilan
(report.py) montrent une évolution : ce qui a bougé en une semaine, la courbe des retours ouverts. Rien que des nombres :
aucun texte de retour, aucun nom. Une ligne par jour où la synchro a réécrit la fiche : entre deux lignes, Jarvis n'a rien vu
changer."""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from deploy_hub.models import DONE, KO, Deployment
from deploy_hub.safe_write import write_json

FILE = "chiffres.json"  # data/notion/<slug>/chiffres.json


@dataclass(frozen=True)
class Point:
    """Les chiffres d'un client à la fin d'un jour."""
    day: date
    retours: dict[str, int]  # retours de recette par groupe de statut
    injections: dict[str, int]  # injections par groupe de statut
    actions: int  # actions non terminées, hors cartes d'injection
    vigilance: int  # points de vigilance ouverts

    @property
    def open(self) -> int:
        """Retours ouverts : tous sauf les terminés, comme la tuile du rapport."""
        return sum(self.retours.values()) - self.treated

    @property
    def ko(self) -> int:
        return self.retours.get(KO, 0)

    @property
    def treated(self) -> int:
        return self.retours.get(DONE, 0)

    @property
    def injected(self) -> int:
        return self.injections.get(DONE, 0)


def point(d: Deployment, day: date) -> Point:
    return Point(day, dict(d.retour_groups), dict(d.injection_groups), d.open_actions, len(d.vigilance))


def path(deployments_dir: Path, slug: str) -> Path:
    return deployments_dir.parent / "notion" / slug / FILE


def load(file: Path) -> list[Point]:
    """Les points gardés, du plus ancien au plus récent. Fichier absent ou illisible : aucun historique, le rapport s'en passe."""
    try:
        rows = json.loads(file.read_text(encoding="utf-8"))
        return sorted((Point(date.fromisoformat(r["jour"]), r["retours"], r["injections"], r["actions"], r["vigilance"]) for r in rows),
                      key=lambda p: p.day)
    except (OSError, ValueError, KeyError, TypeError):
        return []


def record(d: Deployment, file: Path, day: date | None = None) -> None:
    """Garde les chiffres du jour ; une deuxième synchro le même jour remplace la ligne."""
    new = point(d, day or date.today())
    days = {p.day: p for p in load(file)} | {new.day: new}
    write_json(file, [{"jour": day.isoformat(), "retours": p.retours, "injections": p.injections, "actions": p.actions,
                       "vigilance": p.vigilance} for day, p in sorted(days.items())])
