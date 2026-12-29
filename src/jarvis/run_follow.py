"""Le suivi d'un run de DAG, étape par étape : ce que montrent la carte « suivi » du cockpit et la page du suivi (_run_follow.html).

Le déroulé vient de l'état des tâches dans Airflow (AirflowSource.run_tasks, jamais leurs logs), rangées dans l'ordre où elles
passent : préparation, puis pour chaque ressource extraction, transformation, nettoyage, comparaison, injection, et la fin du
run. Un DAG d'une ressource montre directement ses étapes ; un DAG de groupe, ses ressources d'abord. La cause d'un échec, les
relances et le résultat viennent du suivi lui-même (sources/dag_watch.py) : son journal et son rapport de fin.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import groupby
from urllib.parse import quote

from jarvis import dag_report, group_view
from jarvis.group_view import AFTER_FAILURE, BLOCKED, FAILED, FINISHED, RUNNING
from jarvis.sources.dag_watch import CLEAR, NOTIF, payload

PREPARATION = {"check_connections", "wake_up_backend", "manage_dag_params"}  # première partie du nom d'une tâche
FIRST, END, ALL = "Préparation", "Fin du run", "Tâches du run"
STAGES = ("Extraction", "Transformation", "Nettoyage", "Comparaison avec la base", "Injection", "Fin de la ressource")
STATES = {"success": "vert", "skipped": "sautée", "removed": "retirée", "failed": "en échec", BLOCKED: "pas lancée : une tâche avant elle a échoué", "queued": "en file"}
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

    @property
    def color(self) -> str:
        return COLORS[self.state]


@dataclass
class Follow:
    parts: list[Part] | None  # None : Airflow n'a pas donné les tâches
    done: int = 0
    total: int = 0
    now: str = ""  # ce qui tourne, en clair
    broken: list[tuple[str, Part]] = field(default_factory=list)  # (où, tâche en échec)
    before: timedelta | None = None  # durée du dernier run vert du même DAG sur le même environnement
    events: list[str] = field(default_factory=list)  # le journal du suivi, ligne par ligne, en clair
    remarks: list[str] = field(default_factory=list)  # run fini : ce qu'il faut regarder (dag_report.notes)
    report: list[tuple[str, str]] = field(default_factory=list)  # (titre, Markdown) de chaque partie du rapport de fin
    url: str = ""  # le run dans Airflow


def _date(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def _times(tasks: list[dict]) -> dict:
    """La durée de ces tâches, de la première partie à la dernière finie ; tant qu'il en reste, le départ de celles qui tournent."""
    if (active := [t["start"] for t in tasks if t["state"] in RUNNING and t["start"]]):
        return {"since": min(active)}
    starts, ends = ([d for t in tasks if (d := _date(t.get(key)))] for key in ("start", "end"))
    over = all(t["state"] in FINISHED | FAILED | {BLOCKED} for t in tasks)
    return {"took": max(ends) - min(starts)} if over and starts and ends else {}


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
            events.append(f"{'Suivi repris' if events else 'Suivi démarré'} : {m['limit']} relance(s) au plus par tâche, vérifié toutes les {m['every']} s")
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
    follow = Follow(None, before=before, events=events, url=url, report=dag_report.sections(report), remarks=[] if watch.running else [x for x in dag_report.notes(watch, report)[0] if x != watch.summary])
    if tasks:
        follow.parts = parts_of(tasks, resources, over, causes, url)
        follow.done, follow.total = sum(t["state"] in FINISHED for t in tasks), len(tasks)
        follow.now, follow.broken = "" if over else _now(follow.parts), _failures(follow.parts)
    return follow
