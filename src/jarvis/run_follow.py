"""Le suivi d'un run de DAG, étape par étape : ce que montrent la carte « suivi » du cockpit et la page du suivi (_run_follow.html).

Le déroulé vient de l'état des tâches dans Airflow (AirflowSource.run_tasks, jamais leurs logs), rangées dans l'ordre où elles
passent : préparation, puis pour chaque ressource extraction, transformation, nettoyage, comparaison, injection, et la fin du
run. Un DAG d'une ressource montre directement ses étapes ; un DAG de groupe, ses ressources d'abord. La cause d'un échec, les
relances et le résultat viennent du suivi lui-même (sources/dag_watch.py) : son journal et son rapport de fin.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import groupby
from urllib.parse import quote

from jarvis import dag_report, group_view
from jarvis.cockpit import MAPPING_LINE
from jarvis.group_view import AFTER_FAILURE, BLOCKED, FAILED, FINISHED, RUNNING
from jarvis.sources.dag_watch import CLEAR, NOTIF, payload

PREPARATION = {"check_connections", "wake_up_backend", "manage_dag_params"}  # première partie du nom d'une tâche
FIRST, END, ALL = "Préparation", "Fin du run", "Tâches du run"
STAGES = ("Extraction", "Transformation", "Nettoyage", "Comparaison avec la base", "Injection", "Fin de la ressource")
STATES = {"success": "réussi", "skipped": "sautée", "removed": "retirée", "failed": "en échec", BLOCKED: "pas lancée : une tâche avant elle a échoué", "queued": "en file"}
COLORS = {**group_view.COLORS, "none": "other", "wait": "other", "blocked": "other"}  # en rouge : ce qui a échoué, pas ce qui en découle
CAUSE = re.compile(r"^❌ .+? · (?P<task>\S+) : (?P<why>.+)$", re.S)  # notification d'air.watch pour une tâche qu'il ne relance pas
RELAUNCH = re.compile(rf"^{CLEAR}(?P<task>\S+) \((?P<n>\d+)/(?P<limit>\d+)\) :\s*(?P<why>.*)$")
START = re.compile(r"^Suivi de .+ \(relances max (?P<limit>\d+) par tâche, toutes les (?P<every>\d+) s\)$")  # première ligne d'air.watch


@dataclass
class Part:
    """Un morceau du déroulé : une étape, une ressource, ou une tâche (sans rien dessous)."""
    name: str
    state: str  # clé de COLORS
    text: str
    took: timedelta | None = None  # sa durée, une fois fini
    since: str = ""  # date ISO de départ de ce qui tourne
    parts: list["Part"] = field(default_factory=list)
    why: str = ""  # tâche en échec : ce qu'en dit le suivi
    url: str = ""  # tâche en échec : sa page dans Airflow
    begin: datetime | None = None  # sa place dans le temps (barres du déroulé) ; None : rien n'a tourné
    end: datetime | None = None  # None : elle tourne encore

    @property
    def color(self) -> str:
        return COLORS[self.state]


@dataclass(frozen=True)
class Mapping:
    """Un mapping à compléter d'après le rapport de fin, avec ses textes prêts à coller."""
    name: str
    values: int
    volume: str
    copies: list[tuple[str, str]]  # (pour qui, texte)


@dataclass
class Follow:
    parts: list[Part] | None  # None : Airflow n'a pas donné les tâches
    done: int = 0
    total: int = 0
    now: str = ""  # ce qui tourne, en clair
    broken: list[tuple[str, Part]] = field(default_factory=list)  # (où, tâche en échec)
    before: timedelta | None = None  # durée du dernier run vert du même DAG sur le même environnement
    events: list[str] = field(default_factory=list)  # le journal du suivi, ligne par ligne, en clair
    causes: dict[str, str] = field(default_factory=dict)  # sans les tâches d'Airflow : tâche en échec → sa cause, d'après le journal
    remarks: list[str] = field(default_factory=list)  # run fini : ce qu'il faut regarder et que rien d'autre ne montre (dag_report.notes)
    volumes: tuple[list[str], list[list[str]]] | None = None  # (colonnes, lignes) : injecté et comparé, une ligne par ressource
    mappings: list[Mapping] = field(default_factory=list)
    report: list[tuple[str, str]] = field(default_factory=list)  # (titre, Markdown) des autres parties du rapport de fin
    url: str = ""  # le run dans Airflow
    span: tuple[datetime, datetime] | None = None  # du départ du run à sa fin, ou à maintenant

    def bars(self, part: Part) -> list[tuple[float, float, str]]:
        """Les barres d'une ligne du déroulé : (début, largeur, couleur), en % de la durée du run ; une ressource en a une par étape."""
        if part.parts and any(p.parts for p in part.parts):
            return [bar for p in part.parts for bar in self.bars(p)]
        if not self.span or not part.begin or (whole := (self.span[1] - self.span[0]).total_seconds()) <= 0:
            return []
        at = lambda day: round(100 * min(max((day - self.span[0]).total_seconds() / whole, 0), 1), 1)
        left = at(part.begin)
        return [(left, round(at(part.end or self.span[1]) - left, 1), part.color)]


def _date(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def _times(tasks: list[dict]) -> dict:
    """La durée de ces tâches, de la première partie à la dernière finie ; tant qu'il en reste, le départ de celles qui tournent."""
    starts, ends = ([d for t in tasks if (d := _date(t.get(key)))] for key in ("start", "end"))
    begin = {"begin": min(starts)} if starts else {}
    if (active := [t["start"] for t in tasks if t["state"] in RUNNING and t["start"]]):
        return {"since": min(active), **begin}
    place = {**begin, "end": max(ends)} if starts and ends else begin
    over = all(t["state"] in FINISHED | FAILED | {BLOCKED} for t in tasks)
    return {"took": place["end"] - place["begin"], **place} if over and "end" in place else place


def _label(task: dict) -> str:
    """Son nom chez air.py (air.ti_label)."""
    return task["task"] + (f"[{task['index']}]" if task.get("index", -1) >= 0 else "")


def _task(tasks: list[dict], over: bool, causes: dict[str, str], url: str) -> Part:
    """Une tâche ; plusieurs entrées : elle est découpée en lots."""
    first, name = tasks[0], group_view.step(tasks[0]["task"])
    state, _ = group_view.from_tasks(tasks, over)
    failed = [t for t in tasks if t["state"] in FAILED]
    if len(tasks) > 1:
        text = f"{sum(t['state'] in FINISHED for t in tasks)}/{len(tasks)} lots" + (f", {len(failed)} en échec" if failed else "")
    elif first["state"] in RUNNING:
        text = "en cours"
    elif first["state"] in AFTER_FAILURE:
        text = "nouvel essai prévu"
    else:
        text = STATES.get(first["state"], "pas lancée" if over else "en attente")
    if (tries := max(t.get("tries") or 0 for t in tasks)) > 1:
        text += f" · {tries} essais"
    part = Part(name, state, text, **_times(tasks))
    if failed:
        index = failed[0].get("index", -1)
        part.why = next((causes[label] for t in failed if (label := _label(t)) in causes), "")
        part.url = url and f"{url}/tasks/{quote(first['task'], safe='')}" + (f"/mapped/{index}" if index >= 0 else "")
    return part


def _stage(task_id: str) -> str:
    """L'étape d'une tâche dans le traitement de sa ressource."""
    *blocks, leaf = task_id.split(".")
    if any(b.startswith("extract_") for b in blocks):
        return "Extraction"
    if leaf in ("download_source_files", "transform"):
        return "Transformation"
    if leaf == "clean":
        return "Nettoyage"
    if leaf.startswith("compare_and_identify"):
        return "Comparaison avec la base"
    if leaf.startswith("load") or leaf == "branch_loader_sql" or any(b.startswith("loader_sql") for b in blocks):
        return "Injection"
    return "Fin de la ressource"


def _by(tasks: list[dict], key) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {}
    for t in tasks:
        found.setdefault(key(t), []).append(t)
    return found


def parts_of(tasks: list[dict], resources: list[str], over: bool, causes: dict[str, str], url: str = "") -> list[Part]:
    """Le déroulé du run. resources : celles du DAG au catalogue, dans l'ordre ; une ressource que seules ses tâches nomment suit."""
    def part(name: str, found: list[dict], inside: list[Part] | None = None) -> Part:
        """Une ressource (inside : ses étapes), ou une étape : ses tâches, dans l'ordre de leur départ."""
        if inside is None:
            inside = [_task(batch, over, causes, url) for batch in _by(sorted(found, key=lambda t: t["start"] or "9"), lambda t: t["task"]).values()]
        return Part(name, *group_view.from_tasks(found, over), **_times(found), parts=inside)

    known = [*resources, *sorted(group_view.resources_in(tasks) - set(resources))]
    by_resource = _by(tasks, lambda t: group_view.owner(t["task"], set(known)))
    others = by_resource.pop("", [])
    last = END if by_resource else ALL
    around = _by(others, lambda t: FIRST if t["task"].split(".")[0] in PREPARATION or _stage(t["task"]) == "Extraction" else last)
    of_resource = {}
    for name in (r for r in known if r in by_resource):
        stages = _by(by_resource[name], lambda t: _stage(t["task"]))
        of_resource[name] = [part(stage, stages[stage]) for stage in STAGES if stage in stages]
    if len(of_resource) == 1:
        middle = next(iter(of_resource.values()))
    else:
        middle = [part(name, by_resource[name], stages) for name, stages in of_resource.items()]
    first, end = ([part(name, around[name])] if name in around else [] for name in (FIRST, last))
    return first + middle + end


def _failures(parts: list[Part], where: tuple[str, ...] = ()) -> list[tuple[str, Part]]:
    found = []
    for p in parts:
        found += _failures(p.parts, (*where, p.name)) if p.parts else [(" · ".join(where), p)] if p.state == "ko" else []
    return found


def told(log: str) -> tuple[dict[str, str], list[str]]:
    """Ce que dit le journal du suivi : la cause de chaque tâche en échec qu'il ne relance pas, et toutes ses lignes, dites en
    clair, dans l'ordre ; une ligne répétée d'affilée est comptée (« × 12 »). Le rapport de fin, que le journal recopie, a sa place à l'écran (dag_report.sections)."""
    causes, events, in_report = {}, [], False
    for line in filter(None, map(str.strip, log.splitlines())):
        if (m := START.match(line)):
            in_report = False
            events.append(f"{'Suivi repris' if events else 'Suivi démarré'} : {m['limit']} relance{'s' if int(m['limit']) > 1 else ''} au plus par tâche, vérifié toutes les {m['every']} s")
        elif line.startswith("## "):
            in_report = True  # le rapport recopié, jusqu'à une éventuelle reprise du suivi
        elif in_report:
            continue
        elif line.startswith(NOTIF.strip()):
            msg = str((payload(line, NOTIF) or {}).get("msg", ""))
            if (m := CAUSE.match(msg)):
                why, _, error = m["why"].partition(". Va voir : ")
                causes[m["task"]] = f"{error} ({why})" if error else why
                msg = f"❌ {group_view.step(m['task'])} en échec : {causes[m['task']]}"
            if msg:
                events.append(msg)
        elif (m := RELAUNCH.match(line)):
            events.append(f"↻ {group_view.step(m['task'])} relancée ({m['n']}/{m['limit']})" + (f" : {m['why']}" if m["why"] else ""))
        else:
            events.append(line)
    repeated = [(text, len(list(same))) for text, same in groupby(events)]
    return causes, [f"{text} × {n}" if n > 1 else text for text, n in repeated]


HEADERS = {"resource": "Ressource", "create": "Créées", "update": "Mises à jour", "in flow only": "Absentes de la base", "flow ≠ db": "Différentes de la base",
           "not linked mandatory": "Non liées, lien obligatoire", "not linked optional": "Non liées, lien facultatif"}  # colonnes d'air.build_report
ALERT = HEADERS["not linked mandatory"]  # la colonne où tout ce qui n'est pas zéro est à regarder
VOLUMES = (dag_report.SECTIONS["Volumétrie injectée (loader)"], dag_report.SECTIONS["Compare and identify"])
MAPPINGS = "Mappings manquants"
COPIES = (("`mappings.py`", "le code"), ("Excel", "la feuille"), ("Slack", "Slack"))  # début de la ligne d'avant chaque bloc à coller → pour qui
BLOCK = re.compile(r"^(?P<label>\S[^\n]*) :\n```\w*\n(?P<text>.*?)^```$", re.M | re.S)


def _volumes(bodies: list[str]) -> tuple[list[str], list[list[str]]] | None:
    """Les tableaux du chargement et de la comparaison réunis : une ligne par ressource. None : aucun."""
    heads, by_resource = [], {}
    for rows in filter(None, map(dag_report.table, bodies)):
        for name, *cells in rows[1:]:
            by_resource.setdefault(name, {}).update(zip(rows[0][1:], cells))
        heads += [h for h in rows[0][1:] if h not in heads]
    named = [HEADERS["resource"], *(HEADERS.get(h, h[:1].upper() + h[1:]) for h in heads)]
    return (named, [[name, *(cells.get(h, "–") for h in heads)] for name, cells in by_resource.items()]) if by_resource else None


def _missing(body: str) -> list[Mapping]:
    """Les mappings manquants du rapport, avec leurs blocs à coller."""
    found = list(MAPPING_LINE.finditer(body))
    ends = [m.start() for m in found[1:]] + [len(body)]
    who = lambda label: next((name for start, name in COPIES if label.startswith(start)), label)
    return [Mapping(m["name"], int(m["values"]), m["volume"].strip(), [(who(b["label"]), b["text"].rstrip("\n")) for b in BLOCK.finditer(body[m.end():end])])
            for m, end in zip(found, ends)]


def _result(report: str, broken: bool) -> dict:
    """Le rapport de fin, rangé : volumes et mappings à part, le reste partie par partie. Les tâches en échec que l'écran montre déjà n'y sont plus."""
    parts = dag_report.sections(report)
    volumes = _volumes([body for title, body in parts if title.startswith(VOLUMES)])
    mappings = [m for title, body in parts if title.startswith(MAPPINGS) for m in _missing(body)]
    shown = (*(VOLUMES if volumes else ()), *((MAPPINGS,) if mappings else ()), *(("Tâches en échec",) if broken else ()))
    return {"volumes": volumes, "mappings": mappings, "report": [(title, body) for title, body in parts if not (shown and title.startswith(shown))]}


def _remarks(watch, report: str, result: dict) -> list[str]:
    """Ce qu'il faut regarder dans un run fini, sans ce que la fiche dit déjà : son résumé, ses relances, ses tâches en échec, ses mappings, ses lignes non liées."""
    text = dag_report.FAILED_TASKS.sub("", report)
    if result["volumes"]:
        text = dag_report.COMPARE.sub("", text)
    return dag_report.notes(replace(watch, summary="", clears=0), MAPPING_LINE.sub("", text) if result["mappings"] else text)[0]


def cause(watch, log: str) -> str:
    """Pourquoi un run a échoué, en une ligne : la dernière cause dite par son journal, sinon son résumé."""
    causes = told(log)[0]
    if causes:
        task, why = list(causes.items())[-1]
        return f"{group_view.step(task)} : {why}"
    return watch.summary or "Cause non relevée par le suivi."


def _now(parts: list[Part]) -> str:
    """Où en est le run : « location · Nettoyage », les étapes qui tournent."""
    found = []
    for p in parts:
        if p.state == "run":
            inside = [x.name for x in p.parts if x.state == "run" and x.parts]
            found.append(f"{p.name} · {inside[0]}" if inside else p.name)
    return group_view.short(found)


def build(watch, watches, tasks: list[dict] | None, resources: list[str], over: bool, log: str, report: str, airflow_url: str = "") -> Follow:
    """watches : tous les suivis, le plus récent d'abord. tasks : AirflowSource.run_tasks. over : le run est fini. airflow_url : vide sans Airflow."""
    url = f"{airflow_url.rstrip('/')}/dags/{quote(watch.dag_id, safe='')}/runs/{quote(watch.run_id, safe='')}" if airflow_url and watch.run_id else ""
    causes, events = told(log)
    before = next((w.ended_at - w.started_at for w in watches if w.id != watch.id and w.dag_id == watch.dag_id and w.padoa_env == watch.padoa_env
                   and w.status == "vert" and w.ended_at), None)
    follow = Follow(None, before=before, events=events, url=url)
    if tasks:
        follow.parts = parts_of(tasks, resources, over, causes, url)
        follow.done, follow.total = sum(t["state"] in FINISHED for t in tasks), len(tasks)
        follow.now, follow.broken = "" if over else _now(follow.parts), _failures(follow.parts)
        if (starts := [p.begin for p in follow.parts if p.begin]):
            ends = [p.end for p in follow.parts if p.end]
            follow.span = min(starts), max([*ends, *([] if over else [datetime.now().astimezone()])], default=min(starts))
    elif watch.status != "vert":  # avec les tâches d'Airflow, une cause se lit sur sa tâche ; relancée depuis, elle n'a plus rien à dire
        follow.causes = {group_view.step(task): why for task, why in causes.items()}
    result = _result(report, bool(follow.broken or follow.causes))
    follow.volumes, follow.mappings, follow.report = result["volumes"], result["mappings"], result["report"]
    follow.remarks = [] if watch.running else _remarks(watch, report, result)
    return follow
