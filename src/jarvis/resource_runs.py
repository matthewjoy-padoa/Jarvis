"""Ce que le DAG d'un groupe a donné pour chacune de ses ressources : la vue « Ressources » de la colonne « Injections » le
montre comme si la ressource avait été lancée seule, quel que soit son jalon.

L'état vient des tâches de la ressource dans le run du groupe (AirflowSource.run_tasks, jamais leurs logs), pas de l'issue du
run : une ressource verte le reste quand une autre du même groupe a échoué. Le run le plus récent l'emporte, entre les groupes qui
traitent la ressource et son propre DAG.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from jarvis import dag_page, dag_report, group_view
from jarvis.models import KO, Deployment
from jarvis.sources import dags as dag_catalogue

WORKERS = 4  # groupes dont les tâches sont lues en même temps
UNREAD = "unread"  # Airflow n'a pas donné les tâches de ce run : seul son état est connu


@dataclass(frozen=True)
class Outcome:
    """Où en est une ressource d'après le dernier run d'un de ses groupes."""
    entry: dag_page.DagEntry  # le DAG du groupe
    state: str  # clé de group_view.COLORS
    text: str
    unlinked: int = 0  # lignes non liées par un lien obligatoire, d'après le rapport de fin

    @property
    def running(self) -> bool:
        """Le groupe tourne encore ; la ressource, elle, peut déjà être finie."""
        return self.entry.state == "run"

    @property
    def green(self) -> bool:
        return self.state == "ok"

    @property
    def group(self) -> str:
        """Couleur de sa pastille. Tâches non lues : celle de l'issue du run."""
        return dag_report.GROUPS[self.entry.state] if self.state == UNREAD else group_view.COLORS[self.state]

    @property
    def see(self) -> str:
        """Ce que dit le bouton qui ouvre le suivi de ce run."""
        return "Voir l'erreur" if self.group == KO else "Voir le suivi"


def off_catalogue(d: Deployment, states: dict, watches, stack: str) -> list[dag_page.DagEntry]:
    """Les DAGs lancés d'ici sur cet environnement et sortis du catalogue depuis : le clone de l'orchestrator est passé sur une
    branche qui ne les a pas. Ils ne se lancent plus, mais ce qu'un groupe a donné compte toujours, sauf si la ressource a été
    relancée seule après lui."""
    runs: dict[str, list] = {}
    for w in watches:
        if w.slug == d.slug and w.padoa_env == stack and w.dag_id not in states:
            runs.setdefault(w.dag_id, []).append(w)
    if not runs:
        return []
    known = {}  # {dag_id: DagEntry} ; les noms sont ceux que donne l'orchestrator (sync/dags/generer_catalogue.py)
    for g in dag_catalogue.all_groups(d.orchestrator):
        named = [(kind, g["groupe"], f"groupe {g['groupe']}", tuple(g["resources"])) for kind in dag_page.GROUP_KINDS]
        named += [(kind, r, r, (r,)) for kind in group_view.RESOURCE_KINDS for r in g["resources"]]
        for kind, what, name, resources in named:
            if (dag_id := f"{g['customer']}-{kind}-{what}") in runs:
                known[dag_id] = dag_page.DagEntry(dag_id, g["customer"], kind, name, resources, runs=runs[dag_id])
    return list(known.values())


def by_customer(entries, stack: str, run_tasks, report) -> dict[tuple[str, str], Outcome]:
    """{(client, ressource): ce que son groupe a donné}, seulement si ce run est plus récent que celui de son propre DAG. entries : les
    DAGs du client et leur dernier run (next_steps.dag_states, off_catalogue). run_tasks : AirflowSource.run_tasks.
    report(suivi) : le texte de son rapport de fin. Une ressource que le run a sautée, ou n'a pas traitée, garde son résultat d'avant."""
    runs: dict[tuple[str, str], list] = {}  # (client, ressource) → ses runs : deux clients d'une même fiche ne se remplacent pas
    for e in sorted(entries, key=dag_page.recency, reverse=True):
        if e.state != "none" and e.kind != dag_page.CED and not e.elsewhere(stack):
            for r in e.resources:
                runs.setdefault((e.customer, r), []).append(e)

    def load(e: dag_page.DagEntry) -> tuple[dict[str, list[dict]], dict[str, int]]:
        """(ses tâches par ressource, ses lignes non liées par ressource) ; pas de tâches : pas lues, ou aucune ne nomme une ressource."""
        tasks = group_view.by_resource(run_tasks(e.dag_id, e.run_id, e.state != "run"), e.resources)
        tasks.pop("", None)
        return tasks, dag_report.unlinked_by_resource(report(e.watch)) if e.watch and not e.watch.running else {}

    first = {found[0].dag_id: found[0] for found in runs.values() if found[0].is_group}
    with ThreadPoolExecutor(WORKERS) as pool:
        read = dict(zip(first, pool.map(load, first.values())))

    found: dict[tuple[str, str], Outcome] = {}
    for key, candidates in runs.items():
        for e in candidates:
            if not e.is_group:
                break  # son propre DAG est plus récent
            if e.dag_id not in read:
                read[e.dag_id] = load(e)
            by_resource, unlinked = read[e.dag_id]
            if not by_resource:
                found[key] = Outcome(e, "ok", "vert") if e.state == "ok" else Outcome(e, UNREAD, dag_page.STATES[e.state].lower())
                break
            tasks = by_resource.get(key[1], ())
            if all(t["state"] in ("skipped", "removed") for t in tasks):
                continue  # pas traitée par ce run : celui d'avant compte
            found[key] = Outcome(e, *group_view.from_tasks(tasks, e.state != "run", e.stopped), unlinked.get(key[1], 0))
            break
    return found


def by_name(found: dict[tuple[str, str], Outcome]) -> dict[str, Outcome]:
    """{ressource: Outcome}, une ligne par ressource : traitée chez deux clients, ce qui coince l'emporte. Sans un groupe
    en cours dont les tâches ne sont pas lues : sa ligne dit déjà qu'il tourne."""
    one: dict[str, Outcome] = {}
    for (_, resource), x in found.items():
        if not (x.running and x.state == UNREAD) and (resource not in one or one[resource].green):
            one[resource] = x
    return one
