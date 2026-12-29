"""Les vérifications faites à l'ouverture de « Lancer le jalon » : chaque DAG peut-il partir, et sinon comment régler le problème ?

Pour chaque DAG du jalon (next_steps.milestone_plan) :
- dans Airflow, par l'aperçu d'air.py (AirflowSource.preview, le même contrôle que le lancement ; lecture seule) : Airflow
  répond, le DAG existe, il est chargé ;
- autour de lui : un run en cours à laisser finir, une ressource dont il a besoin qui n'est pas prête ;
- d'après son dernier run sur cet environnement : en échec, incomplet, mappings à compléter ;
- pour un DAG de groupe, chacune de ses ressources (cockpit.group_risks).

Un problème n'est jamais un mur : il vient avec de quoi le régler (Fix), ou se règle seul (un run en cours : l'enchaînement
attend sa fin). Seul un DAG qu'Airflow ne connaît pas ne peut pas être coché ; tous les autres se lancent quand même si la
personne le décide. Rien n'est lancé d'ici.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from jarvis import cockpit, dag_page, next_steps
from jarvis.models import DONE, IN_PROGRESS, KO, TODO, Deployment, first_milestone
from jarvis.sources import ALREADY_RUNNING, MISSING

READY, GREEN, RUNS, HELD, UNSEEN, BLOCKED = "Prêt", "Déjà réussi", "En cours", "Pas coché", "Non vérifié", "Bloqué"
COLORS = {READY: DONE, GREEN: DONE, RUNS: IN_PROGRESS, HELD: TODO, UNSEEN: TODO, BLOCKED: KO}
STOP, WARN, INFO = "stop", "warn", "info"  # ne peut pas partir ; bon à savoir, sans rien retenir ; se règle seul
# Ce qui règle un problème (Fix.kind) : ajouter des DAGs avant, créer un DAG, ouvrir un suivi, activer le client dans
# Airflow, confier la recherche de la cause à un agent.
ADD, CREATE, SEE, ACTIVATE, AGENT = "add", "create", "see", "activate", "agent"
CATEGORY = "déblocage DAG"  # AgentRun.category des discussions ouvertes par AGENT
WORKERS = 4  # aperçus demandés en même temps : chacun est un air.py, qui fait trois lectures dans Airflow
MAPPINGS_NAMED = 3


@dataclass(frozen=True)
class Fix:
    kind: str
    label: str
    value: tuple[str, ...] = ()  # DAGs à ajouter, ressource à créer, numéro du suivi, client à activer


@dataclass(frozen=True)
class Note:
    text: str
    level: str = WARN
    fix: Fix | None = None


@dataclass
class Line:
    """Un DAG du jalon : ce qu'il y a à en dire, les runs à laisser finir avant lui, et s'il est coché d'avance."""
    entry: dag_page.DagEntry
    notes: list[Note] = field(default_factory=list)
    after: list[dag_page.DagEntry] = field(default_factory=list)  # DAGs en cours : l'enchaînement attend leur fin avant lui
    needs_green: set[str] = field(default_factory=set)  # parmi eux, ceux qui doivent finir vert ; les autres ne font que se chevaucher
    runs_here: bool = False  # il tourne déjà sur cet environnement : on attend sa fin, on ne le relance pas
    held: bool = False  # pas coché d'avance ; la personne peut le cocher quand même
    green: bool = False  # tout ce qu'il traite est déjà vert sur cet environnement
    unseen: bool = False  # Airflow n'a rien pu dire : jamais « Prêt »
    checked: bool = False

    @property
    def blocked(self) -> bool:
        return any(n.level == STOP for n in self.notes)

    @property
    def verdict(self) -> str:
        return (BLOCKED if self.blocked else UNSEEN if self.unseen else RUNS if self.runs_here else HELD if self.held
                else GREEN if self.green else READY)

    @property
    def color(self) -> str:
        return COLORS[self.verdict]


@dataclass
class Checks:
    lines: list[Line]
    problem: str = ""  # ce qui empêche tout lancement (Airflow non configuré, injoignable…) : dit une fois, pas par DAG

    @property
    def counts(self) -> dict[str, int]:
        return {v: n for v in COLORS if (n := sum(line.verdict == v for line in self.lines))}

    @property
    def launchable(self) -> bool:
        return not self.problem and any(not line.blocked for line in self.lines)


def previews(dag_ids: list[str], stack: str, preview) -> tuple[dict, str]:
    """({dag_id: aperçu d'air.py}, ce qui empêche tout lancement). Le premier DAG passe seul : si Airflow ne répond pas, ou
    n'est pas réglé, cela vaut pour tous, inutile d'attendre autant d'échecs que de DAGs."""
    if not dag_ids:
        return {}, ""
    first = preview(dag_ids[0], stack)
    if not first.ok and first.kind != MISSING:
        return {}, first.message
    with ThreadPoolExecutor(WORKERS) as pool:
        rest = pool.map(lambda dag_id: preview(dag_id, stack), dag_ids[1:])
        return dict(zip(dag_ids, [first, *rest])), ""


def not_loaded(entry: dag_page.DagEntry, message: str, loading) -> Note:
    """Un DAG qu'Airflow refuse, avec sa cause probable et ce qui la règle. loading : sources.airflow.Loading du client."""
    if loading.active is False:
        return Note(f"pas chargé dans Airflow : {entry.customer} n'est pas dans ses clients actifs", STOP, Fix(ACTIVATE, "Activer le client", (entry.customer,)))
    find = Fix(AGENT, "Chercher la cause")
    if loading.broken:
        return Note(f"pas chargé dans Airflow, qui a des fichiers en erreur d'import : {', '.join(loading.broken[:3])}", STOP, find)
    return Note(message, STOP, find)


def _runs_here(entry: dag_page.DagEntry, stack: str) -> bool:
    """Il tourne sur cet environnement, d'après Airflow ou d'après le suivi de Jarvis : le relevé d'Airflow a quelques secondes
    de retard, un DAG tout juste lancé n'y est pas (entry.runs : ses suivis ici, next_steps.dag_states)."""
    return any(w.running for w in entry.runs) or entry.state == "run" and (entry.airflow is None or entry.airflow.get("env") in ("", None, stack))


def _runs_say(line: Line, running: list, stack: str, wants: set[str]) -> None:
    """Les runs en cours qui le concernent : le sien, celui d'un DAG de la même ressource, celui d'une ressource nécessaire."""
    entry, mine = line.entry, set(line.entry.resources)
    if entry in running:
        line.runs_here = True
        line.after.append(entry)
        line.needs_green.add(entry.dag_id)
        line.notes.append(Note(f"tourne déjà sur {stack} : l'enchaînement attend sa fin, puis continue", INFO))
        return
    if entry.state == "run":  # sur un autre environnement
        line.after.append(entry)
        line.notes.append(Note(f"tourne en ce moment sur {entry.airflow.get('env')} : il partira ici après la fin de ce run", INFO))
    for other in running:
        if (shared := sorted(set(other.resources) & (mine | wants))) and other is not entry:
            line.after.append(other)
            if wants & set(other.resources):
                line.needs_green.add(other.dag_id)
            line.notes.append(Note(f"partira après la fin de {other.dag_id}, en cours ({', '.join(shared)})", INFO))


def _green(entry: dag_page.DagEntry, states: dict) -> bool:
    """Son dernier run est vert ; pour un groupe : le dernier run de chacune de ses ressources, par lui ou par son propre DAG."""
    if not entry.is_group:
        return entry.state == "ok"
    own = [[e for e in states.values() if r in e.resources and e.customer == entry.customer and e.kind != dag_page.CED and (e is entry or not e.is_group)] for r in entry.resources]
    return all((last := dag_page.latest(of)) and last.state == "ok" for of in own)


def _airflow_says(line: Line, result, loading) -> None:
    if not result.ok and result.kind != MISSING:  # délai dépassé, accès refusé… : rien n'est dit du DAG
        line.unseen = line.held = True
        line.notes.append(Note(f"{result.message} Revérifie, ou coche-le pour lancer quand même"))
        return
    if not result.ok:
        line.notes.append(not_loaded(line.entry, result.message, loading(line.entry.customer)))
        return
    if result.kind == ALREADY_RUNNING and line.entry not in line.after:  # Jarvis ne sait pas lequel : il ne peut pas l'attendre
        line.held = True
        line.notes.append(Note("un run de ce DAG est déjà en cours dans Airflow, et Jarvis ne peut pas le suivre : attends sa fin, sinon l'enchaînement s'arrêtera sur ce DAG"))


def _unready(line: Line, d: Deployment, settled: set[str], states: dict, needs: dict) -> dict[str, list]:
    """Les ressources dont ce DAG a besoin et qui ne sont pas prêtes, avec leurs cartes d'injection à faire. Ce qu'il faut à
    une ressource déjà prête (verte ici, ou terminée dans Notion) ne le concerne plus, ni à une ressource de settled (en
    cours, ou lancée avant lui : sa propre ligne le dit)."""
    follow, seen, found = list(line.entry.resources), set(line.entry.resources), {}
    while follow:
        for resource in needs.get(follow.pop(), set()) - seen:
            seen.add(resource)
            if resource in settled:
                continue
            cards = [a for a in d.injection_cards if resource in a.resources]
            left = [a for a in cards if a.group != DONE]
            green = any(e.state == "ok" and resource in e.resources and e.kind != dag_page.CED for e in states.values())
            if green or (cards and not left):
                continue
            follow.append(resource)
            if left:
                found[resource] = left
    return dict(sorted(found.items()))


def _needs_say(line: Line, d: Deployment, before: dict[str, Line], states: dict, needs: dict, wants: set[str], milestone: int | None, by_groups: bool, planned_dags: set[str]) -> None:
    """Les ressources dont ce DAG a besoin : bloquées dans ce jalon, ou pas prêtes ailleurs. Celles prévues à un jalon suivant
    sont seulement signalées : l'ordre des jalons est un choix, et une dépendance ne sert pas chez tous les clients."""
    waited = {r for e in line.after for r in e.resources}
    for resource in sorted(wants - waited):
        if (first := before.get(resource)) and first.blocked:
            line.held = True
            line.notes.append(Note(f"il lui faut {resource}, et {first.entry.dag_id} est bloqué : règle-le d'abord, ou coche pour lancer quand même"))
    unready, planned = [], {}
    for resource, cards in _unready(line, d, waited | set(before), states, needs).items():
        number = first_milestone(cards)
        if None not in (number, milestone) and number > milestone:
            planned.setdefault(number, []).append(resource)
        else:
            unready.append(resource)
    if planned:
        line.notes.append(Note("lié aussi à des ressources prévues plus tard : "
                               + " ; ".join(f"{', '.join(names)} (jalon {number})" for number, names in sorted(planned.items())), INFO))
    risk = "sinon des lignes risquent de ne pas se lier"
    if (with_dag := [r for r in unready if next_steps.dags_before(states, r, by_groups)]):
        # Déjà dans la liste, plus loin : deux groupes ont besoin l'un de l'autre, l'ajouter ne changerait rien.
        after = [r for r in with_dag if all(e.dag_id in planned_dags for e in next_steps.dags_before(states, r, by_groups))]
        if after:
            line.notes.append(Note(f"il lui faut {', '.join(after)}, {'injectée' if len(after) == 1 else 'injectées'} plus loin dans la liste, qui a aussi besoin de lui : "
                                   "si des lignes ne se lient pas, relance-le à la fin"))
    if (addable := [r for r in with_dag if r not in after] if with_dag else []):
        dags = list(dict.fromkeys(e.dag_id for r in addable for e in next_steps.dags_before(states, r, by_groups)))
        line.notes.append(Note(f"il lui faut {', '.join(addable)}, pas encore {'terminée' if len(addable) == 1 else 'terminées'} : {risk}",
                               fix=Fix(ADD, "Lancer avant" if len(dags) == 1 else f"Lancer les {len(dags)} avant", tuple(dags))))
    for resource in unready:
        if resource not in with_dag:
            line.notes.append(Note(f"il lui faut {resource}, qui n'a pas de DAG : {risk}", fix=Fix(CREATE, "Créer son DAG", (resource,))))


def _last_run_says(line: Line, d: Deployment, stack: str, mappings: list) -> None:
    entry, watch = line.entry, line.entry.last
    if line.runs_here:
        return
    if entry.state == "ko":
        line.notes.append(Note(f"dernier run en échec sur {stack} : s'il échoue encore, « Réparer seul » le confie à un agent",
                               fix=watch and Fix(SEE, "Voir l'erreur", (str(watch.id),))))
    elif entry.state == "warn":
        line.notes.append(Note(f"dernier run réussi mais incomplet sur {stack} : des tâches ont échoué", fix=watch and Fix(SEE, "Voir le suivi", (str(watch.id),))))
    if (missing := [m for m in mappings if m.watch.dag_id == entry.dag_id]):
        more = f" et {len(missing) - MAPPINGS_NAMED} de plus" if len(missing) > MAPPINGS_NAMED else ""
        line.notes.append(Note(f"mappings à compléter, vus au dernier run : {', '.join(m.name for m in missing[:MAPPINGS_NAMED])}{more}",
                               fix=Fix(SEE, "Voir les mappings", (str(missing[0].watch.id),))))
    if entry.kind == "transform_and_load":
        line.notes.append(Note("pas d'ETL, seulement un transform & load : rien n'est extrait, il relit les fichiers du dernier extract"))
    elif entry.is_group:  # sans les dépendances : _needs_say les regarde, en tenant compte du reste du jalon
        line.notes += [Note(risk) for risk in cockpit.group_risks(d, entry.resources, entry.kind == "etl_group", {})]


def check(d: Deployment, entries: list, states: dict, needs: dict, stack: str, mappings: list, limit: int, seen: dict | None = None,
          problem: str = "", loading=None, milestone: int | None = None, by_groups: bool = False) -> Checks:
    """Le verdict de chaque DAG (entries, dans l'ordre de lancement). seen : les aperçus d'Airflow (previews) ; sans eux, seul
    ce que Jarvis sait déjà est regardé (contrôle refait au moment du lancement, main.chain_start). loading(client) : pourquoi
    ses DAGs manquent (AirflowSource.loading), demandé seulement si l'un d'eux est refusé, une fois par client. Cochés
    d'avance : tous ceux qui peuvent partir et ne sont pas déjà verts, dans la limite d'un enchaînement ; s'il n'y en a aucun, les verts :
    « Lancer » relance le jalon. milestone : le numéro
    du jalon lancé. by_groups : il se lance par groupes, une ressource nécessaire peut donc venir de son groupe."""
    running, needed, asked = [e for e in states.values() if _runs_here(e, stack)], dag_page.all_needs(needs), {}

    def why(customer: str):
        if customer not in asked:
            asked[customer] = loading(customer)
        return asked[customer]

    lines, before = [], {}
    for entry in entries:
        line = Line(entry, unseen=bool(problem), green=_green(entry, states))
        wants = {r for own in entry.resources for r in needed(own)} - set(entry.resources)  # ce qu'il lui faut, directement ou non
        _runs_say(line, running, stack, wants)
        if seen and entry.dag_id in seen:
            _airflow_says(line, seen[entry.dag_id], why)
        _needs_say(line, d, before, states, needs, wants, milestone, by_groups, {e.dag_id for e in entries})
        _last_run_says(line, d, stack, mappings)
        lines.append(line)
        before |= {r: line for r in entry.resources}
    free = [] if problem else [line for line in lines if not line.blocked and not line.held]
    for line in ([line for line in free if not line.green] or free)[:limit]:
        line.checked = True
    return Checks(lines, problem)


def brief(d: Deployment, dag_id: str, stack: str, loading) -> str:
    """Le message envoyé à l'agent chargé de trouver pourquoi Airflow ne charge pas ce DAG."""
    known = {True: "Le client est bien dans la Variable active_clients.", False: "Le client n'est PAS dans la Variable active_clients.",
             None: "Je n'ai pas pu lire la Variable active_clients."}[loading.active]
    broken = f"Fichiers de DAG en erreur d'import d'après Airflow : {', '.join(loading.broken)}." if loading.broken else "Airflow ne signale aucun fichier en erreur d'import."
    return (f"Airflow ne charge pas le DAG {dag_id} (client {d.client}, {', '.join(d.orchestrator)}), que je veux lancer sur {stack}. {known} {broken}\n\n"
            "Trouve pourquoi, dans ce clone de l'orchestrator, sur sa branche actuelle : la déclaration du client et de ses DAGs (dags/config_deployment.py), "
            "les fichiers du client et de son logiciel, une erreur d'import, ou un DAG qui n'existe que sur une autre branche.\n\n"
            "Donne la cause en une phrase avec le fichier et la ligne, puis le correctif que tu proposes ; attends mon accord avant de modifier quoi que ce "
            "soit. Ne lis aucun log Airflow et ne lance aucun DAG.")
