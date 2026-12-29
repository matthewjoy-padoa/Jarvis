"""État des lieux et bilan final d'un déploiement : les chiffres d'une fiche mis à plat pour une page à imprimer.

Rien n'est lu ailleurs : la fiche déjà synchronisée, son historique de chiffres (history.py) et les runs de DAG que Jarvis a
suivis. L'état des lieux se lit à tout moment ; le bilan final est mis en avant une fois le déploiement terminé (dernière
date de déploiement passée, ou client archivé). Les deux pages partagent le même gabarit (rapport.html)."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from jarvis import history
from jarvis.models import DONE, GROUP_LABELS, IN_PROGRESS, KO, MILESTONE_LABELS, OTHER, TODO, Deployment, group_counts
from jarvis.sources.claude_runner import duration_text

KINDS = {"etat-des-lieux": "État des lieux", "bilan": "Bilan final"}  # pages, dans l'ordre des onglets
STATE, FINAL = KINDS
TOP = 5  # lignes des classements (runs les plus longs, points qui coincent)
SOON = 30  # jours : horizon des « actions à venir » de l'état des lieux
UNASSIGNED = "Sans responsable"
LANES = 12  # lignes de la frise des runs dans l'état des lieux (les dernières à avoir tourné) ; toutes dans le bilan
WEEK = 7  # jours : recul de « ce qui a bougé » dans l'état des lieux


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
    key: str = ""  # clé du jalon dans Deployment.milestones (lien vers sa carte, cockpit)

    @property
    def reached(self) -> int:
        """Part du chemin déjà faite depuis le jalon précédent, en % : 100 pour un jalon passé, 0 pour un jalon à venir, et
        pour le prochain la part des jours écoulés (le trait de la frise du cockpit s'arrête là où on en est)."""
        if self.state != "next":
            return 100 if self.state == "past" else 0
        if not self.gap:  # premier jalon, ou même jour que le précédent : pas de chemin à mesurer
            return 0
        return max(0, min(100, round(100 * (self.gap - self.delta) / self.gap)))


def _share(part: int, total: int) -> int:
    """Part en %, arrondie ; 100 seulement quand il ne reste rien (249 sur 250 : 99 %)."""
    if not total:
        return 0
    return 100 if part == total else min(round(100 * part / total), 99)


def _agree(count: int, singular: str, plural: str) -> str:
    return plural if count > 1 else singular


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
        return _share(self.done, self.total)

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
class Lane:
    """Une ligne de la frise des runs : ceux d'une carte d'injection, ou d'un DAG lancé hors d'une carte."""
    label: str
    card: bool  # False : lancé hors d'une carte, la ligne porte alors le nom du DAG
    marks: list[tuple[float, str, str]] = field(default_factory=list)  # (position en % de la période, done | ko | in_progress, infobulle)
    failed: int = 0
    last: datetime | None = None  # lancement du dernier run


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
    lanes: list[Lane] = field(default_factory=list)  # frise : une ligne par carte, dans l'ordre de leur premier run

    @property
    def success(self) -> int:
        return _share(self.green, self.green + self.failed)

    def latest_lanes(self, count: int) -> list[Lane]:
        """Les `count` lignes qui ont tourné le plus récemment, laissées dans l'ordre de la frise."""
        keep = {id(lane) for lane in sorted(self.lanes, key=lambda lane: lane.last)[-count:]}
        return [lane for lane in self.lanes if id(lane) in keep]


@dataclass
class Move:
    """Un chiffre comparé à sa valeur d'il y a une semaine."""
    label: str
    before: int
    after: int
    good: int  # sens favorable : 1 quand monter est une bonne nouvelle, -1 quand c'est descendre

    @property
    def delta(self) -> int:
        return self.after - self.before

    @property
    def text(self) -> str:
        return f"{self.delta:+d}".replace("-", "−") if self.delta else "="

    @property
    def tone(self) -> str:
        gain = self.delta * self.good
        return "ok" if gain > 0 else "ko" if gain < 0 else ""


@dataclass
class Chart:
    """Courbe en escalier des retours ouverts et des KO : coordonnées prêtes pour le SVG de rapport.html.
    En escalier, parce qu'entre deux points gardés les chiffres n'ont pas bougé (history.py)."""
    WIDTH, HEIGHT = 720, 220
    LEFT, RIGHT, TOP, BOTTOM = 34, 664, 16, 190  # bords du tracé ; à droite, la place des valeurs de fin

    open_line: str
    open_area: str
    ko_line: str  # vide quand aucun jour n'a compté de KO
    ticks: list[tuple[float, int]]  # (y, valeur) des lignes horizontales
    zones: list[tuple[float, float, str]]  # (x, largeur, texte) : un survol par palier
    end: tuple[float, float]  # y des deux points de fin (ouverts, KO), tracés au bord droit
    labels: tuple[float, float]  # y des deux valeurs de fin, écartées quand elles se touchent
    peak: tuple[float, float]  # (x, y) du plus haut


@dataclass
class Trend:
    """Ce que l'historique des chiffres ajoute au rapport : les écarts sur une semaine, la courbe, le plus haut."""
    points: list[history.Point]  # un par jour gardé, le dernier étant aujourd'hui (chiffres de la fiche)
    peak: history.Point  # jour où les retours ouverts ont été les plus nombreux
    chart: Chart
    since: date | None = None  # jour auquel l'état des lieux se compare
    moves: list[Move] = field(default_factory=list)

    @property
    def peaked(self) -> bool:
        """Le plus haut est derrière : il y a eu plus de retours ouverts qu'aujourd'hui."""
        return self.peak.open > self.points[-1].open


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
    trend: Trend | None = None  # None tant qu'aucun jour passé n'est gardé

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


def milestones(d: Deployment, today: date) -> list[Milestone]:
    out, previous, upcoming = [], None, True
    for key, day in sorted(d.milestones.items(), key=lambda kv: kv[1]):
        state = "past" if day < today else "next" if upcoming else "future"
        upcoming = upcoming and state == "past"
        out.append(Milestone(MILESTONE_LABELS.get(key, key), day, state, (day - previous).days if previous else None, (day - today).days, key))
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
    runs, by_dag, spans, lanes = Runs(), {}, [], {}
    watches = sorted(watches, key=lambda w: w.started_at)
    period = (watches[-1].started_at - watches[0].started_at).total_seconds() if watches else 0
    for w in watches:
        dag = by_dag.setdefault(w.dag_id, DagRuns(w.dag_id))
        span = (w.ended_at or now) - w.started_at
        lane = lanes.setdefault((w.card, "" if w.card else w.dag_id), Lane(w.card or w.dag_id, bool(w.card)))
        kind = w.group if w.group in (DONE, IN_PROGRESS) else KO  # arrêté, interrompu, injoignable : comptés en échec, comme plus bas
        at = round(100 * (w.started_at - watches[0].started_at).total_seconds() / period, 2) if period else 50.0  # un seul moment : au milieu
        lane.marks.append((at, kind, f"{w.started_at:%d/%m/%Y %H:%M} · {w.dag_id} · {w.padoa_env} · {w.status} · {duration_text(span)}"))
        lane.failed, lane.last = lane.failed + (kind == KO), w.started_at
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
    runs.lanes = list(lanes.values())
    return runs


def _left(d: Deployment) -> list[tuple[str, int, str]]:
    rows = [("Retours de recette ouverts", len(d.open_retours), "recette"),
            ("Cartes d'injection non terminées", sum(a.group != DONE for a in d.injection_cards), "injections"),
            ("Actions non terminées", d.open_actions, "actions?tous=ouvertes"),
            ("Points de vigilance", len(d.vigilance), "actions")]
    return [row for row in rows if row[1]]


def _tally(values, missing: str) -> list[tuple[str, int]]:
    """Nombre d'éléments par valeur, les plus nombreux d'abord."""
    counts: dict[str, int] = {}
    for value in values:
        counts[value or missing] = counts.get(value or missing, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def _step(max_value: int) -> int:
    """Pas rond des lignes horizontales : quatre au plus jusqu'au maximum."""
    return next(step for step in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000) if max_value <= 4 * step)


def _chart(points: list[history.Point], peak: history.Point) -> Chart:
    c = Chart
    first, span = points[0].day, max((points[-1].day - points[0].day).days, 1)
    step = _step(peak.open)
    top = step * max(-(-peak.open // step), 1)  # première ligne ronde au-dessus du maximum

    def x(day: date) -> float:
        return round(c.LEFT + (c.RIGHT - c.LEFT) * (day - first).days / span, 1)

    def y(value: int) -> float:
        return round(c.BOTTOM - (c.BOTTOM - c.TOP) * value / top, 1)

    def line(value) -> str:
        path = f"M{x(first)},{y(value(points[0]))}"
        for p in points[1:]:
            path += f"H{x(p.day)}V{y(value(p))}"
        return path

    last, opened = points[-1], line(lambda p: p.open)
    y_open, y_ko = y(last.open), y(last.ko)
    ko_line = line(lambda p: p.ko) if any(p.ko for p in points) else ""
    apart = max(0, 14 - (y_ko - y_open)) / 2 if ko_line else 0  # deux valeurs de fin à moins de 14 px : on les écarte d'autant
    zones = [(x(p.day), round(x(nxt.day) - x(p.day), 1), f"{p.day:%d/%m/%Y} : {p.open} ouvert(s), dont {p.ko} KO")
             for p, nxt in zip(points, points[1:])]
    return Chart(
        open_line=opened, open_area=f"{opened}V{c.BOTTOM}H{c.LEFT}Z",
        ko_line=ko_line,
        ticks=[(y(v), v) for v in range(0, top + 1, step)],
        zones=zones, end=(y_open, y_ko), labels=(y_open - apart, y_ko + apart), peak=(x(peak.day), y(peak.open)))


def _trend(d: Deployment, points: list[history.Point], kind: str, today: date) -> Trend | None:
    """Les jours gardés avant `today`, complétés par les chiffres de la fiche pour aujourd'hui."""
    past = [p for p in points if p.day < today]
    if not past:
        return None
    now = history.point(d, today)
    series = past + [now]
    peak = max(series, key=lambda p: p.open)
    trend = Trend(series, peak, _chart(series, peak))
    if kind == STATE:
        ref = next((p for p in reversed(past) if (today - p.day).days >= WEEK), past[0])  # historique plus court : son début
        trend.since = ref.day
        trend.moves = [Move("retours ouverts", ref.open, now.open, -1), Move("retours KO", ref.ko, now.ko, -1),
                       Move("retours traités", ref.treated, now.treated, 1),
                       Move("injections terminées", ref.injected, now.injected, 1),
                       Move("points de vigilance", ref.vigilance, now.vigilance, -1)]
    return trend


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
            Figure(str(runs.total), _agree(runs.total, "run de DAG suivi", "runs de DAG suivis"), f"{runs.success} % verts · {runs.clears} relance(s) auto" if runs.total else "aucun suivi dans Jarvis"),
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
        Figure(str(retours.open), _agree(retours.open, "retour ouvert", "retours ouverts"), f"dont {retours.ko} KO" if retours.ko else f"sur {retours.total}", "ko" if retours.ko else ""),
        Figure(str(len(d.vigilance)), _agree(len(d.vigilance), "point de vigilance", "points de vigilance"), "", "warn" if d.vigilance else ""),
    ]


def build(d: Deployment, watches, kind: str, today: date | None = None, now: datetime | None = None, points=()) -> Report:
    """Le rapport d'un client : `kind` vaut STATE (état des lieux) ou FINAL (bilan). `watches` : les runs suivis de ce client.
    `points` : son historique de chiffres (history.load), vide tant que rien n'est gardé.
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
        milestones=milestones(d, today), injections=injections, injection_rows=_injection_rows(d),
        retours=retours, retour_rows=_by(d.retours, lambda r: r.data_type, "Type non précisé"),
        softwares=softwares if len(softwares) > 1 else [], holders=_holders(d, today), runs=runs,
        upcoming=upcoming, left=_left(d), regles=_tally((r.type for r in d.regles), "Type non précisé"),
        remontees=_tally((r.contexte for r in d.remontees), "Contexte non précisé"),
        trend=_trend(d, list(points), kind, today))

