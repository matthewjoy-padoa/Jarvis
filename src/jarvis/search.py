"""Palette de commandes (⌘K) : une requête libre → les pages, clients, retours, cartes, règles et agents qui y répondent.

La requête mélange du texte et des mots que Jarvis comprend :
  presoa                                          un client (nom, ou début de nom) : on ne cherche que chez lui
  retours, actions, injections, règles, agents    un type d'élément
  retard, ko, ouvert, terminé, aujourd'hui, semaine, vigilance    un état
  @marie    un responsable        #bloqué    un statut        >thème    une commande
Le reste est du texte : chaque mot doit se retrouver dans l'élément, sans tenir compte des accents ni de la casse.
Les pages et les commandes, elles, se cherchent par leur nom tel qu'il est tapé (« recette » trouve la page Recette), ou par
un autre nom courant (ALIASES : « deadlines » trouve Échéances).

Console : « > » suivi d'un verbe lance une action, toujours confirmée dans le navigateur avant de partir :
  >dag presoa visit_histo    les DAGs d'injection du client qui traitent la ressource → formulaire de lancement
  >agent R-03                les retours ouverts → leur fenêtre, bloc « Lancer un agent » déplié
  >rafraichir presoa         relire le dashboard Notion du client
  >aide                      toutes les commandes
"""

import difflib
import re
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from functools import cached_property

from jarvis.models import DONE, KO, Deployment
from jarvis.sources import dags as dag_catalogue

NAV = ("client", "page", "commande")  # cherchés par leur nom
DATA = ("retour", "action", "injection", "regle", "agent")  # cherchés par leur contenu et filtrés par les mots compris
KIND_LABELS = {"client": "Clients", "page": "Pages", "commande": "Commandes", "retour": "Retours de recette", "action": "Actions",
               "injection": "Injections", "regle": "Règles", "agent": "Agents", "dag": "DAGs"}
KIND_WORDS = {"retour": "retour", "retours": "retour", "recette": "retour", "action": "action", "actions": "action", "carte": "action",
              "cartes": "action", "injection": "injection", "injections": "injection", "regle": "regle", "regles": "regle",
              "agent": "agent", "agents": "agent", "client": "client", "clients": "client"}
STATE_WORDS = {"retard": "retard", "ko": "ko", "ouvert": "ouvert", "ouverts": "ouvert", "ouverte": "ouvert", "ouvertes": "ouvert",
               "termine": "termine", "termines": "termine", "terminee": "termine", "terminees": "termine", "fait": "termine",
               "aujourd'hui": "aujourdhui", "aujourdhui": "aujourdhui", "semaine": "semaine", "vigilance": "vigilance"}
STATE_LABELS = {"retard": "En retard", "ko": "KO", "ouvert": "Ouverts", "termine": "Terminés", "aujourdhui": "Aujourd'hui",
                "semaine": "Dans les 7 jours", "vigilance": "Point de vigilance"}
GROUP_SIZE, SOLO_SIZE = 6, 40  # résultats montrés par type ; quand un seul type répond
SNIPPET = 46  # caractères gardés de chaque côté du mot trouvé dans un texte long


def fold(text: str) -> str:
    """Minuscules sans accents, caractère pour caractère : la position d'un mot trouvé vaut aussi dans le texte d'origine."""
    out = []
    for ch in text:
        base = unicodedata.normalize("NFD", ch)[0].lower()
        out.append(base if len(base) == 1 else ch)
    return "".join(out)


def _words(folded: str) -> str:
    """Texte dont chaque mot est précédé d'une espace : « " " + mot in … » teste un début de mot."""
    return " " + re.sub(r"[^\w]+", " ", folded)


def segments(text: str, tokens: list[str]) -> list[tuple[str, bool]]:
    """Le texte découpé en morceaux (morceau, trouvé ?) pour surligner les mots de la requête."""
    folded, marks = fold(text), [False] * len(text)
    for token in tokens:
        start = folded.find(token)
        while token and start >= 0:
            marks[start:start + len(token)] = [True] * len(token)
            start = folded.find(token, start + len(token))
    out: list[tuple[str, bool]] = []
    for ch, mark in zip(text, marks):
        if out and out[-1][1] == mark:
            out[-1] = (out[-1][0] + ch, mark)
        else:
            out.append((ch, mark))
    return out


@dataclass
class Item:
    kind: str
    title: str
    url: str
    sub: str = ""  # ligne secondaire : client, type, responsable…
    badge: str = ""  # statut affiché
    group: str = ""  # groupe du statut (couleur du badge ; filtres ko, ouvert, terminé)
    ref: str = ""  # identifiant court : retour, carte, agent
    slug: str = ""  # client de l'élément
    owners: tuple[str, ...] = ()
    due: date | None = None
    late: bool = False
    vigilance: bool = False
    ticket: bool = False  # s'ouvre dans la fenêtre de détail
    action: str = ""  # run : formulaire chargé dans la palette · post : appel confirmé (htmx) · sinon un bouton de la page (palette.js, BUTTONS)
    aliases: str = ""  # autres noms : cherchés, jamais affichés
    extra: bool = False  # outil ou lien : après les pages, et seulement si on le cherche
    fill: str = ""  # texte mis dans le champ au choix de l'élément (verbes de console)
    syntax: str = ""  # arguments d'une commande, affichés sans être cherchés
    content: tuple[tuple[str, str], ...] = ()  # (libellé, texte) : cherchés en dernier, montrés en extrait

    def __post_init__(self):
        self.f_title = fold(self.title)
        self.w_title = _words(self.f_title)
        self.f_meta = fold(" ".join([self.sub, self.badge]))
        self.w_meta = _words(self.f_meta)
        self.w_aliases = _words(fold(self.aliases))
        self.f_ref = fold(self.ref)
        self.f_owners = fold(" ".join(self.owners))
        self.f_badge = fold(self.badge)
        self.f_content = [(label, text, fold(text)) for label, text in self.content]

    @property
    def done(self) -> bool:
        return self.group == DONE

    @property
    def external(self) -> bool:
        """Lien hors de Jarvis (carte Notion sans identifiant) : s'ouvre dans un nouvel onglet."""
        return self.url.startswith("https://")

    def match(self, tokens: list[str]) -> int | None:
        """Somme des poids des mots, ou None si l'un d'eux manque : tous les mots doivent se retrouver dans l'élément."""
        scores = [self.score(t) for t in tokens]
        return None if 0 in scores else sum(scores)

    def score(self, token: str) -> int:
        """Poids d'un mot dans l'élément : identifiant > titre > ligne secondaire > textes longs. 0 : absent."""
        if self.f_ref and token == self.f_ref:
            return 100
        if self.f_ref and len(token) >= 2 and self.f_ref.startswith(token):
            return 60
        if self.f_title.startswith(token):
            return 50
        if " " + token in self.w_title:
            return 40
        if " " + token in self.w_aliases:
            return 30
        if token in self.f_title:
            return 25
        if " " + token in self.w_meta:
            return 15
        if token in self.f_meta:
            return 10
        return 4 if any(token in f for _, _, f in self.f_content) else 0

    def snippet(self, tokens: list[str]) -> tuple[str, list[tuple[str, bool]]] | None:
        """Extrait du premier texte long qui contient un mot absent du titre et de la ligne secondaire."""
        for token in tokens:
            if token in self.f_title or token in self.f_meta:
                continue
            for label, text, folded in self.f_content:
                at = folded.find(token)
                if at < 0:
                    continue
                start, end = max(0, at - SNIPPET), min(len(text), at + len(token) + SNIPPET)
                cut = ("…" if start else "") + text[start:end].replace("\n", " ") + ("…" if end < len(text) else "")
                return label, segments(cut, tokens)
        return None


@dataclass
class Hit:
    item: Item
    score: int
    title: list[tuple[str, bool]]
    sub: list[tuple[str, bool]]
    snippet: tuple[str, list[tuple[str, bool]]] | None = None


@dataclass
class Query:
    words: list[str] = field(default_factory=list)  # tous les mots tapés, hors client : nom des pages et des commandes
    text: list[str] = field(default_factory=list)  # les mots qui ne sont ni un type, ni un état
    clients: list[Deployment] = field(default_factory=list)
    kinds: set[str] = field(default_factory=set)
    states: set[str] = field(default_factory=set)
    owner: str = ""
    status: str = ""
    commands: bool = False
    chips: list[str] = field(default_factory=list)  # ce que Jarvis a compris, dans l'ordre de la requête

    @property
    def filtered(self) -> bool:
        return bool(self.kinds or self.states or self.owner or self.status)


@dataclass
class Results:
    query: str
    chips: list[str] = field(default_factory=list)
    groups: list[tuple[str, int, list[Hit]]] = field(default_factory=list)  # (libellé, total, premiers résultats)
    card: Deployment | None = None  # un seul client reconnu : sa carte en tête
    card_late: int = 0
    corrected: str = ""  # requête corrigée quand la requête tapée ne trouvait rien (« visti » → « visit »)
    verb: str = ""  # commande de console reconnue (dag, agent, rafraichir, aide)

    @property
    def total(self) -> int:
        return sum(n for _, n, _ in self.groups)


def _client_matches(token: str, deployments: list[Deployment]) -> list[Deployment]:
    """Clients désignés par un mot : nom ou identifiant exact, sinon début (4 lettres au moins) du nom ou d'un de ses mots."""
    names = [(d, fold(d.slug), fold(d.client)) for d in deployments]
    exact = [d for d, slug, name in names if token in (slug, name)]
    if exact or len(token) < 4:
        return exact
    return [d for d, slug, name in names if slug.startswith(token) or " " + token in _words(name)]


def parse(query: str, deployments: list[Deployment]) -> Query:
    q = Query()
    raw = query.strip()
    if raw.startswith(">"):
        q.commands, raw = True, raw[1:]
        q.chips.append("Commandes")
    for token in fold(raw).split():
        if token.startswith("@") and len(token) > 1:
            q.owner = token[1:]
            q.chips.append(token)
        elif token.startswith("#") and len(token) > 1:
            q.status = token[1:]
            q.chips.append(token)
        elif (not q.commands or q.words) and (found := _client_matches(token, deployments)):  # console : après le verbe
            q.clients += [d for d in found if d not in q.clients]
            q.chips += [d.client for d in found]
        else:
            q.words.append(token)
            if not q.commands and token in KIND_WORDS:
                q.kinds.add(KIND_WORDS[token])
                q.chips.append(KIND_LABELS[KIND_WORDS[token]])
            elif not q.commands and token in STATE_WORDS:
                q.states.add(STATE_WORDS[token])
                q.chips.append(STATE_LABELS[STATE_WORDS[token]])
            else:
                q.text.append(token)
    q.chips = list(dict.fromkeys(q.chips))
    return q


def _in_state(item: Item, state: str, today: date) -> bool:
    if state == "retard":
        return item.late
    if state == "ko":
        return item.group == KO
    if state == "ouvert":
        return bool(item.group) and item.group != DONE
    if state == "termine":
        return item.group == DONE
    if state == "aujourdhui":
        return item.due == today and item.group != DONE
    if state == "semaine":
        return item.due is not None and item.group != DONE and today <= item.due <= today + timedelta(days=7)
    return item.vigilance


def _retour_items(d: Deployment, today: date, ticket_url) -> list[Item]:
    return [Item("retour", r.label, ticket_url(d.slug, "retour", r.id),
                 sub=" · ".join(p for p in (d.client, r.data_type if r.ligne else "", r.software, r.resource or "", ", ".join(r.owners)) if p),
                 badge=r.status, group=r.group, ref=r.id, slug=d.slug, owners=tuple(r.owners), due=r.due,
                 late=bool(r.due and r.due < today and r.is_open), ticket=True,
                 content=tuple(c for c in r.content if c[0] != "Ligne du cahier de recette"))
            for r in d.retours]


def _action_items(d: Deployment, today: date, ticket_url) -> list[Item]:
    out = []
    for a in d.actions:
        out.append(Item(
            "injection" if a.injection else "action", a.title,
            ticket_url(d.slug, "action", a.ref) if a.ref else a.notion_url or f"/deploiements/{d.slug}/actions",
            sub=" · ".join(p for p in (d.client, ", ".join(a.teams), ", ".join(a.responsibles), " ".join(a.resources)) if p),
            badge=a.status, group=a.group,
            ref=a.ref, slug=d.slug, owners=tuple(a.responsibles), due=a.due,
            late=bool(a.due and a.due < today and a.group != DONE), vigilance=a.vigilance,
            ticket=bool(a.ref),
            content=(("Commentaire", a.comment),) if a.comment else ()))
    return out


def _client_items(d: Deployment, tabs, envs) -> list[Item]:
    """La carte d'un client, ses pages, puis ce qui s'ouvre depuis son menu. envs : ses environnements, [(nom, adresse)]."""
    base = f"/deploiements/{d.slug}"
    left = f"J-{d.days_left}" if d.go_live and d.days_left >= 0 else ""
    card = Item("client", d.client, f"/deploiements/{d.slug}", slug=d.slug, group=d.health_level,
                sub=" · ".join(p for p in (d.software, f"{d.progress} % intégré", left) if p))
    links = [("Tous les DAGs", f"{base}/dags", "airflow runs lancer", ""), ("État des lieux", f"{base}/rapport/etat-des-lieux", "rapport point imprimer pdf", ""),
             ("Liens", f"/clients/{d.slug}/liens", "drive notion raccourcis", ""), ("Configuration", f"/clients/{d.slug}/configuration", "configurer réglages", "")]
    links += [("Bilan final", f"{base}/rapport/bilan", "rapport fin", "")] if d.ended_on() else []
    links += [("Ouvrir la base", base, "base de données bdd sql postgres psql tunnel database", "base")] if d.configured else []
    links += [(name, url, "stack stacks environnement env padoa", "") for name, url in envs]
    return [card] + [Item("page", f"{d.client} · {label}", f"{base}/{tab}", slug=d.slug) for tab, label in tabs] + [
        Item("page", f"{d.client} · {label}", url, slug=d.slug, aliases=words, action=action, extra=True) for label, url, words, action in links]


CHRISTMAS_ENDS = date(2027, 1, 1)  # premier jour sans thème Noël ; la même date est dans le script du <head> de base.html


def christmas(today: date) -> bool:
    """Le thème Noël existe encore ce jour-là : au bouton de thème, dans la palette, dans les Réglages."""
    return today < CHRISTMAS_ENDS


def _theme_command(today: date) -> tuple[str, str, str]:
    return ("Changer de thème : auto, nuit, clair" + (", Noël nuit, Noël clair" if christmas(today) else ""), "#", "theme")


COMMANDS = [
    ("Ajouter un client", "/clients/nouveau", ""),
    ("Ouvrir Flow Digger", "/", "flow-digger"),
    ("Ma todo", "/accueil", "todo"),
    ("Mes notes", "/accueil", "notes"),
    ("Console", "/accueil", "console"),
    ("Kanban des retours de recette", "/recette?vue=kanban", ""),
    ("Kanban des actions", "/actions?vue=kanban", ""),
]
# Pages hors du menu (nom, adresse, montrée sans rien taper).
MORE_PAGES = [
    ("Notifications", "/notifications", True),
    ("Réglages", "/reglages", True),
    ("Affichage : thème, vue, animations", "/reglages#affichage", False),
    ("Brief du matin", "/brief", False),
    ("État des systèmes", "/sources", False),
    ("Agents archivés", "/agents/archives", False),
    ("Clients archivés", "/clients#archives", False),
]
ALIASES = {  # adresse ou bouton → les autres noms qu'on lui donne
    "/accueil": "tableau de bord aujourd'hui home", "/clients": "déploiements projets", "/claude": "discussions chat conversation",
    "/deadlines": "deadlines dates calendrier planning agenda jalons", "/agents": "claude robots", "/bau": "demandes équipe",
    "/notifications": "alertes cloche notifs", "/reglages": "paramètres configuration options settings préférences env jeton airflow notion",
    "/reglages#affichage": "sombre nuit clair dark mode noël couleurs classique sobre ancienne version interface cockpit",
    "/brief": "résumé daily slack", "/sources": "connexions état santé airflow notion statut", "/agents/archives": "archives historique",
    "/clients#archives": "archives anciens terminés", "flow-digger": "flowdigger outil flux", "todo": "to-do tâches à faire",
    "notes": "bloc-notes mémo", "console": "terminal commandes shell", "theme": "dark mode sombre couleurs apparence",
}

# Commandes de console à arguments. Choisies dans la liste, elles remplissent le champ ; le reste se tape.
VERBS = {
    "dag": ("<client> <ressource>", "Lancer un DAG d'injection sur une stack de test, après confirmation"),
    "agent": ("<retour>", "Lancer un agent Claude sur un retour de recette ouvert"),
    "rafraichir": ("<client>", "Relire tout de suite le dashboard Notion d'un client"),
    "aide": ("", "Toutes les commandes de la console"),
}
VERB_ALIASES = {"dags": "dag", "agents": "agent", "refresh": "rafraichir", "help": "aide", "?": "aide"}
VERB_LABELS = {"dag": "DAGs à lancer", "agent": "Lancer un agent sur", "rafraichir": "Rafraîchir depuis Notion", "aide": "Commandes de la console"}


class Index:
    """Tout ce que la palette sait trouver, préparé une fois (textes sans accents) tant que les fiches ne changent pas."""

    def __init__(self, deployments: list[Deployment], runs, today: date, pages, tabs, ticket_url, env_links=lambda d: ()):
        self.deployments, self.today = deployments, today
        self.items = [Item("page", label, path, aliases=ALIASES.get(path, "")) for path, label in pages]
        self.items += [Item("page", label, path, aliases=ALIASES[path], extra=not shown) for label, path, shown in MORE_PAGES]
        self.items += [Item("commande", title, url, action=action, aliases=ALIASES.get(action, "")) for title, url, action in [_theme_command(today)] + COMMANDS]
        for d in deployments:
            self.items += _client_items(d, tabs, env_links(d)) + _retour_items(d, today, ticket_url) + _action_items(d, today, ticket_url)
            self.items += [Item("regle", g.title, f"/deploiements/{d.slug}/regles", slug=d.slug, badge=g.status,
                                sub=" · ".join(p for p in (d.client, g.resource_table, g.type) if p)) for g in d.regles]
        self.items += [Item("agent", f"Agent #{r.id} · {r.subject}", f"/agents/{r.id}", sub=f"{r.client} · {r.branch or 'discussion'}",
                            badge=r.status, group=r.group, ref=str(r.id), slug=r.slug) for r in runs]
        # Console : les verbes se trouvent aussi en tapant « >da… » ; leurs cibles ne sortent qu'avec le verbe.
        self.verbs = [Item("commande", f">{verb}", "#", sub=about, fill=f">{verb} ", syntax=args) for verb, (args, about) in VERBS.items()]
        self.items += self.verbs
        self.dags = [Item("dag", c.label, f"/palette/dag/{d.slug}/{c.dag_id}", sub=f"{d.client} · {c.dag_id}", slug=d.slug,
                          ref=c.dag_id, action="run", content=(("Ressources", " ".join(c.resources)),))
                     for d in deployments for c in dag_catalogue.dags_for(d.orchestrator)]
        # ?agent=1 : la fenêtre du ticket s'ouvre avec le bloc « Lancer un agent » déplié et son brief chargé.
        self.agent_targets = [replace(i, url=i.url + "?agent=1") for i in self.items if i.kind == "retour" and not i.done]
        self.refresh = [Item("commande", f"Rafraîchir {d.client}", f"/actions/rafraichir/{d.slug}", slug=d.slug, action="post",
                             sub="Relit son dashboard Notion, puis recharge la page") for d in deployments]
        self.refresh.append(Item("commande", "Rafraîchir tous les clients", "/actions/rafraichir", action="post",
                                 sub="Relit chaque dashboard Notion, puis recharge la page"))

    @cached_property
    def vocabulary(self) -> list[str]:
        """Mots (4 lettres au moins) des titres et lignes secondaires : de quoi proposer une correction de frappe."""
        return sorted({w for i in self.items for w in (i.w_title + i.w_meta).split() if len(w) >= 4})

    def _match(self, item: Item, q: Query, slugs: set[str]) -> int | None:
        """Score de l'élément pour la requête, ou None s'il n'y répond pas."""
        if slugs and item.slug not in slugs:
            return None
        if item.kind in NAV:
            if q.commands and item.kind != "commande":
                return None
            if q.owner or q.status:
                return None
            if item.kind in q.kinds and not q.states:  # « clients » : tous les clients
                tokens = q.text
            elif q.words or slugs or q.commands:
                tokens = q.words
            else:
                return None
            score = item.match(tokens)
            return None if score is None else score + 5 + (1 if item.fill else 0) - (2 if item.extra else 0)  # les verbes de console d'abord
        if q.commands or (q.kinds and item.kind not in q.kinds):
            return None
        if not (q.text or q.filtered) and not item.late:  # un client seul : ce qui est en retard chez lui
            return None
        if not all(_in_state(item, s, self.today) for s in q.states):
            return None
        if q.owner and q.owner not in item.f_owners:
            return None
        if q.status and q.status not in item.f_badge:
            return None
        score = item.match(q.text)
        return None if score is None else score + (0 if item.done else 3) + (2 if item.late else 0)

    def _find(self, q: Query) -> list[tuple[int, Item]]:
        slugs = {d.slug for d in q.clients}
        found = [(score, i) for i in self.items if (score := self._match(i, q, slugs)) is not None]
        return sorted(found, key=lambda f: (-f[0], not f[1].late, f[1].due or date.max, f[1].title))

    def _correct(self, q: Query) -> list[str] | None:
        """Les mots de la requête, ceux qui ne se trouvent nulle part remplacés par le mot connu le plus proche."""
        fixed, changed = [], False
        for token in q.text:
            if any(i.score(token) for i in self.items):
                fixed.append(token)
                continue
            close = difflib.get_close_matches(token, self.vocabulary, n=1, cutoff=0.75)
            fixed.append(close[0] if close else token)
            changed = changed or bool(close)
        return fixed if changed else None

    def suggestions(self) -> Results:
        """Requête vide : ce qui presse (échéances du jour, puis retards les plus récents), puis où aller."""
        urgent = sorted((i for i in self.items if i.late or (i.due == self.today and i.group != DONE)), key=lambda i: i.due, reverse=True)
        groups = [("À traiter", len(urgent), [self._hit(i, 0, []) for i in urgent[:5]])] if urgent else []
        for kind in ("page", "commande"):
            nav = [self._hit(i, 0, []) for i in self.items if i.kind == kind and not i.slug and not i.extra]
            groups.append((KIND_LABELS[kind], len(nav), nav))
        return Results("", groups=groups)

    @staticmethod
    def _hit(item: Item, score: int, tokens: list[str]) -> Hit:
        return Hit(item, score, segments(item.title, tokens), segments(item.sub, tokens), item.snippet(tokens))

    def _verb(self, verb: str, q: Query, query: str) -> Results:
        """Commande de console : ses cibles (DAGs, retours ouverts, clients), filtrées par les clients et les mots qui suivent."""
        slugs, text = {d.slug for d in q.clients}, q.words[1:]
        pool = {"aide": self.verbs, "dag": self.dags, "rafraichir": self.refresh, "agent": self.agent_targets}[verb]
        found = [(score, i) for i in pool if (not slugs or i.slug in slugs) and (score := i.match(text)) is not None]
        found.sort(key=lambda f: -f[0])  # à score égal, l'ordre du catalogue : DAG de la ressource avant celui du groupe
        chips = list(dict.fromkeys(["Commandes", VERB_LABELS[verb]] + [d.client for d in q.clients]))
        groups = [(VERB_LABELS[verb], len(found), [self._hit(i, s, text) for s, i in found[:SOLO_SIZE]])] if found else []
        return Results(query.strip(), chips=chips, groups=groups, verb=verb)

    def search(self, query: str) -> Results:
        q = parse(query, self.deployments)
        if q.commands and q.words and (verb := VERB_ALIASES.get(q.words[0], q.words[0])) in VERBS:
            return self._verb(verb, q, query)
        if not (q.words or q.clients or q.owner or q.status or q.commands):
            return self.suggestions()
        results = Results(query.strip(), chips=q.chips)
        found = self._find(q)
        if not found and q.text and (fixed := self._correct(q)):
            q.words = [fixed[q.text.index(w)] if w in q.text else w for w in q.words]
            q.text = fixed
            found = self._find(q)
            results.corrected = " ".join(fixed) if found else ""
        if len(q.clients) == 1:  # un seul client reconnu : sa carte en tête, à la place de sa ligne dans « Clients »
            results.card = q.clients[0]
            results.card_late = sum(i.late for i in self.items if i.slug == results.card.slug)
            found = [(s, i) for s, i in found if not (i.kind == "client" and i.slug == results.card.slug)]
        by_kind: dict[str, list[tuple[int, Item]]] = {}
        for score, item in found:
            by_kind.setdefault(item.kind, []).append((score, item))
        order = sorted(by_kind, key=lambda k: (-by_kind[k][0][0], (NAV + DATA).index(k)))
        size = SOLO_SIZE if len(order) == 1 else GROUP_SIZE
        tokens = q.words if q.words else q.text
        results.groups = [(KIND_LABELS[k], len(by_kind[k]), [self._hit(i, s, tokens) for s, i in by_kind[k][:size]]) for k in order]
        return results
