"""État des lieux et bilan final d'un déploiement : les chiffres d'une fiche mis à plat pour une page à imprimer.

Rien n'est lu ailleurs : la fiche déjà synchronisée et les runs de DAG que Jarvis a suivis. L'état des lieux se lit à tout
moment ; le bilan final est mis en avant une fois le déploiement terminé (dernière date de déploiement passée, ou client
archivé). Les deux pages partagent le même gabarit (rapport.html)."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from deploy_hub.models import DONE, GROUP_LABELS, IN_PROGRESS, KO, MILESTONE_LABELS, OTHER, TODO, Deployment, group_counts
from deploy_hub.sources.claude_runner import duration_text

KINDS = {"etat-des-lieux": "État des lieux", "bilan": "Bilan final"}  # pages, dans l'ordre des onglets
STATE, FINAL = KINDS
TOP = 5  # lignes des classements (runs les plus longs, points qui coincent)
SOON = 30  # jours : horizon des « actions à venir » de l'état des lieux
UNASSIGNED = "Sans responsable"


def days_text(days: int) -> str:
    """Durée en jours, lisible : « 12 jours », « 14 semaines » (« 3 mois » au-delà de 16 semaines)."""
    if days < 21:
        return f"{days} jour{'s' if days > 1 else ''}"
    return f"{round(days / 7)} semaines" if days < 112 else f"{round(days / 30.4)} mois"


@dataclass
class Figure:
    """Une tuile de chiffre clé : la valeur en grand, sa légende, une précision en dessous."""
    value: str
    label: str
    note: str = ""
    tone: str = ""  # ok | warn | ko : couleur de la valeur


@dataclass
class Milestone:
    label: str
    day: date
    state: str  # past | next | future
    gap: int | None  # jours depuis le jalon précédent
    delta: int  # jours entre aujourd'hui et le jalon (négatif : passé)


@dataclass
class Split:
    """Répartition par groupe de statut : une barre segmentée et sa légende."""
    label: str
    counts: dict[str, int]

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def done(self) -> int:
        return self.counts.get(DONE, 0)

    @property
    def open(self) -> int:
        return self.total - self.done

    @property
    def ko(self) -> int:
        return self.counts.get(KO, 0)

    @property
    def percent(self) -> int:
        return round(100 * self.done / self.total) if self.total else 0

    @property
    def parts(self) -> list[tuple[str, str, int, float]]:
        """(groupe, libellé, nombre, largeur en %) des groupes présents, terminé d'abord : la barre se lit comme un avancement."""
        order = (DONE, IN_PROGRESS, KO, OTHER, TODO)
        return [(g, GROUP_LABELS[g], self.counts[g], round(100 * self.counts[g] / self.total, 2))
                for g in order if self.counts.get(g)]


@dataclass
class Holder:
    """« Qui a la balle » : les retours ouverts d'une personne, et depuis quand le plus ancien attend."""
    name: str
    count: int
    ko: int
    oldest: int | None  # jours depuis la création du plus ancien retour ouvert


@dataclass
class DagRuns:
    dag_id: str
    runs: int = 0
    failed: int = 0
    clears: int = 0
    longest: timedelta = timedelta()
    last: str = ""  # statut du dernier run


@dataclass
class Runs:
    """Runs de DAG suivis par Jarvis pour ce client."""
    total: int = 0
    green: int = 0
    failed: int = 0
    running: int = 0
    clears: int = 0
    spent: timedelta = timedelta()  # temps cumulé des runs terminés
    first: datetime | None = None
    last: datetime | None = None
    by_dag: list[DagRuns] = field(default_factory=list)
    longest: list[tuple] = field(default_factory=list)  # (suivi, durée), les plus longs d'abord

    @property
    def success(self) -> int:
        ended = self.green + self.failed
        return round(100 * self.green / ended) if ended else 0


@dataclass
class Report:
    kind: str
    d: Deployment
    today: date
    ended: date | None
    lede: str
    figures: list[Figure]
    milestones: list[Milestone]
    injections: Split
    injection_rows: list[Split]
    retours: Split
    retour_rows: list[Split]
    softwares: list[Split]
    holders: list[Holder]
    runs: Runs
    upcoming: list  # actions non terminées dont l'échéance tombe dans les SOON jours (ou est dépassée)
    left: list[tuple[str, int, str]]  # ce qui reste ouvert : (libellé, nombre, onglet de la fiche)
    regles: list[tuple[str, int]]
    remontees: list[tuple[str, int]]  # par contexte (Formation, Déploiement, Quotidien…)

    @property
    def title(self) -> str:
        return KINDS[self.kind]

    @property
    def final(self) -> bool:
        return self.kind == FINAL

    @property
    def provisional(self) -> bool:
        """Bilan demandé avant la fin du déploiement : mêmes chiffres, annoncés comme provisoires."""
        return self.final and self.ended is None


def _milestones(d: Deployment, today: date) -> list[Milestone]:
    out, previous, upcoming = [], None, True
    for key, day in sorted(d.milestones.items(), key=lambda kv: kv[1]):
        state = "past" if day < today else "next" if upcoming else "future"
        upcoming = upcoming and state == "past"
        out.append(Milestone(MILESTONE_LABELS.get(key, key), day, state, (day - previous).days if previous else None, (day - today).days))
        previous = day
    return out


def _injection_rows(d: Deployment) -> list[Split]:
    """Une ligne par bloc de cartes d'injection (ressources liées) ; sans carte dans la fiche, une ligne par ressource."""
    if d.injection_cards:
        return [Split(b["label"], b["counts"]) for b in d.injection_blocks]
    return [Split(r.name, group_counts([r.group])) for r in d.resources]


def _by(retours, key, missing: str) -> list[Split]:
    groups: dict[str, list[str]] = {}
    for r in retours:
        groups.setdefault(key(r) or missing, []).append(r.group)
    rows = [Split(label, group_counts(g)) for label, g in groups.items()]
    return sorted(rows, key=lambda s: (-s.ko, -s.open, -s.total, s.label))


def _holders(d: Deployment, today: date) -> list[Holder]:
    mine: dict[str, list] = {}
    for r in d.open_retours:
        for owner in r.owners or [UNASSIGNED]:
            mine.setdefault(owner, []).append(r)
    out = [Holder(name, len(rs), sum(r.group == KO for r in rs), max(((today - r.created).days for r in rs if r.created), default=None))
           for name, rs in mine.items()]
    return sorted(out, key=lambda h: (h.name == UNASSIGNED, -h.count, h.name))


def _runs(watches, now: datetime) -> Runs:
    runs, by_dag, spans = Runs(), {}, []
    for w in sorted(watches, key=lambda w: w.started_at):
        dag = by_dag.setdefault(w.dag_id, DagRuns(w.dag_id))
        span = (w.ended_at or now) - w.started_at
        runs.total, dag.runs = runs.total + 1, dag.runs + 1
        runs.clears, dag.clears = runs.clears + w.clears, dag.clears + w.clears
        runs.first, runs.last, dag.last = runs.first or w.started_at, w.started_at, w.status
        if w.group == IN_PROGRESS:
            runs.running += 1
            continue
        runs.spent += span
        dag.longest = max(dag.longest, span)
        spans.append((w, span))
        if w.group == DONE:
            runs.green += 1
        else:
            runs.failed, dag.failed = runs.failed + 1, dag.failed + 1
    runs.by_dag = sorted(by_dag.values(), key=lambda g: (-g.failed, -g.runs, g.dag_id))
    runs.longest = sorted(spans, key=lambda ws: ws[1], reverse=True)[:TOP]
    return runs


def _left(d: Deployment) -> list[tuple[str, int, str]]:
    rows = [("Retours de recette ouverts", len(d.open_retours), "recette"),
            ("Cartes d'injection non terminées", sum(a.injection_group != DONE for a in d.injection_cards), "injections"),
            ("Actions non terminées", sum(a.group != DONE for a in d.actions if not a.injection), "actions"),
            ("Points de vigilance", len(d.vigilance), "actions")]
    return [row for row in rows if row[1]]


def _tally(values, missing: str) -> list[tuple[str, int]]:
    """Nombre d'éléments par valeur, les plus nombreux d'abord."""
    counts: dict[str, int] = {}
    for value in values:
        counts[value or missing] = counts.get(value or missing, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def _lede(d: Deployment, kind: str, ended: date | None, start: date | None, left: int | None) -> str:
    if kind == STATE:
        if ended:
            return f"Déploiement terminé le {ended:%d/%m/%Y}. Ce qui suit montre où en est la fiche aujourd'hui."
        when = "Date de mise en service non renseignée." if left is None \
            else f"Mise en service prévue le {d.go_live:%d/%m/%Y}, dans {days_text(left)}." if left > 0 \
            else "Mise en service aujourd'hui." if left == 0 else ""
        return f"{d.progress} % des injections terminées, {len(d.open_retours)} retour(s) de recette ouvert(s). {when}".strip()
    if not ended:
        return "Le déploiement n'est pas terminé : ce bilan est provisoire, ses chiffres bougeront encore."
    how = "Client archivé" if d.archived and not (d.go_live and d.go_live <= ended) else "Mis en service"
    long = f", {days_text((ended - start).days)} après le kick-off" if start and ended > start else ""
    return f"{how} le {ended:%d/%m/%Y}{long}."


def _figures(d: Deployment, kind: str, today: date, ended: date | None, start: date | None, left: int | None, injections: Split,
             retours: Split, runs: Runs) -> list[Figure]:
    cards = Figure(f"{injections.done}/{injections.total}", "injections terminées", f"{injections.ko} KO" if injections.ko else "",
                   "ko" if injections.ko else "")
    if kind == FINAL:
        end = ended or today
        return [
            Figure(days_text((end - start).days) if start and end > start else "—", "de projet", f"depuis le {start:%d/%m/%Y}" if start else "kick-off non renseigné"),
            Figure(f"{d.progress} %", "intégré", d.health_label, d.health_level),
            cards,
            Figure(f"{retours.done}/{retours.total}", "retours de recette traités", f"{retours.open} encore ouvert(s)" if retours.open else "tous traités",
                   "warn" if retours.open else "ok"),
            Figure(str(runs.total), "runs de DAG suivis", f"{runs.success} % verts · {runs.clears} relance(s) auto" if runs.total else "aucun suivi dans Jarvis"),
            Figure(duration_text(runs.spent) if runs.total else "—", "de runs cumulés", f"le plus long : {duration_text(runs.longest[0][1])}" if runs.longest else ""),
        ]
    freeze_day = d.milestones.get("freeze")
    freeze = (freeze_day - today).days if freeze_day else None
    expected = d.expected_progress
    return [
        Figure(f"{d.progress} %", "intégré", f"attendu : {expected} %" if expected is not None else d.health_label, d.health_level),
        Figure(f"J{-left:+d}" if left is not None else "—", "déploiement", f"le {d.go_live:%d/%m/%Y}" if d.go_live else "date non renseignée",
               "warn" if left is not None and 0 <= left < 14 else ""),
        Figure(f"J{-freeze:+d}" if freeze is not None else "—", "freeze", f"le {freeze_day:%d/%m/%Y}" if freeze_day else "date non renseignée"),
        cards,
        Figure(str(retours.open), "retours ouverts", f"dont {retours.ko} KO" if retours.ko else f"sur {retours.total}", "ko" if retours.ko else ""),
        Figure(str(len(d.vigilance)), "points de vigilance", "", "warn" if d.vigilance else ""),
    ]


def build(d: Deployment, watches, kind: str, today: date | None = None, now: datetime | None = None) -> Report:
    """Le rapport d'un client : `kind` vaut STATE (état des lieux) ou FINAL (bilan). `watches` : les runs suivis de ce client.
    `today` et `now` se fixent pour les tests ; l'avancement attendu et la santé de la fiche (models.py) se lisent toujours au
    jour réel."""
    today, now = today or date.today(), now or datetime.now()
    ended = d.ended_on(today)
    start = d.milestones.get("kickoff") or min(d.milestones.values(), default=None)
    left = (d.go_live - today).days if d.go_live else None  # jours avant la mise en service, comptés depuis `today` comme tout le rapport
    injections, retours, runs = Split("Injections", d.injection_groups), Split("Retours de recette", d.retour_groups), _runs(watches, now)
    softwares = _by(d.retours, lambda r: r.software, "Logiciel non précisé")
    upcoming = sorted((a for a in d.actions if a.due and a.group != DONE and (a.due - today).days <= SOON), key=lambda a: a.due)
    return Report(
        kind=kind, d=d, today=today, ended=ended, lede=_lede(d, kind, ended, start, left),
        figures=_figures(d, kind, today, ended, start, left, injections, retours, runs),
        milestones=_milestones(d, today), injections=injections, injection_rows=_injection_rows(d),
        retours=retours, retour_rows=_by(d.retours, lambda r: r.data_type, "Type non précisé"),
        softwares=softwares if len(softwares) > 1 else [], holders=_holders(d, today), runs=runs,
        upcoming=upcoming, left=_left(d), regles=_tally((r.type for r in d.regles), "Type non précisé"),
        remontees=_tally((r.contexte for r in d.remontees), "Contexte non précisé"))

