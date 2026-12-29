"""Menu de gauche du cockpit (_cockpit_bar.html) : les pages d'un client avec leurs compteurs, l'environnement mis en avant et la
route du projet (ses jalons et où il en est). Présent sur toutes les pages ; les compteurs se relisent seuls (GET /menu/compteurs)."""

from dataclasses import dataclass
from datetime import date

from jarvis import cockpit, report
from jarvis.models import DONE, Deployment
from jarvis.rendu import compte

# (clé, dernier morceau de l'adresse sous /deploiements/<client>, icône, nom)
CLIENT_PAGES = (("cockpit", "", "home", "Cockpit"), ("actions", "actions", "todo", "Actions"), ("injections", "injections", "layers", "Injections"),
                ("dags", "dags", "flow", "DAGs"), ("pr", "pr", "pr", "PR"))  # les autres onglets d'un client se trouvent par la recherche (⌘K)
TEAM_PAGES = (("agents", "/agents", "bot", "Agents"), ("echeances", "/deadlines", "calendar", "Échéances"), ("clients", "/clients", "building", "Clients"))


def client_pages(d: Deployment | None) -> list[tuple]:
    """Les pages d'un client, comme TEAM_PAGES : (clé, adresse, icône, nom)."""
    return [(key, f"/deploiements/{d.slug}" + (f"/{end}" if end else ""), icon, name) for key, end, icon, name in CLIENT_PAGES] if d else []


def tabs(d: Deployment | None) -> list[tuple]:
    """La barre du bas, sur téléphone : (clé, adresse, icône, nom)."""
    pages = {page[0]: page for page in (("accueil", "/accueil", "home", "Accueil"), *client_pages(d), *TEAM_PAGES)}
    return [pages[key] for key in (("cockpit", "actions", "dags", "agents") if d else ("accueil", "clients", "agents"))]


@dataclass(frozen=True)
class Badge:
    """Un compteur du menu. waiting : quelque chose m'attend (ambre) ; live : quelque chose tourne (point qui bat)."""
    text: str = ""
    title: str = ""
    waiting: bool = False
    live: bool = False


def _count(n: int, what: str) -> Badge:
    return Badge(str(n), compte(n, what)) if n else Badge()


def badges(d: Deployment | None, *, waiting: int, dags_running: int, agents_running: int, agents_waiting: int) -> dict[str, Badge]:
    """Compteurs du menu, par clé de page. waiting : ce que ce client attend de moi (agents, enchaînements arrêtés) ; les agents
    sont ceux de tous les clients, comme leur page."""
    found = {"agents": Badge(str(agents_waiting), compte(agents_waiting, "t'attend", "t'attendent"), waiting=True) if agents_waiting
             else Badge(str(agents_running), f"{agents_running} au travail", live=True) if agents_running else Badge()}
    if d is None:
        return found
    counts = d.injection_groups
    total = sum(counts.values())
    return found | {
        "cockpit": Badge(str(waiting), compte(waiting, "chose t'attend", "choses t'attendent"), waiting=True) if waiting else Badge(),
        "actions": _count(d.open_actions, "action ouverte"),
        "injections": Badge(f"{counts[DONE]}/{total}", f"{counts[DONE]} sur {total} terminées") if total else Badge(),
        "dags": Badge(str(dags_running), f"{dags_running} en cours", live=True) if dags_running else Badge()}


def current_page(path: str, d: Deployment | None) -> str:
    """La page du menu où l'on est, d'après l'adresse ; "" : aucune (réglages, carte ouverte en grand…)."""
    return next((key for key, url, *_ in [*client_pages(d), *TEAM_PAGES] if path.rstrip("/") == url or (key != "cockpit" and path.startswith(f"{url}/"))), "")


def route(d: Deployment | None) -> dict:
    """La route du projet : ses jalons, de haut en bas, et l'environnement Padoa de l'étape."""
    if d is None:
        return {"marks": [], "stack": ""}
    return {"marks": report.milestones(d, date.today()), "stack": cockpit.STAGES[cockpit.stage_index(d)].stack}
