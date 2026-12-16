"""Cockpit : l'écran d'un client rangé par étape du projet (interface choisie par navigateur, cookie INTERFACE_COOKIE de main.py).

L'étape se déduit des jalons déjà lus dans Notion : aucun réglage. Chaque étape choisit les trois colonnes de l'écran, ses
deux raccourcis et l'environnement Padoa mis en avant ; le reste de Jarvis reste joignable par le menu « ⋯ » et par ⌘K.
Ce découpage est une proposition : tout ce qui le décide est dans STAGES (dans l'ordre du projet) et stage_index."""

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from urllib.parse import quote

from jarvis import report
from jarvis.models import DONE, GROUP_RANK, KO, TODO, Deployment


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


# --- Cartes de détail (main.cockpit_card, _cockpit_card.html) ----------------------------------------------------------------

def card_url(slug: str, kind: str, ref) -> str:
    """Adresse de la carte d'une ligne du cockpit ; un retour ou une action ont déjà la leur (main.ticket_url)."""
    return f"/deploiements/{slug}/carte/{kind}/{quote(str(ref), safe='')}"


def card_key(item) -> str:
    """Référence d'une règle ou d'une remontée dans l'adresse de sa carte : Notion ne leur donne pas d'identifiant dans la
    fiche, alors un condensé de leur contenu. Après une synchro qui les change, un vieux lien ne mène plus à rien, au lieu
    de mener à la ligne voisine comme le ferait un numéro de ligne."""
    content = "|".join(str(getattr(item, name, "")) for name in ("title", "type", "resource_table", "posted", "slack_url"))
    return hashlib.sha1(content.encode()).hexdigest()[:10]


# --- Résumé et historique d'une étape (carte « étape ») ---------------------------------------------------------------------

HISTORY_SHOWN = 40  # lignes d'historique d'une étape ; au-delà, la carte dit combien de plus anciennes elle tait


@dataclass
class Event:
    """Une ligne de l'historique d'une étape. href : la carte ou le ticket qu'elle ouvre ; vide : rien à ouvrir."""
    when: datetime
    kind: str  # jalon | dag | agent | notion
    title: str
    detail: str
    group: str  # couleur du point (groupes de statut de models)
    href: str


@dataclass
class StageReport:
    index: int
    stage: Stage
    state: str  # past | current | future
    start: date | None  # jour où l'étape s'ouvre ; None : date inconnue
    end: date | None  # jour où s'ouvre la suivante (exclu) ; None : pas encore de date, ou dernière étape
    figures: list[tuple[str, str]] = field(default_factory=list)  # (libellé, valeur) : le résumé
    events: list[Event] = field(default_factory=list)  # l'historique, le plus récent d'abord
    hidden: int = 0  # événements plus anciens que les HISTORY_SHOWN affichés
    ahead: list[tuple[str, date]] = field(default_factory=list)  # jalons de l'étape encore à venir
    notion_since: date | None = None  # l'étape a commencé avant ce jour, le plus ancien que garde le journal Notion : il lui en manque


def stage_starts(d: Deployment) -> list[date | None]:
    """Jour où s'ouvre chaque étape de STAGES : le kick-off pour la première, le jalon `since` pour les suivantes, le lendemain
    de la dernière mise en service pour la dernière. None : jalon absent de Notion (sans kick-off, le cadrage couvre tout ce qui
    précède l'étape suivante)."""
    after = d.last_live + timedelta(days=1) if d.last_live else None
    return [d.milestones.get("kickoff"), *(d.milestones.get(s.since) for s in STAGES[1:-1]), after]


def stage_report(d: Deployment, index: int, today: date | None = None, changes=(), watches=(), runs=(), points=(), journal_days: int = 0) -> StageReport:
    """Résumé et historique d'une étape, d'après ce que Jarvis a noté entre ses deux dates : jalons, runs de DAG suivis
    (dag_watch), agents lancés (claude_runner), changements vus par la synchro Notion (journal) et chiffres quotidiens (history).
    Rien n'est inventé : une étape dont la date d'ouverture manque n'a ni résumé ni historique ; une étape à venir n'a que ses jalons.
    journal_days : nombre de jours que garde le journal Notion (0 : tout) ; une étape commencée avant le dit (notion_since)."""
    today = today or date.today()
    starts = stage_starts(d)
    start, end = starts[index], next((day for day in starts[index + 1:] if day), None)
    real = stage_index(d, today)
    out = StageReport(index, STAGES[index], "past" if index < real else "current" if index == real else "future", start, end)
    if start is None and index:
        return out
    inside = lambda day: (start is None or day >= start) and (end is None or day < end)
    kept = today - timedelta(days=journal_days)
    if journal_days and out.state != "future" and (start is None or start < kept):
        out.notion_since = kept
    marks = [m for m in report.milestones(d, today) if inside(m.day)]
    out.ahead = [(m.label, m.day) for m in marks if m.day > today]
    dags = [w for w in watches if inside(w.started_at.date())]
    agents = [r for r in runs if inside(r.started_at.date())]
    noted = [c for c in changes if inside(c.when.date()) and (c.type != "modifie" or c.is_status)]  # les retouches de texte restent dans le ticket
    events = [Event(datetime.combine(m.day, time.min), "jalon", m.label, "Jalon", DONE, card_url(d.slug, "jalon", m.key)) for m in marks if m.day <= today]
    events += [Event(w.started_at, "dag", f"DAG {w.dag_id}", f"{w.padoa_env} · {w.status}", w.group, card_url(d.slug, "suivi", w.id)) for w in dags]
    events += [Event(r.started_at, "agent", f"Agent #{r.id} · {r.name}", r.status + (" · PR ouverte" if r.pr_url else ""), r.group, card_url(d.slug, "agent", r.id))
               for r in agents]
    events += [_notion_event(c) for c in noted]
    events.sort(key=lambda e: e.when, reverse=True)
    out.events, out.hidden = events[:HISTORY_SHOWN], max(len(events) - HISTORY_SHOWN, 0)
    out.figures = _figures(out, today, dags, agents, noted, [p for p in points if inside(p.day)])
    return out


def _notion_event(c) -> Event:
    """Un changement du journal Notion (journal.Change) : un statut qui change, ou un retour ou une carte créé ou supprimé."""
    if c.type == "modifie":
        return Event(c.when, "notion", c.label, f"{c.field_label} : {c.before or 'vide'} → {c.after or 'vide'}", c.group_of(c.after) or "other", c.link)
    return Event(c.when, "notion", c.label, c.verb, "other", c.link)


def _figures(out: StageReport, today: date, dags, agents, noted, points) -> list[tuple[str, str]]:
    """Le résumé d'une étape, en quelques chiffres ; seuls ceux que Jarvis peut compter sont affichés."""
    start, end = out.start, out.end
    figures = []
    if start and out.state == "future":
        figures.append(("Commence", f"le {start:%d/%m/%Y}, dans {(start - today).days} j"))
    elif start and out.state == "current":
        figures.append(("En cours", f"depuis {(today - start).days} j" + (f", encore {(end - today).days} j" if end and end > today else "")))
    elif start and end and end > start:  # des jalons saisis dans le désordre : pas de durée plutôt qu'une durée fausse
        figures.append(("Durée", f"{(end - start).days} j, du {start:%d/%m} au {end - timedelta(days=1):%d/%m/%Y}"))
    if out.state == "future":
        return figures
    if dags:
        failed = sum(w.group == KO for w in dags)
        figures.append(("DAG lancés", str(len(dags)) + (f", dont {failed} en échec" if failed else "")))
    if agents:
        prs = sum(bool(r.pr_url) for r in agents)
        figures.append(("Agents lancés", str(len(agents)) + (f", dont {prs} PR" if prs else "")))
    statuses, created = sum(c.type == "modifie" for c in noted), sum(c.type == "nouveau" for c in noted)
    if statuses:
        figures.append(("Changements de statut", str(statuses)))
    if created:
        figures.append(("Retours et cartes créés", str(created)))
    if len(points) > 1:  # chiffres quotidiens : l'écart entre le premier et le dernier jour notés dans l'étape
        first, last = points[0], points[-1]
        figures.append(("Injections terminées", f"{last.injected - first.injected:+d} (de {first.injected} à {last.injected})"))
        figures.append(("Retours traités", f"{last.treated - first.treated:+d} (de {first.treated} à {last.treated})"))
        figures.append(("Retours ouverts", f"{first.open} au début, {last.open} à la fin"))
    return figures
