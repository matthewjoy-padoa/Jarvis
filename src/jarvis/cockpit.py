"""Cockpit : l'écran d'un client rangé par étape du projet (interface choisie par navigateur, cookie INTERFACE_COOKIE de main.py).

L'étape se déduit de la mise en place du client puis des jalons lus dans Notion : aucun réglage. Chaque étape choisit les colonnes de l'écran, ses
deux raccourcis et l'environnement Padoa mis en avant ; le reste de Jarvis reste joignable par le menu de gauche et par ⌘K.
Ce découpage est une proposition : tout ce qui le décide est dans STAGES (dans l'ordre du projet) et stage_index."""

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from urllib.parse import quote

from jarvis import report
from jarvis.models import DONE, GROUP_RANK, KO, TODO, Deployment, first_milestone, group_counts, milestone_number


@dataclass(frozen=True)
class Stage:
    key: str
    label: str
    purpose: str
    columns: tuple[str, ...]  # blocs de cockpit.html, de gauche à droite
    links: tuple[tuple[str, str], ...]  # (libellé, chemin avec {slug}) : raccourcis de l'étape
    # Jalon qui ouvre l'étape (clé de Deployment.milestones) ; vide : la première, et la dernière (fin du projet). Pour la
    # construction, ce jalon ne borne que son résumé (stage_starts) : elle s'ouvre à la mise en place du client (stage_index).
    since: str = ""
    stack: str = ""  # environnement Padoa (main.PADOA_STACKS) mis en avant à cette étape

    @property
    def listed(self) -> bool:
        """Ses colonnes sont triées, un bouton par ligne (next_steps.py). Pas avant la mise en production : ses points bloquants
        et de vigilance, toutes équipes, n'y sont pas."""
        return "injections" in self.columns and "bloquants" not in self.columns


# Stack d'Airflow (padoa_env) qui correspond à l'environnement Padoa d'une étape, quand leurs noms diffèrent : la recette se
# fait sur « snap-recette », qu'Airflow appelle « recette » (confirmé par Matthew le 2026-12-16).
AIRFLOW_ENVS = {"snap-recette": "recette"}


def airflow_env(stage: "Stage") -> str:
    """Stack d'Airflow à proposer pour lancer un DAG à cette étape ; vide : l'étape n'en met aucune en avant."""
    return AIRFLOW_ENVS.get(stage.stack, stage.stack)


REPORT = ("État des lieux", "/deploiements/{slug}/rapport/etat-des-lieux")
STAGES = (
    Stage("cadrage", "Cadrage", "Poser le projet : configurer le client dans Jarvis, le relier à Notion et à l'orchestrator.",
          ("a_traiter", "mise_en_place", "jalons"),
          (("Configuration", "/clients/{slug}/configuration"), ("Liens du client", "/clients/{slug}/liens"))),
    Stage("construction", "Construction", "Injecter sur snap et corriger jusqu'à la première recette.",
          ("a_traiter", "injections", "en_cours"),  # la colonne « mappings » existe (cockpit.html), retirée des écrans pour l'instant
          (("PR", "/deploiements/{slug}/pr"),), since="reception_donnees", stack="snap"),
    Stage("recette", "Recette", "Traiter les retours du client et réinjecter jusqu'au freeze.",
          ("retours", "injections", "en_cours"),
          (("Recette", "/deploiements/{slug}/recette"), REPORT), since="recette_1", stack="snap-recette"),
    Stage("mise-en-production", "Mise en production", "Lever ce qui bloque, puis passer en production.",
          ("bloquants", "injections", "en_cours"),
          (REPORT,), since="freeze"),
    Stage("apres", "Après le déploiement", "Suivre les remontées, fermer ce qui reste, faire le bilan.",
          ("remontees", "reste_ouvert", "bilan"),
          (("Accompagnement", "/deploiements/{slug}/accompagnement"), REPORT)),
)


CONSTRUCTION = next(i for i, s in enumerate(STAGES) if s.key == "construction")


def stage_index(d: Deployment, today: date | None = None) -> int:
    """Étape du projet (indice dans STAGES) : la dernière une fois la dernière mise en service passée (lot 2 compris) ou le
    client archivé ; sinon la plus avancée dont le jalon d'ouverture est atteint. Un jalon absent ne compte pas. La
    construction, elle, n'attend aucune date : elle commence dès que le client est mis en place (set_up) ; avant, c'est le
    cadrage."""
    today = today or date.today()
    if d.ended_on(today):
        return len(STAGES) - 1
    reached = [i for i, s in enumerate(STAGES) if i != CONSTRUCTION and s.since in d.milestones and d.milestones[s.since] <= today]
    return max(reached, default=CONSTRUCTION if set_up(d) else 0)


def pick_stage(d: Deployment, asked: str = "") -> tuple[int, int]:
    """(étape affichée, étape du projet) : « Autre étape » affiche l'écran d'une autre étape (asked : sa clé) sans rien changer
    au projet ; une clé inconnue vaut l'étape du projet."""
    real = stage_index(d)
    return next((i for i, s in enumerate(STAGES) if s.key == asked), real), real


def setup_steps(d: Deployment) -> list[dict]:
    """Mise en place d'un client (colonne du cadrage) : ce que Jarvis sait vérifier seul, et où le régler (une page de
    Jarvis ou le bouton de synchro de l'écran). required : ce qu'il faut pour commencer la construction (set_up) ; les
    liens sont un confort."""
    config, links = f"/clients/{d.slug}/configuration", f"/clients/{d.slug}/liens"
    steps = [
        ("Client configuré dans Jarvis", d.configured, config, True),
        ("Dashboard Notion relié", bool(d.notion_url), config, True),
        ("Première synchro Notion faite", not d.pending and d.last_sync is not None, "#synchro", True),
        ("Client de l'orchestrator renseigné", bool(d.orchestrator), config, True),
        ("Liens du client (Drive, stacks)", bool(d.drive or d.links or d.stacks), links, False),
    ]
    return [{"label": label, "done": done, "href": href, "required": required} for label, done, href, required in steps]


def set_up(d: Deployment) -> bool:
    """Le client est mis en place : tout ce qu'il faut pour injecter est réglé. La construction commence là."""
    return all(s["done"] for s in setup_steps(d) if s["required"])


# --- Mappings à compléter -------------------------------------------------------------------------------------------------

# Ligne d'un mapping dans le rapport de fin d'un run (air.py, section « Mappings manquants ») : son nom, le nombre de valeurs
# absentes et leur volumétrie. Les valeurs elles-mêmes restent dans le rapport.
MAPPING_LINE = re.compile(r"^\*\*(?P<name>.+?)\*\* · (?P<values>\d+) valeurs? · volumétrie (?P<volume>[\d  ]+)$", re.M)


@dataclass(frozen=True)
class MissingMapping:
    name: str
    values: int  # valeurs lues dans les données du client et absentes du mapping
    volume: str  # nombre de lignes qui les portent, tel que le rapport l'écrit
    watch: object  # le suivi du run qui l'a relevé (DagWatch) : sa carte mène au rapport, prêt à coller


def missing_mappings(watches, report) -> list[MissingMapping]:
    """Mappings à compléter d'un client, d'après le dernier run terminé de chaque DAG qui a un rapport de fin.
    watches : ses suivis, le plus récent d'abord ; report(suivi) : le texte de son rapport, vide s'il n'y en a pas.
    Un mapping relevé par plusieurs DAGs n'est gardé qu'une fois, par le run le plus récent ; le plus de valeurs d'abord."""
    seen, found = set(), {}
    for w in watches:
        if w.running or w.dag_id in seen or not (text := report(w)):
            continue
        seen.add(w.dag_id)
        for m in MAPPING_LINE.finditer(text):
            found.setdefault(m["name"], MissingMapping(m["name"], int(m["values"]), m["volume"].strip(), w))
    return sorted(found.values(), key=lambda m: (-m.values, m.name))


def open_first(items):
    """Lignes d'une colonne (actions, retours) : KO d'abord, puis en cours, puis le reste ; à statut égal, l'échéance la plus
    proche. Un statut « à classer » se range avec « à faire »."""
    return sorted(items, key=lambda x: (GROUP_RANK.get(x.group, GROUP_RANK[TODO]), x.due or date.max))


# --- « À moi » : filtre du cockpit et volet « Ma todo » ----------------------------------------------------------------------

# Dans les fonctions ci-dessous, me est mon nom quand le filtre « Moi » est actif (vide : je ne suis pas reconnu, rien n'est à
# moi), et None sans filtre.

def _words(text: str) -> list[str]:
    """Les mots d'un nom ou d'une adresse, sans accents ; un prénom composé reste un seul mot."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if c.isalnum() or c in " .")
    return plain.replace(".", " ").split()


def person_of(email: str, names) -> str:
    """La personne de Notion que désigne une adresse de travail : « prenom.nom@… » ou « prenom.n@… ». Vide si aucune, ou
    plusieurs, y répondent : mieux vaut ne pas savoir que montrer les tâches d'un collègue."""
    said = _words(email.partition("@")[0])
    if len(said) < 2:
        return ""
    *first, last = said
    same = lambda word: word == last or (len(last) == 1 and word.startswith(last))  # le nom entier, ou son initiale
    found = {name for name in names if (words := _words(name))[:len(first)] == first and any(map(same, words[len(first):len(said)]))}
    return found.pop() if len(found) == 1 else ""


def _named(me: str, names) -> bool:
    """Mon nom est parmi ces noms de Notion (sans tenir compte de la casse). Sans nom réglé, je ne suis personne."""
    return bool(me) and me.casefold() in (name.casefold() for name in names)


def is_mine(item, me: str) -> bool:
    """Je suis parmi ses responsables."""
    return _named(me, item.owners)


def to_take(item, me: str) -> bool:
    """Un retour inté ↔ delivery m'attend : il est à moi, ou personne ne l'a pris (comme la vue « Ma to-do » de Notion)."""
    return not item.owners or is_mine(item, me)


def mine(items, me: str | None) -> list:
    """La liste, réduite à ce qui m'est attribué quand le filtre « Moi » est actif."""
    return [i for i in items if me is None or is_mine(i, me)]


def _my_cards(d: Deployment, me: str | None) -> set[str]:
    return {a.ref for a in d.actions if a.ref and me and is_mine(a, me)}


def open_exchanges(d: Deployment, me: str | None = None) -> list:
    """Retours inté ↔ delivery ouverts ; me : les miens, et tous ceux de mes cartes, à qui qu'ils soient."""
    cards = _my_cards(d, me)
    return [x for x in d.exchanges if x.group != DONE and (me is None or is_mine(x, me) or x.parent_ref in cards)]


def exchanges_by_ticket(d: Deployment, me: str | None = None) -> dict[str, list]:
    """Retours inté ↔ delivery ouverts, rangés sous la référence de leur ticket ; me : voir open_exchanges."""
    found: dict[str, list] = {}
    for x in open_exchanges(d, me):
        if x.parent_ref:
            found.setdefault(x.parent_ref, []).append(x)
    return found


def subtasks_by_ticket(d: Deployment, by_ticket: dict[str, list], me: str | None = None) -> dict[str, list]:
    """Ce que l'écran range sous chaque carte : ses retours (by_ticket) et, avec le filtre « Moi », les autres sous-tâches
    ouvertes de mes cartes, de n'importe quelle équipe. Sauf les injections, qui ont leur colonne, et celles qui portent
    elles-mêmes un retour : elles sont une carte à part."""
    cards, found = _my_cards(d, me), {ref: list(items) for ref, items in by_ticket.items()}
    for a in d.actions:
        if a.parent_ref in cards and a.group != DONE and not a.is_exchange and not a.injection and a.ref not in by_ticket:
            found.setdefault(a.parent_ref, []).append(a)
    return found


def loose_exchanges(d: Deployment, me: str | None = None) -> list:
    """Retours inté ↔ delivery ouverts que Notion ne rattache à aucune carte (« Parent item » vide) ; me : les miens."""
    return [x for x in open_exchanges(d, me) if not x.parent_ref]


OUR_TEAM = "INTE"  # équipe (Action.teams, d'après les types d'action de la carte) dont le cockpit montre les cartes à traiter


def tickets(d: Deployment, nested: dict[str, list], me: str | None = None) -> list:
    """Tickets à traiter : les actions à suivre de l'équipe inté, et toute action qui porte un retour inté ↔ delivery ouvert
    (il s'affiche dessous, et il nous concerne quelle que soit l'équipe du ticket). Ni cartes d'injection (leur colonne), ni
    les retours eux-mêmes, ni les cartes des autres équipes (OPS, formation…). me : seulement les
    miennes, et la carte d'un retour qui est à moi ; une sous-tâche déjà rangée sous sa carte
    (nested : subtasks_by_ticket) n'est pas répétée."""
    under = {id(x) for found in nested.values() for x in found}
    return open_first(a for a in d.actions if not a.injection and not a.is_exchange
                      and (a.ref in nested or (a.is_active and OUR_TEAM in a.teams and (me is None or is_mine(a, me)) and id(a) not in under)))


def asked_elsewhere(stage: Stage, found: list, by_ticket: dict[str, list]) -> list:
    """Tickets porteurs d'un retour ouvert que l'écran de cette étape ne montre nulle part ailleurs : il n'a pas de colonne
    « À traiter », et la colonne des bloquants n'a que les points de vigilance. Ils vont dans « En cours »."""
    if "a_traiter" in stage.columns:
        return []
    return [a for a in found if a.ref in by_ticket and not ("bloquants" in stage.columns and a.vigilance)]


def injection_lines(d: Deployment, by_ticket: dict[str, list], lines: list[dict] | None = None) -> list[tuple]:
    """Colonne « Injections » : (ligne de Deployment.injection_lines, retours inté ↔ delivery ouverts sur ses cartes).
    lines : ces lignes-là seulement (celles d'un jalon) au lieu de toutes."""
    return [(b, [x for a in b["cards"] for x in by_ticket.get(a.ref, ())]) for b in (d.injection_lines if lines is None else lines)]


NO_MILESTONE = "sans"  # référence, dans une adresse de carte, des cartes d'injection sans jalon


def _milestone_order(name: str) -> tuple:
    """Ordre des jalons inté : par numéro, puis ceux qui n'en ont pas, les cartes sans jalon à la fin."""
    number = milestone_number(name)
    return (not name, number is None, number or 0, name)


@dataclass
class MilestoneGroup:
    """Les cartes d'injection d'un jalon inté (Action.milestone, la colonne « Jalon » du dashboard Notion)."""
    name: str  # « Jalon 12 : Prépa recette » ; vide : les cartes sans jalon
    cards: list  # ses cartes d'injection, les plus en retard d'abord
    lines: list[tuple]  # (ligne d'injection réduite à ses cartes, retours inté ↔ delivery ouverts), ce qui coince d'abord
    unlinked: list = field(default_factory=list)  # ses cartes à faire sans ressource liée : aucun DAG ne les traite
    twin: bool = False  # un autre jalon, avant lui, porte déjà ce numéro

    @property
    def number(self) -> int | None:
        return milestone_number(self.name)

    @property
    def ref(self) -> str:
        """Référence du jalon dans l'adresse de sa carte : son numéro ; sans numéro, un condensé de son nom (qui peut porter
        un « / ») ; les deux si son numéro est déjà pris ; « sans » pour les cartes sans jalon."""
        if not self.name:
            return NO_MILESTONE
        return _digest(self.name) if self.number is None else f"{self.number}-{_digest(self.name)}" if self.twin else str(self.number)

    @property
    def label(self) -> str:
        return self.name or "Sans jalon"

    @property
    def todo(self) -> list[tuple]:
        """Ses lignes d'injection qui restent à faire : celles dont une carte au moins n'est pas terminée."""
        return [(b, exchanges) for b, exchanges in self.lines if any(a.group != DONE for a in b["cards"])]

    @property
    def to_inject(self) -> list[str]:
        """Ses ressources qui restent à injecter : celles qu'un DAG peut traiter."""
        return list(dict.fromkeys(r for b, _ in self.todo for r in b["resources"]))

    @property
    def left(self) -> int:
        """Ce qu'il reste à faire, en lignes de la colonne triée : une par ressource, une par carte sans ressource."""
        return len(self.to_inject) + len(self.unlinked)

    @property
    def counts(self) -> dict[str, int]:
        return group_counts([a.group for a in self.cards])

    @property
    def worst(self) -> str:
        return self.cards[0].group

    @property
    def done(self) -> bool:
        return all(a.group == DONE for a in self.cards)


@dataclass
class GroupLines:
    """Un groupe de ressources de l'orchestrator dans la partie « Groupes » de la colonne « Injections » : son DAG, et les
    lignes d'injection de ses ressources."""
    name: str
    dags: list  # DagChoice du groupe : son ETL d'abord, puis son transform & load
    resources: tuple[str, ...]  # toutes les ressources du groupe, dans l'ordre de l'orchestrator
    lines: list = field(default_factory=list)  # (ligne, retours inté ↔ delivery) de celles qui ont des cartes d'injection

    @property
    def dag(self):
        """Le DAG que lance « Lancer le groupe » : son ETL de groupe s'il existe, sinon son transform & load."""
        return next((c for c in self.dags if c.type == "etl_group"), self.dags[0])

    @property
    def group(self) -> str:
        """L'état le plus en retard de ses lignes."""
        return min((b["cards"][0].group for b, _ in self.lines), key=GROUP_RANK.get)

    @property
    def counts(self) -> dict[str, int]:
        return {g: sum(b["counts"].get(g, 0) for b, _ in self.lines) for g in GROUP_RANK}

    @property
    def has_etl(self) -> bool:
        return any(c.type == "etl_group" for c in self.dags)

    @property
    def elsewhere(self) -> list[str]:
        """Ressources du groupe sans ligne d'injection (aucune carte) : le DAG les traite aussi."""
        shown = {r for b, _ in self.lines for r in b["resources"]}
        return [r for r in self.resources if r not in shown]


def _list(names: list[str]) -> str:
    return ", ".join(names)


def group_risks(d: Deployment, resources, has_etl: bool, needs: dict[str, set[str]]) -> list[str]:
    """Ce qu'il faut vérifier avant de lancer le DAG d'un groupe. Il traite TOUTES les ressources du groupe, pas seulement
    celles dont la ligne est affichée : chacune est donc regardée, d'après ses cartes d'injection de Notion et les
    dépendances de l'orchestrator (needs : {ressource: ressources nécessaires}). has_etl : son DAG extrait les données (un ETL),
    il ne fait pas que relire celles du dernier extract. Vide : rien à signaler."""
    cards = {r: [a for a in d.injection_cards if r in a.resources] for r in resources}
    risks = []

    def say(names: list[str], one: str, many: str) -> None:
        if names:
            risks.append(f"{_list(names)} : {one if len(names) == 1 else many}")

    say([r for r in resources if r in d.not_concerned],
        "marquée « Non concerné » pour ce client dans Notion, mais le groupe l'injecte quand même",
        "marquées « Non concerné » pour ce client dans Notion, mais le groupe les injecte quand même")
    say([r for r in resources if not cards[r] and r not in d.not_concerned],
        "aucune carte d'injection dans Notion, rien ne dit si elle est attendue", "aucune carte d'injection dans Notion, rien ne dit si elles sont attendues")
    say([r for r in resources if cards[r] and all(a.group == DONE for a in cards[r])],
        "déjà terminée, le groupe la réinjecte", "déjà terminées, le groupe les réinjecte")
    numbers = {r: first_milestone(cards[r]) for r in resources}
    known = [n for n in numbers.values() if n is not None]
    if known:
        later = [f"{r} (jalon {n})" for r, n in numbers.items() if n is not None and n > min(known)]
        say(later, f"d'un jalon plus tardif que le reste du groupe (jalon {min(known)})", f"de jalons plus tardifs que le reste du groupe (jalon {min(known)})")
    outside: dict[str, list[str]] = {}
    for r in resources:
        for x in sorted(needs.get(r, ())):
            waiting = [a for a in d.injection_cards if x in a.resources]
            if x not in resources and waiting and any(a.group != DONE for a in waiting):
                outside.setdefault(x, []).append(r)
    for x, users in outside.items():
        risks.append(f"{x} n'est pas terminée, et {_list(users)} en {'a' if len(users) == 1 else 'ont'} besoin : des lignes risquent de ne pas se lier")
    if not has_etl:
        risks.append("ce groupe n'a pas d'ETL, seulement un transform & load : rien n'est extrait, il relit les fichiers du dernier extract")
    return risks


def resource_groups(pairs: list, groups: list[dict]) -> list[GroupLines]:
    """Les groupes de ressources du client (sources/dags.groups_for) qui traitent au moins une ressource de ces lignes
    d'injection, chacun avec les lignes de ses ressources : la partie « Groupes » de la colonne « Injections ». Une
    ressource peut être dans plusieurs groupes ; chacun est une ligne à part, comme un DAG. Ce qui coince d'abord."""
    found = []
    for g in groups:
        lines = [pair for pair in pairs if set(pair[0]["resources"]) & set(g["resources"])]
        if lines:
            found.append(GroupLines(g["groupe"], g["dags"], tuple(g["resources"]), lines))
    return sorted(found, key=lambda g: (GROUP_RANK[g.group], g.name))


def injection_milestones(d: Deployment, by_ticket: dict[str, list]) -> list[MilestoneGroup]:
    """Les cartes d'injection rangées par jalon inté, dans l'ordre des numéros ; les cartes sans jalon à la fin. Chaque jalon
    porte ses lignes d'injection (une par ressource), réduites à ses cartes."""
    by_name: dict[str, list] = {}
    for a in d.injection_cards:
        by_name.setdefault(a.milestone, []).append(a)
    rank = lambda a: (GROUP_RANK[a.group], a.due or date.max, a.title)
    groups, numbers = [], set()
    for name in sorted(by_name, key=_milestone_order):
        cards, number = sorted(by_name[name], key=rank), milestone_number(name)
        unlinked = [a for a in cards if not a.resources and a.group != DONE]
        groups.append(MilestoneGroup(name, cards, injection_lines(d, by_ticket, d.lines_of(cards)), unlinked, number is not None and number in numbers))
        numbers.add(number)
    return groups


def milestone_group(d: Deployment, ref: str) -> MilestoneGroup | None:
    """Le jalon inté que désigne une référence de carte (MilestoneGroup.ref), avec toutes ses lignes."""
    return next((g for g in injection_milestones(d, {}) if g.ref == ref), None)


def by_milestone(cards) -> list[tuple[str, list]]:
    """Des cartes (celles d'une ressource) rangées par jalon inté, dans l'ordre des numéros : (nom du jalon, ses cartes)."""
    found: dict[str, list] = {}
    for a in cards:
        found.setdefault(a.milestone, []).append(a)
    return sorted(found.items(), key=lambda kv: _milestone_order(kv[0]))


@dataclass
class Todo:
    """Ce que montre « Ma todo » : les trois blocs de la page Notion du même nom. Chaque ligne garde son client."""
    exchanges: list  # (déploiement, retour inté ↔ delivery, son ticket ou None)
    actions: list  # (déploiement, action)
    demandes: list  # demandes BAU (bau.Demande)

    @property
    def count(self) -> int:
        return len(self.exchanges) + len(self.actions) + len(self.demandes)

    def only(self, d: Deployment) -> "Todo":
        """La même todo pour un seul client ; les demandes BAU, qui ne sont à aucun, y restent."""
        return Todo([row for row in self.exchanges if row[0] is d], [row for row in self.actions if row[0] is d], self.demandes)


def todo(deployments, demandes, me: str) -> Todo:
    """Ma todo : les retours inté ↔ delivery ouverts qui m'attendent (à moi ou à personne), les actions ouvertes dont je suis
    responsable, et les demandes BAU ouvertes dont je suis responsable ou référent."""
    exchanges = [(d, x, d.ticket(x.parent_ref)) for d in deployments for x in open_first(x for x in d.exchanges if x.group != DONE and to_take(x, me))]
    actions = [(d, a) for d in deployments for a in open_first(a for a in d.actions if not a.is_exchange and a.group != DONE and is_mine(a, me))]
    return Todo(exchanges, actions, [q for q in demandes if q.is_open and _named(me, q.owners + q.referents)])


# --- Cartes de détail (main.cockpit_card, _cockpit_card.html) ----------------------------------------------------------------

def card_url(slug: str, kind: str, ref) -> str:
    """Adresse de la carte d'une ligne du cockpit ; un retour ou une action ont déjà la leur (main.ticket_url)."""
    return f"/deploiements/{slug}/carte/{kind}/{quote(str(ref), safe='')}"


def _digest(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:10]


def card_key(item) -> str:
    """Référence d'une règle ou d'une remontée dans l'adresse de sa carte : Notion ne leur donne pas d'identifiant dans la
    fiche, alors un condensé de leur contenu. Après une synchro qui les change, un vieux lien ne mène plus à rien, au lieu
    de mener à la ligne voisine comme le ferait un numéro de ligne."""
    return _digest("|".join(str(getattr(item, name, "")) for name in ("title", "type", "resource_table", "posted", "slack_url")))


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
    elif start and start <= today and out.state == "current":  # la construction peut être ouverte avant la réception des données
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
