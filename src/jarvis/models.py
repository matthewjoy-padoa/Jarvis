"""Modèle d'un déploiement client, calqué sur le dashboard intégration Notion.

Les statuts reprennent les options des bases Notion « Actions de déploiement »
et « Retours Recette » ; les groupes (à faire / en cours / KO / terminé) servent à l'affichage.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import quote

TODO, IN_PROGRESS, KO, DONE = "todo", "in_progress", "ko", "done"
OTHER = "other"  # statut inconnu (retours de recette) : « À classer »

# Notion « Actions de déploiement » → « Statut intégration - Injections ».
INJECTION_STATUSES = {
    "A faire": TODO,
    "En cours d'analyse": IN_PROGRESS,
    "Analyse terminée": IN_PROGRESS,
    "En cours de dev": IN_PROGRESS,
    "Injecté et vérifié en intégration/snap": IN_PROGRESS,
    "Vérification KO inté/snap": KO,
    "Vérification OK inté/snap": IN_PROGRESS,
    "Injecté en snap recette": IN_PROGRESS,
    "Vérification KO recette": KO,
    "Vérification OK recette": IN_PROGRESS,
    "Vérification KO prod": KO,
    "Requête appliquée en prod": DONE,
    "Ressource injectée en prod": DONE,
    "Validé": DONE,
    "Non applicable pour ce client": DONE,
}

# Une carte passée à ce « Statut » dans Notion ne concerne pas ce client : Jarvis ne la montre nulle part et ne la compte pas
# (sources/fiches.py l'écarte à la lecture de la fiche). Demande de Matthew du 2026-12-17.
NOT_CONCERNED = "Non concerné"

# Notion « Actions de déploiement » → « Statut ».
ACTION_STATUSES = {
    "À faire": TODO,
    "En cours": IN_PROGRESS,
    "À valider": IN_PROGRESS,
    "À suivre": DONE,
    "Terminé": DONE,
    "Non concerné": DONE,
}

# Notion « Retours Recette » → « Statut » (options génériques seulement) : la colonne dit chez qui est la balle.
# À faire : l'Inté doit agir ; en cours : on attend quelqu'un d'autre (OPS, client, produit) ; KO ; terminé.
# Tout autre statut (« Autre » : texte libre saisi à la place d'un statut) va dans « À classer » (OTHER).
RETOUR_STATUSES = {
    "À faire": TODO,
    "INTE - Prio déploiement": TODO,
    "INTE - En cours": TODO,
    "INTE - Post déploiement": TODO,
    "INTE - Fixed : à réinjecter": TODO,
    "INTE - En attente d'injection": TODO,
    "INTE - Fait > à faire en prod": TODO,
    "A revoir": TODO,
    "INTE - En attente donnée client": IN_PROGRESS,
    "INTE - 🤔 Besoin clarification retour": IN_PROGRESS,
    "INTE - 🪪 Besoin matricule d'exemple": IN_PROGRESS,
    "INTE - 🤷‍♂️ Absence de commentaire de retour": IN_PROGRESS,
    "OPS - À vérifier avec le client": IN_PROGRESS,
    "OPS - En attente décision client": IN_PROGRESS,
    "OPS - Validation à faire en INTEGRATION": IN_PROGRESS,
    "OPS - Validation à faire en SNAP": IN_PROGRESS,
    "OPS - Validation à faire en prod": IN_PROGRESS,
    "OPS - À faire directement en front Padoa": IN_PROGRESS,
    "OPS - Paramétrage Admin Panel": IN_PROGRESS,
    "PRODUIT - Demande amélioration": IN_PROGRESS,
    "Non vérifié": IN_PROGRESS,
    "Non vérifié par le client": IN_PROGRESS,
    "OPS - Vérifié et pas OK": KO,
    "INTE - Vérifié en INTEGRATION": DONE,
    "INTE - Ancien retour - OK": DONE,
    "OPS - Vérifié en INTEGRATION": DONE,
    "OPS - Vérifié en SNAP": DONE,
    "Validé": DONE,
    "Validé avec commentaire": DONE,
    "terminé": DONE,
    "Abandonné": DONE,
    "Doublon": DONE,
    "Non concerné": DONE,
    "Non vérifié par le client sans motif": DONE,
}


GROUP_LABELS = {TODO: "À faire", IN_PROGRESS: "En cours", KO: "KO", OTHER: "À classer", DONE: "Terminé"}
GROUP_RANK = {KO: 0, IN_PROGRESS: 1, TODO: 2, DONE: 3}  # ordre d'attention : ce qui coince d'abord, le terminé en dernier


def kanban_columns(cards: list[tuple], statuses: dict[str, str]) -> list[dict]:
    """Vue kanban : une colonne par statut présent, (fiche, élément) dedans. Ordre : à faire, en cours, KO, à classer, terminé,
    puis l'ordre des options Notion dans chaque groupe ; un statut hors liste va dans son groupe, en fin."""
    order = list(GROUP_LABELS)
    known = list(statuses)
    columns: dict[str, dict] = {}
    for d, item in cards:
        col = columns.setdefault(item.status, {"status": item.status, "group": item.group, "cards": []})
        col["cards"].append((d, item))
    rank = lambda c: (order.index(c["group"]) if c["group"] in order else 0,
                      known.index(c["status"]) if c["status"] in known else len(known), c["status"])
    return sorted(columns.values(), key=rank)


def actions_by_urgency(deployments) -> list[tuple]:
    """(fiche, action) dans l'ordre où les traiter : échéance la plus ancienne d'abord (donc les retards en tête), puis les
    actions sans date, les terminées en dernier. À échéance égale, l'ordre des fiches et de Notion est gardé."""
    cards = [(d, a) for d in deployments for a in d.actions]
    return sorted(cards, key=lambda c: (c[1].group == DONE, c[1].due is None, c[1].due or date.max))


def retours_by_urgency(deployments, today: date | None = None) -> list[tuple]:
    """(fiche, retour) dans l'ordre où les traiter : les KO, les retards, les échéances sous 7 jours (la plus ancienne d'abord),
    puis les autres et les terminés, dans l'ordre de Notion."""
    today = today or date.today()

    def rank(card: tuple) -> tuple:
        r = card[1]
        tone = due_gap(r.due, today)[0] if r.is_open else ""
        place = 4 if not r.is_open else 0 if r.group == KO else {"late": 1, "soon": 2}.get(tone, 3)
        return place, (r.due or date.max) if place < 3 else date.max
    return sorted(((d, r) for d in deployments for r in d.retours), key=rank)


def due_gap(due: date | None, today: date) -> tuple[str, str]:
    """Écart d'une échéance au jour : (ton, texte). « late » en retard, « soon » sous 7 jours, sinon rien à dire."""
    if due is None:
        return "", ""
    days = (due - today).days
    if days < 0:
        return "late", f"{-days} j de retard"
    if days <= 7:
        return "soon", ("aujourd'hui", "demain")[days] if days < 2 else f"dans {days} j"
    return "", ""


NOTION_PAGE = re.compile(r"^https://(?:app\.notion\.com|www\.notion\.so)/(?:p/)?([0-9a-f]{32})$")


def notion_link(url: str) -> str:
    """Lien ouvrable d'une page Notion. La synchro SQL renvoie « https://app.notion.com/<id> », sans le « /p/ »
    qu'attend Notion (lien en erreur) : on le remet. Les autres adresses sont laissées telles quelles."""
    match = NOTION_PAGE.match((url or "").replace("-", "") if url and "notion" in url else url or "")
    return f"https://app.notion.com/p/{match.group(1)}" if match else url


def milestone_number(name: str) -> int | None:
    """Numéro d'un jalon inté (« Jalon 12 : Prépa recette » → 12), comme la formule « N° jalon » de Notion. None : aucun."""
    found = re.match(r"Jalon (\d+)", name or "")
    return int(found.group(1)) if found else None


def first_milestone(cards) -> int | None:
    """Numéro du premier jalon inté de ces cartes. None : aucune n'est rattachée à un jalon numéroté."""
    return min((n for a in cards if (n := milestone_number(a.milestone)) is not None), default=None)


def status_group(status: str, statuses: dict[str, str], unknown: str = TODO) -> str:
    return statuses.get(status, unknown)


def group_counts(groups: list[str]) -> dict[str, int]:
    """Nombre d'éléments par groupe de statut, dans l'ordre à faire, en cours, KO, (à classer,) terminé.
    « À classer » n'apparaît que s'il compte au moins un élément : seuls les retours en ont."""
    return {g: groups.count(g) for g in GROUP_LABELS if g != OTHER or OTHER in groups}


def done_percent(done: int, total: int) -> int:
    """Part terminée, en % : 100 seulement quand tout l'est (299 sur 300 s'arrondirait à 100, « Intégration terminée »)."""
    if not total:
        return 0
    return 100 if done == total else min(round(100 * done / total), 99)


@dataclass
class ResourceInjection:
    name: str
    status: str = "A faire"
    dag_id: str | None = None
    note: str = ""

    @property
    def group(self) -> str:
        return status_group(self.status, INJECTION_STATUSES)


CED_TITLE = re.compile(r"\b(CED|GED|fichiers?)\b", re.IGNORECASE)


@dataclass
class Action:
    title: str
    status: str = "À faire"
    injection_status: str = ""  # « Statut intégration - Injections » : montré sur la fiche de la carte seulement, l'état vient de « Statut »
    injection: bool = False  # carte d'injection : « INTE Injection » dans Actions à mener (manuel ou Bible)
    resources: list[str] = field(default_factory=list)  # ressources liées (noms orchestrator : firm, visit_histo…)
    teams: list[str] = field(default_factory=list)  # équipes (INTE, OPS, Formation…), d'après les types d'action
    owner: str = ""
    due: date | None = None
    comment: str = ""
    vigilance: bool = False
    event: bool = False  # « Événement » : dates clés
    notion_url: str = ""
    owners: list[str] = field(default_factory=list)  # « Responsable » : noms (uuids Notion dans la fiche, traduits à la lecture)
    retour_type: str = ""  # « Type de retour - inté » : « Demande inté » ou « Retour CDP » ; vide : pas un retour inté ↔ delivery
    parent_ref: str = ""  # référence (ref) du ticket auquel la carte est rattachée (« Parent item ») ; vide : aucun
    milestone: str = ""  # jalon inté de la carte, celui de sa carte Bible (« Jalon 12 : Prépa recette ») ; vide : aucun

    @property
    def group(self) -> str:
        return status_group(self.status, ACTION_STATUSES)

    @property
    def responsibles(self) -> list[str]:
        """Ses responsables : ceux de Notion (owners), et celui d'une fiche écrite à la main (owner)."""
        return list(dict.fromkeys(filter(None, [self.owner, *self.owners])))

    @property
    def counts_as_open(self) -> bool:
        """Non terminée, hors carte d'injection (comptée à part) : le compteur « Actions ouvertes » et la liste qu'il ouvre."""
        return self.group != DONE and not self.injection

    @property
    def is_active(self) -> bool:
        """Action à suivre, jamais une action terminée : vigilance, date clé, échéance passée ou dans les 30 jours, ou travail en
        cours."""
        if self.group == DONE:
            return False
        return bool(self.vigilance or self.event
                    or (self.due and (self.due - date.today()).days <= 30)
                    or self.group == IN_PROGRESS)

    @property
    def is_exchange(self) -> bool:
        """Retour inté ↔ delivery : une carte créée depuis un ticket du projet, pas une action du projet elle-même."""
        return bool(self.retour_type)

    @property
    def ref(self) -> str:
        """Référence courte de la carte (6 derniers caractères de l'id Notion), comme l'id d'un retour."""
        found = re.findall(r"[0-9a-f]{32}", (self.notion_url or "").replace("-", ""))
        return found[-1][-6:].upper() if found else ""

    @property
    def is_ced(self) -> bool:
        """Carte d'intégration sur les fichiers (CED) : « CED », « GED » ou « fichier(s) » dans l'intitulé d'une carte
        d'injection ou préfixée [INTE]. Notion n'a pas de champ dédié : règle sur l'intitulé, à revoir si besoin."""
        inte = self.injection or self.title.upper().startswith("[INTE]")
        return inte and bool(CED_TITLE.search(self.title))


@dataclass
class RetourRecette:
    """Retour de recette. Métadonnées dans la fiche (versionnée) ; contenu (commentaire, exemple, analyse…)
    lu à part depuis data/notion/<client>/contenu-recette.json, exclu de git (décision du 2026-11-05).
    """

    id: str
    status: str = "À faire"
    data_type: str = ""  # « Type de données » (Visites historiques, AMT…)
    software: str = ""  # « Logiciel »
    owners: list[str] = field(default_factory=list)  # « Responsable » : noms (uuids Notion dans la fiche, traduits à la lecture)
    resource: str | None = None  # ressource orchestrator, si connue
    due: date | None = None
    created: date | None = None
    notion_url: str = ""
    # contenu Notion (contenu-recette.json)
    ligne: str = ""  # « Ligne du cahier de recette »
    type_retour: str = ""
    commentaire_client: str = ""
    exemple: str = ""
    analyse: str = ""
    solutions: str = ""
    discussion: str = ""
    echanges: str = ""

    @property
    def content(self) -> list[tuple[str, str]]:
        """(libellé, texte) des champs de contenu renseignés, dans l'ordre de lecture d'un retour."""
        fields = [("Ligne du cahier de recette", self.ligne), ("Type de retour", self.type_retour),
                  ("Commentaire client", self.commentaire_client), ("Exemple salarié / adhérent", self.exemple),
                  ("Analyse padoa", self.analyse), ("Solutions possibles", self.solutions),
                  ("Discussion INTE/OPS", self.discussion), ("Échanges / suivi", self.echanges)]
        return [(label, text) for label, text in fields if text]

    @property
    def group(self) -> str:
        return status_group(self.status, RETOUR_STATUSES, OTHER)

    @property
    def is_open(self) -> bool:
        return self.group != DONE

    @property
    def subject(self) -> str:
        """Ce dont parle le retour, partout où il est montré."""
        return self.ligne or self.data_type or "Type de données non précisé"

    @property
    def label(self) -> str:
        return f"Retour {self.id}" + (f" · {self.ligne or self.data_type}" if (self.ligne or self.data_type) else "")


@dataclass
class Regle:
    title: str
    resource_table: str = ""
    type: str = ""  # Règle obligatoire - padoa, Règle par défaut - logiciel…
    application: str = ""  # Par requête, En flux - Extract…
    status: str = ""


@dataclass
class Remontee:
    title: str
    contexte: str = ""  # Formation, Déploiement, Quotidien
    status: str = "À traiter"
    posted: date | None = None
    slack_url: str = ""


@dataclass
class Link:
    label: str
    url: str


@dataclass
class Stack:
    """Une stack Padoa du client (prod, recette, formation…), saisie dans la configuration du client (config/clients/<slug>.yaml)."""
    label: str
    url: str
    env: str = ""


HEALTH_LABELS = {
    "ok": "Dans les temps",
    "warn": "En retard",
    "ko": "Très en retard",
    "done": "Intégration terminée",
    "none": "Avancement attendu non calculable (dates de réception ou de freeze manquantes)",
}

MILESTONE_LABELS = {
    "kickoff": "Kick-off",
    "reception_donnees": "Réception des données",
    "recette_1": "Recette 1",
    "recette_2": "Recette 2",
    "recette_3": "Recette 3",
    "freeze": "Freeze",
    "formation": "Formation",
    "deploiement": "Déploiement",
    "deploiement_lot2": "Déploiement lot 2",
}


@dataclass
class Deployment:
    slug: str
    client: str
    software: str
    status: str = "en cours"
    emoji: str = ""  # icône du dashboard d'intégration dans Notion
    icone: str = ""  # ou son image, téléchargée dans data/notion/<slug>/ (servie par /icones/<slug>)
    orchestrator: list[str] = field(default_factory=list)  # clés client de l'orchestrator (configuration du client)
    notion_url: str = ""
    notion_label: str = ""  # libellé du dashboard intégration (configuration) ; vide : « Dashboard »
    synced_at: str = ""  # fiche réécrite (données changées), « JJ/MM/AAAA HH:MM »
    checked_at: str = ""  # dernière vérification dans Notion, même sans changement (data/notion/verifications.json)
    injection_counts: dict[str, int] = field(default_factory=dict)  # nb de cartes d'injection par « Statut »
    milestones: dict[str, date] = field(default_factory=dict)
    links: list[Link] = field(default_factory=list)
    stacks: list[Stack] = field(default_factory=list)
    drive: list[Link] = field(default_factory=list)  # dossiers et fichiers Google Drive du client (configuration), jamais lus par Jarvis
    dashboards: list[Link] = field(default_factory=list)  # autres dashboards Notion du client (configuration)
    resources: list[ResourceInjection] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    retours: list[RetourRecette] = field(default_factory=list)
    regles: list[Regle] = field(default_factory=list)
    remontees: list[Remontee] = field(default_factory=list)
    pending: bool = False  # client configuré, pas encore synchronisé : fiche vide en attendant la première synchro
    unreadable: str = ""  # fiche ou configuration illisible sur le disque : ce qui ne va pas, à montrer (page Clients, fiche)
    # Ressources dont toutes les cartes d'injection sont « Non concerné » dans Notion : leurs cartes ne sont pas chargées, mais
    # un DAG de groupe les injecterait quand même (cockpit.group_risks le signale).
    not_concerned: list[str] = field(default_factory=list)
    configured: bool = False  # a un yaml de configuration (sinon : fiche seule, à configurer avant de pouvoir l'archiver)
    archived: bool = False  # client archivé (configuration) : hors menu, accueil, notifications et synchro
    archived_at: date | None = None
    auto_sync: bool = False  # Jarvis relit Notion tout seul pour ce client (configuration, bouton de sa fiche)

    @property
    def last_sync(self) -> datetime | None:
        """Dernière synchro : la plus récente entre la dernière écriture de la fiche et la dernière vérification."""
        def parse(value: str) -> datetime | None:
            try:
                return datetime.strptime(value, "%d/%m/%Y %H:%M") if value else None
            except ValueError:
                return None
        return max(filter(None, (parse(self.synced_at), parse(self.checked_at))), default=None)

    @property
    def go_live(self) -> date | None:
        return self.milestones.get("deploiement")

    @property
    def last_live(self) -> date | None:
        """Dernière mise en service prévue ou faite (« deploiement », « deploiement_lot2 ») ; None : aucune date."""
        return max((day for key, day in self.milestones.items() if key.startswith("deploiement")), default=None)

    def ended_on(self, today: date | None = None) -> date | None:
        """Jour où le déploiement s'est terminé : sa dernière mise en service, une fois passée ; sinon le jour de
        l'archivage. Un lot encore à venir, et le projet n'est pas fini."""
        today = today or date.today()
        if self.last_live and self.last_live < today:
            return self.last_live
        return (self.archived_at or today) if self.archived else None

    @property
    def days_left(self) -> int | None:
        return (self.go_live - date.today()).days if self.go_live else None

    @property
    def progress(self) -> int:
        """Avancement intégration : part des cartes (synchro Notion) ou des ressources au statut terminé, en %."""
        if self.injection_counts:
            total = sum(self.injection_counts.values())
            done = sum(n for s, n in self.injection_counts.items() if status_group(s, ACTION_STATUSES) == DONE)
            return done_percent(done, total)
        return done_percent(sum(r.group == DONE for r in self.resources), len(self.resources))

    @property
    def injection_blocks(self) -> list[dict]:
        """Cartes d'injection regroupées par ressources liées, les blocs à problème d'abord (KO, puis en cours…)."""
        return self._injection_blocks(lambda a: [tuple(a.resources)])

    @property
    def injection_lines(self) -> list[dict]:
        """Lignes de l'onglet Injections : comme injection_blocks, mais une ressource par ligne (donc un DAG à lancer) ;
        une carte liée à plusieurs ressources est sous chacune. Les cartes sans ressource liée forment la dernière ligne."""
        return self.lines_of(self.injection_cards)

    def lines_of(self, cards: list[Action]) -> list[dict]:
        """Les lignes d'injection (une par ressource) de ces cartes seulement : celles d'un jalon, par exemple."""
        return self._injection_blocks(lambda a: [(r,) for r in a.resources] or [()], cards)

    def _injection_blocks(self, keys_of, cards: list[Action] | None = None) -> list[dict]:
        blocks: dict[tuple[str, ...], list[Action]] = {}
        for a in self.injection_cards if cards is None else cards:
            for key in keys_of(a):
                blocks.setdefault(key, []).append(a)
        rank = GROUP_RANK
        out = []
        for key, cards in blocks.items():
            counts = group_counts([a.group for a in cards])
            worst = min((rank[g] for g, n in counts.items() if n), default=3)
            out.append({
                "resources": list(key),
                "id": "-".join(key) or "sans-ressource",
                "label": " + ".join(key) or "Sans ressource liée",
                "cards": sorted(cards, key=lambda a: (rank[a.group], a.due or date.max, a.title)),
                "counts": counts,
                "worst": worst,
            })
        return sorted(out, key=lambda b: (not b["resources"], b["worst"], b["label"]))

    def injection_state(self, resources) -> dict:
        """Où en sont les cartes d'injection liées à l'une de ces ressources (ligne d'un groupe, onglet Injections) :
        {group: l'état le plus en retard, vide sans carte ; cards ; ko}."""
        groups = [a.group for a in self.injection_cards if set(a.resources) & set(resources)]
        worst = next((g for g in (KO, IN_PROGRESS, TODO, DONE) if g in groups), "")
        return {"group": worst, "cards": len(groups), "ko": groups.count(KO)}

    @property
    def blocking_points(self) -> list[dict]:
        """« Où ça coince » : blocs d'injection (cartes regroupées par ressources liées, comme l'onglet Injections) et types de
        retours de recette qui ont au moins un KO, les plus de KO d'abord, puis le plus d'éléments ouverts.
        Un KO d'injection et un KO de recette pèsent pareil. Chaque point mène à sa liste (bloc ou filtre « type »)."""
        points = [{"kind": "injection", "label": b["label"], "resources": b["resources"], "counts": b["counts"], "total": len(b["cards"]),
                   "href": f"/deploiements/{self.slug}/injections?vue=ressources#{self.slug}-{(b['resources'] or [b['id']])[0]}"}  # la ligne de sa première ressource
                  for b in self.injection_blocks]
        by_type: dict[str, list[str]] = {}
        for r in self.retours:
            by_type.setdefault(r.data_type, []).append(r.group)
        recette = f"/deploiements/{self.slug}/recette"
        points += [{"kind": "retour", "label": t or "Type non précisé", "resources": [], "counts": group_counts(groups), "total": len(groups),
                    "href": f"{recette}#type={quote(t)}" if t else recette}  # sans type : pas de filtre qui viderait la liste
                   for t, groups in by_type.items()]
        for p in points:
            p["open"] = p["total"] - p["counts"][DONE]
        return sorted((p for p in points if p["counts"][KO]), key=lambda p: (-p["counts"][KO], -p["open"], p["label"]))

    @property
    def ced_cards(self) -> list[Action]:
        return [a for a in self.actions if a.is_ced]

    @property
    def injection_cards(self) -> list[Action]:
        """Cartes d'injection (« INTE Injection » dans Actions à mener), toutes, « À faire » compris."""
        return [a for a in self.actions if a.injection]

    @property
    def expected_progress(self) -> int | None:
        """Avancement attendu : linéaire de 0 % à la réception des données à 100 % au freeze."""
        start, end = self.milestones.get("reception_donnees"), self.milestones.get("freeze")
        if not start or not end or end <= start:
            return None
        ratio = (date.today() - start).days / (end - start).days
        return round(100 * min(max(ratio, 0), 1))

    @property
    def health(self) -> str:
        """Même règle que « 📊 Inté - Statut » dans Notion."""
        if self.progress == 100:
            return "✅"
        if self.expected_progress is None:
            return "⚪"
        gap = self.progress - self.expected_progress
        return "🟢" if gap >= -5 else "🟠" if gap >= -15 else "🔴"

    @property
    def health_level(self) -> str:
        """ok, warn, ko, done ou none : classe CSS de la pastille de santé."""
        return {"🟢": "ok", "🟠": "warn", "🔴": "ko", "✅": "done"}.get(self.health, "none")

    @property
    def health_label(self) -> str:
        return HEALTH_LABELS[self.health_level]

    @property
    def days_to_freeze(self) -> int | None:
        freeze = self.milestones.get("freeze")
        return (freeze - date.today()).days if freeze else None

    @property
    def injection_groups(self) -> dict[str, int]:
        if self.injection_counts:
            counts = {g: 0 for g in GROUP_LABELS if g != OTHER}
            for status, n in self.injection_counts.items():
                counts[status_group(status, ACTION_STATUSES)] += n
            return counts
        return group_counts([r.group for r in self.resources])

    @property
    def retour_groups(self) -> dict[str, int]:
        return group_counts([r.group for r in self.retours])

    @property
    def open_retours_by_type(self) -> list[tuple[str, int]]:
        counts: dict[str, int] = {}
        for r in self.open_retours:
            key = r.data_type or "Non précisé"
            counts[key] = counts.get(key, 0) + 1
        return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))

    @property
    def timeline(self) -> dict | None:
        """Position d'aujourd'hui et des jalons entre le kick-off (ou le premier jalon) et le déploiement, en %."""
        if not self.milestones or not self.go_live:
            return None
        start = self.milestones.get("kickoff") or min(self.milestones.values())
        span = (self.go_live - start).days
        if span <= 0:
            return None
        pos = lambda d: round(100 * min(max((d - start).days / span, 0), 1), 1)
        marks = [(MILESTONE_LABELS.get(k, k), v, pos(v)) for k, v in sorted(self.milestones.items(), key=lambda kv: kv[1])
                 if start <= v <= self.go_live]
        return {"start": start, "end": self.go_live, "today": pos(date.today()), "marks": marks}

    @property
    def vigilance(self) -> list[Action]:
        return [a for a in self.actions if a.vigilance and a.group != DONE]

    @property
    def open_actions(self) -> int:
        """Actions non terminées, hors cartes d'injection (comptées à part)."""
        return sum(a.counts_as_open for a in self.actions)

    @property
    def open_retours(self) -> list[RetourRecette]:
        return [r for r in self.retours if r.is_open]

    @property
    def exchanges(self) -> list[Action]:
        """Retours inté ↔ delivery : les cartes créées depuis un ticket du projet (« Type de retour - inté » renseigné)."""
        return [a for a in self.actions if a.is_exchange]

    def exchanges_on(self, ref: str) -> list[Action]:
        """Retours inté ↔ delivery rattachés à ce ticket, les ouverts d'abord."""
        return sorted((a for a in self.exchanges if ref and a.parent_ref == ref), key=lambda a: a.group == DONE)

    def ticket(self, ref: str) -> Action | None:
        """La carte de cette référence (le ticket d'un retour inté ↔ delivery)."""
        return next((a for a in self.actions if ref and a.ref == ref), None)
