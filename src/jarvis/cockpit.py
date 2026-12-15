"""Cockpit : l'écran d'un client rangé par étape du projet (interface choisie par navigateur, cookie INTERFACE_COOKIE de main.py).

L'étape se déduit des jalons déjà lus dans Notion : aucun réglage. Chaque étape choisit les trois colonnes de l'écran, ses
deux raccourcis et l'environnement Padoa mis en avant ; le reste de Jarvis reste joignable par le menu « ⋯ » et par ⌘K.
Ce découpage est une proposition : tout ce qui le décide est dans STAGES (dans l'ordre du projet) et stage_index."""

from dataclasses import dataclass
from datetime import date

from jarvis.models import GROUP_RANK, TODO, Deployment


@dataclass(frozen=True)
class Stage:
    key: str
    label: str
    purpose: str
    columns: tuple[str, str, str]  # blocs de cockpit.html, de gauche à droite
    links: tuple[tuple[str, str], ...]  # (libellé, chemin avec {slug}) : raccourcis de l'étape
    since: str = ""  # jalon qui ouvre l'étape (clé de Deployment.milestones) ; vide : la première, et la dernière (fin du projet)
    stack: str = ""  # environnement Padoa (main.PADOA_STACKS) mis en avant à cette étape


REPORT = ("État des lieux", "/deploiements/{slug}/rapport/etat-des-lieux")
STAGES = (
    Stage("cadrage", "Cadrage", "Poser le projet : configuration, liens, règles de reprise.",
          ("a_traiter", "mise_en_place", "regles"),
          (("Configuration", "/clients/{slug}/configuration"), ("Liens du client", "/clients/{slug}/liens"))),
    Stage("construction", "Construction", "Injecter sur snap et corriger jusqu'à la première recette.",
          ("a_traiter", "injections", "en_cours"),
          (("Injections", "/deploiements/{slug}/injections"), ("PR", "/deploiements/{slug}/pr")), since="reception_donnees", stack="snap"),
    Stage("recette", "Recette", "Traiter les retours du client et réinjecter jusqu'au freeze.",
          ("retours", "injections", "en_cours"),
          (("Recette", "/deploiements/{slug}/recette"), REPORT), since="recette_1", stack="snap-recette"),
    Stage("mise-en-production", "Mise en production", "Lever ce qui bloque, puis passer en production.",
          ("bloquants", "injections", "en_cours"),
          (("Injections", "/deploiements/{slug}/injections"), REPORT), since="freeze"),
    Stage("apres", "Après le déploiement", "Suivre les remontées, fermer ce qui reste, faire le bilan.",
          ("remontees", "reste_ouvert", "bilan"),
          (("Accompagnement", "/deploiements/{slug}/accompagnement"), REPORT)),
)


def stage_index(d: Deployment, today: date | None = None) -> int:
    """Étape du projet (indice dans STAGES) : la dernière une fois la dernière mise en service passée (lot 2 compris) ou le
    client archivé ; sinon la plus avancée dont le jalon d'ouverture est atteint. Un jalon absent ne compte pas : sans aucune
    date, le projet est au cadrage."""
    today = today or date.today()
    if d.ended_on(today):
        return len(STAGES) - 1
    return max((i for i, s in enumerate(STAGES) if s.since in d.milestones and d.milestones[s.since] <= today), default=0)


def pick_stage(d: Deployment, asked: str = "") -> tuple[int, int]:
    """(étape affichée, étape du projet) : « Autre étape » affiche l'écran d'une autre étape (asked : sa clé) sans rien changer
    au projet ; une clé inconnue vaut l'étape du projet."""
    real = stage_index(d)
    return next((i for i, s in enumerate(STAGES) if s.key == asked), real), real


def setup_steps(d: Deployment) -> list[dict]:
    """Mise en place d'un client (colonne du cadrage) : ce que Jarvis sait vérifier seul, et où le régler (une page de
    Jarvis, le bouton de synchro de l'écran, ou Notion pour les dates)."""
    config, links = f"/clients/{d.slug}/configuration", f"/clients/{d.slug}/liens"
    steps = [
        ("Client configuré dans Jarvis", d.configured, config),
        ("Dashboard Notion relié", bool(d.notion_url), config),
        ("Première synchro Notion faite", not d.pending and d.last_sync is not None, "#synchro"),
        ("Client de l'orchestrator renseigné", bool(d.orchestrator), config),
        ("Liens du client (Drive, stacks)", bool(d.drive or d.links or d.stacks), links),
        ("Dates de réception des données et de freeze", {"reception_donnees", "freeze"} <= d.milestones.keys(), d.notion_url or config),
    ]
    return [{"label": label, "done": done, "href": href} for label, done, href in steps]


def open_first(items):
    """Lignes d'une colonne (actions, retours) : KO d'abord, puis en cours, puis le reste ; à statut égal, l'échéance la plus
    proche. Un statut « à classer » se range avec « à faire »."""
    return sorted(items, key=lambda x: (GROUP_RANK.get(x.group, GROUP_RANK[TODO]), x.due or date.max))
