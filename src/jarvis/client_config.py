"""Configuration des clients suivis : un yaml par client dans config/clients/ (hors git, propre à chaque utilisateur).

Écrite par la page « Ajouter un client » de l'app ou à la main (modèle : config.example/clients/exemple.yaml).
Enregistrer un client écrit aussi ses requêtes SQL (queries.write) ; la synchro charge ensuite ses données.
"""

import re
import unicodedata
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import date, datetime
from pathlib import Path

import yaml

from jarvis.safe_write import write_text
from jarvis import queries
from jarvis.config import PROJECT_ROOT, clients_dir, deployments_dir
from jarvis.queries import ConfigError, page_id_of

HEADER = ("# Client suivi par Jarvis : configuration locale (hors git), modifiable depuis l'app (Clients → Configurer).\n"
          "# L'app réécrit ce fichier : les commentaires ne sont pas conservés, les clés ajoutées à la main si.\n")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
DB_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")  # passé tel quel au script de connexion (sources/client_db.py)


def slugify(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:40]


def _day(value) -> date | None:
    """Jour lu dans un yaml : une date, ou son texte AAAA-MM-JJ ; None s'il manque ou a été mal retouché à la main."""
    try:
        return value if isinstance(value, date) else date.fromisoformat(str(value))
    except ValueError:
        return None


def _port(value) -> int:
    """Port lu dans un yaml ou un formulaire ; 0 s'il manque ou n'est pas un nombre."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _list(value) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [v.strip() for v in re.split(r"[,\n;]", str(value or "")) if v.strip()]  # str : « orchestrator: 1234 » est lu comme un nombre


def _rows(value) -> list[dict]:
    """Liens d'un yaml retouché à la main : seulement les lignes {…: …}, rien si ce n'est pas une liste."""
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


class UnreadableConfig(ConfigError):
    """Le yaml d'un client, mal retouché à la main : lui seul est mis de côté (unreadable), les autres s'affichent."""


@dataclass
class ClientConfig:
    slug: str
    client: str
    page_id: str
    software: str = ""
    status: str = "en cours"
    notion_url: str = ""
    notion_label: str = ""  # libellé du dashboard intégration (page « Liens ») ; vide : « Dashboard intégration »
    recette_clients: list[str] = field(default_factory=list)
    orchestrator: list[str] = field(default_factory=list)
    stacks: list[dict] = field(default_factory=list)
    drive: list[dict] = field(default_factory=list)  # liens Google Drive du client : ouverts par l'utilisateur, jamais lus par Jarvis
    dashboards: list[dict] = field(default_factory=list)  # autres dashboards Notion du client (déploiement, formation…)
    archived: bool = False  # on ne travaille plus dessus : hors menu, accueil, notifications et synchro ; fiche gardée, consultable
    archived_at: date | None = None  # jour de l'archivage ; None si le client est suivi (ou la date illisible)
    auto_sync: bool = False  # Jarvis relit Notion tout seul pour ce client (bouton de sa fiche) ; non par défaut : à la demande
    db_name: str = ""  # base de données d'intégration du client, ouverte par un tunnel depuis sa fiche (sources/client_db.py)
    db_port: int = 0  # port local de ce tunnel sur la machine de Jarvis ; 0 : non renseigné

    @property
    def stacks_text(self) -> str:
        """Stacks au format du formulaire : une par ligne, « env | libellé | adresse ». Sans environnement, un libellé qui
        contient « | » garde sa place par un « | » en tête : son début serait relu comme l'environnement."""
        return "\n".join(("| " if not s.get("env") and "|" in s.get("label", "") else "")
                         + " | ".join(filter(None, [s.get("env", ""), s.get("label", ""), s.get("url", "")])) for s in self.stacks)

    @property
    def dashboards_text(self) -> str:
        """Dashboards au format du formulaire : un par ligne, « libellé | adresse »."""
        return "\n".join(f"{l['label']} | {l['url']}" for l in self.dashboards)

    @property
    def drive_text(self) -> str:
        """Liens Drive au format du formulaire : un par ligne, « libellé | adresse »."""
        return "\n".join(f"{l['label']} | {l['url']}" for l in self.drive)

    def to_yaml(self) -> str:
        data = asdict(self)
        if not self.archived:  # un client suivi n'a aucune clé d'archivage dans son yaml
            del data["archived"], data["archived_at"]
        if not self.auto_sync:  # comme l'archivage : la clé n'apparaît que quand elle dit quelque chose
            del data["auto_sync"]
        if not self.notion_label:
            del data["notion_label"]
        if not self.db_name:
            del data["db_name"], data["db_port"]
        return HEADER + yaml.safe_dump(data, allow_unicode=True, sort_keys=False)

    @classmethod
    def from_deployment(cls, d) -> "ClientConfig":
        """Point de départ pour configurer une fiche qui n'a pas encore de yaml (sa fiche Notion reste à renseigner)."""
        return cls(slug=d.slug, client=d.client, page_id="", software=d.software, status=d.status, notion_url=d.notion_url,
                   orchestrator=list(d.orchestrator), stacks=[asdict(s) for s in d.stacks])


FIELDS = tuple(f.name for f in fields(ClientConfig))


def _normalize(slug: str, data: dict) -> ClientConfig:
    """Seule lecture d'un yaml client (app, synchro, routine) : listes et valeurs par défaut harmonisées."""
    return ClientConfig(
        slug=slug, client=str(data.get("client") or slug), page_id=str(data.get("page_id") or ""),
        software=str(data.get("software") or ""), status=str(data.get("status") or "en cours"),
        notion_url=str(data.get("notion_url") or ""), notion_label=str(data.get("notion_label") or ""), recette_clients=_list(data.get("recette_clients")),
        orchestrator=_list(data.get("orchestrator")),
        stacks=[{"env": str(s.get("env") or ""), "label": str(s.get("label") or (_host(url) if _is_web(url) else url)), "url": url}
                for s in _rows(data.get("stacks")) if (url := str(s.get("url") or ""))],
        drive=[{"label": str(l.get("label") or "Drive"), "url": str(l["url"])} for l in _rows(data.get("drive")) if is_drive(str(l.get("url") or ""))],
        dashboards=[{"label": str(l.get("label") or "Notion"), "url": str(l["url"])} for l in _rows(data.get("dashboards"))
                    if is_notion(str(l.get("url") or ""))],
        archived=bool(data.get("archived")), archived_at=_day(data.get("archived_at")) if data.get("archived") else None,
        auto_sync=bool(data.get("auto_sync")),
        db_name=str(data.get("db_name") or "").strip(), db_port=_port(data.get("db_port")),
    )


def _read(path: Path) -> dict:
    """Contenu d'un yaml client ; UnreadableConfig, qui nomme le fichier et la ligne, s'il a été mal retouché à la main."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        mark = getattr(e, "problem_mark", None)
        raise UnreadableConfig(f"Configuration illisible : corrige config/clients/{path.name}" + (f", ligne {mark.line + 1}." if mark else ".")) from e
    if data is not None and not isinstance(data, dict):
        raise UnreadableConfig(f"Configuration illisible : config/clients/{path.name} doit contenir des lignes « clé: valeur ».")
    return data or {}


def read_file(path: Path) -> ClientConfig | None:
    """Configuration lue dans ce fichier ; None s'il n'existe pas, UnreadableConfig s'il est illisible."""
    return _normalize(path.stem, _read(path)) if path.is_file() else None


def parse_stacks(text: str) -> list[dict]:
    """Une stack par ligne : « env | libellé | adresse », « libellé | adresse » ou une adresse seule."""
    return checked_links(text_rows(text, env=True), "stack")


DRIVE_HOSTS = ("drive.google.com", "docs.google.com")
NOTION_HOSTS = ("app.notion.com", "www.notion.so", "notion.so")


def is_drive(url: str) -> bool:
    """Adresse Google Drive (drive.google.com, docs.google.com) : seules acceptées comme liens Drive ; logo Drive dans le dock."""
    return any(url.startswith(f"https://{host}/") for host in DRIVE_HOSTS)


def is_notion(url: str) -> bool:
    return any(url.startswith(f"https://{host}/") for host in NOTION_HOSTS)


def text_rows(text: str, env: bool = False) -> list[dict]:
    """Liens saisis en texte, un par ligne : « libellé | adresse » (« env | libellé | adresse » pour une stack) ou l'adresse
    seule → lignes {env, label, url, line}, comme celles de la page « Liens » (line : la ligne, pour les messages)."""
    rows = []
    for line in (text or "").splitlines():
        before, _, url = line.rstrip(" \t|").rpartition("|")  # l'adresse est après le dernier « | » : le libellé peut en contenir
        if not url.strip():
            continue
        first, cut, label = before.partition("|") if env else ("", "", before)
        if env and not (cut and label.strip(" \t|")):  # deux parties seulement : pas d'environnement
            first, label = "", first
        rows.append({"env": first.strip(), "label": label.strip(" \t|"), "url": url.strip(), "line": line.strip()})
    return rows


def _host(url: str) -> str:
    return url.split("//", 1)[1].split("/", 1)[0]


def _is_web(url: str) -> bool:
    return url.startswith(("http://", "https://"))


# sorte de lien : (adresses acceptées, nom dans les messages, adresse attendue, libellé par défaut)
LINK_KINDS = {
    "drive": (is_drive, "Lien Drive", "adresse https://drive.google.com/… ou https://docs.google.com/… attendue", lambda url: "Drive"),
    "notion": (is_notion, "Dashboard", "adresse https://app.notion.com/… attendue", lambda url: "Notion"),
    "stack": (_is_web, "Stack", "l'adresse doit commencer par https://", _host),
    "other": (_is_web, "Lien", "adresse https://… attendue", _host),
}


def link_kind(url: str) -> str:
    """Sorte d'un lien d'après son adresse : Drive, Notion, sinon une stack."""
    return "drive" if is_drive(url) else "notion" if is_notion(url) else "stack"


def links_by_kind(rows: list[dict]) -> dict[str, list[dict]]:
    """Range des liens saisis (fenêtre « Modifier » de la barre des liens) d'après leur adresse. Le dashboard intégration garde son
    rôle tant que son adresse reste une adresse Notion."""
    found = {"integration": [], "drive": [], "dashboards": [], "stacks": []}
    for row in rows:
        if not row["url"]:
            raise ConfigError(f"« {row['label']} » : il manque son adresse")
        kind = {"drive": "drive", "notion": "integration" if row["role"] == "integration" else "dashboards", "stack": "stacks"}[link_kind(row["url"])]
        # Une stack est montrée par son environnement (« prod ») : gardé tel quel, elle retrouve son libellé ; changé, c'est son nouveau nom.
        found[kind].append(row | ({"label": row["kept"]} if row["env"] and row["label"] == row["env"] else {"env": ""}))
    return found


def checked_links(rows: list[dict], kind: str) -> list[dict]:
    """Liens d'une sorte (LINK_KINDS) tels que la configuration les garde, {label, url} ({env, label, url} pour une stack),
    à partir de lignes {env, label, url} (page « Liens », ou text_rows). Une ligne vide est ignorée ; ConfigError pour une
    ligne sans adresse ou dont l'adresse ne convient pas. Drive : Jarvis n'en fait que des liens à ouvrir, jamais lus."""
    accepts, name, expected, default_label = LINK_KINDS[kind]
    links = []
    for row in rows:
        env, label, url = (str(row.get(k) or "").strip() for k in ("env", "label", "url"))
        what = row.get("line") or label or env or url
        if not url:
            if what:
                raise ConfigError(f"{name} « {what} » : il manque son adresse")
            continue
        if not accepts(url):
            raise ConfigError(f"{name} « {what} » : {expected}")
        links.append({"env": env, "label": label or default_label(url), "url": url} if kind == "stack"
                     else {"label": label or default_label(url), "url": url})
    return links


def parse_dashboards(text: str) -> list[dict]:
    """Autres dashboards Notion du client, un par ligne : « libellé | adresse ». Seulement des adresses Notion."""
    return checked_links(text_rows(text), "notion")


def parse_drive(text: str) -> list[dict]:
    """Un lien par ligne : « libellé | adresse » ou l'adresse seule. Seulement drive.google.com et docs.google.com."""
    return checked_links(text_rows(text), "drive")


def from_form(form: dict, existing_slug: str | None = None) -> ClientConfig:
    name = (form.get("client") or "").strip()
    if not name:
        raise ConfigError("Le nom du client est obligatoire.")
    slug = existing_slug or (form.get("slug") or "").strip().lower() or slugify(name)
    if not SLUG.match(slug):
        raise ConfigError("Identifiant invalide : lettres minuscules, chiffres et tirets.")
    dashboard = (form.get("notion_url") or "").strip()
    if dashboard and not dashboard.startswith(("http://", "https://")):
        raise ConfigError("Le lien du dashboard Notion doit être une adresse https://")
    db_name, db_port = (form.get("db_name") or "").strip(), _port(form.get("db_port"))
    if db_name:
        check_database_form(db_name, db_port)
    return ClientConfig(
        slug=slug,
        client=name,
        page_id=page_id_of(form.get("page_id") or ""),
        software=(form.get("software") or "").strip(),
        status=(form.get("status") or "en cours").strip() or "en cours",
        notion_url=dashboard,
        recette_clients=_list(form.get("recette_clients")),
        orchestrator=_list(form.get("orchestrator")),
        stacks=parse_stacks(form.get("stacks") or ""),
        drive=parse_drive(form.get("drive") or ""),
        dashboards=parse_dashboards(form.get("dashboards") or ""),
        db_name=db_name, db_port=db_port,
    )


def load(slug: str, root: Path = PROJECT_ROOT) -> ClientConfig | None:
    return read_file(clients_dir(root) / f"{slug}.yaml")


def slugs(root: Path = PROJECT_ROOT) -> list[str]:
    """Clients configurés, archivés compris."""
    return sorted(p.stem for p in clients_dir(root).glob("*.yaml"))


def exists(slug: str, root: Path = PROJECT_ROOT) -> bool:
    return (clients_dir(root) / f"{slug}.yaml").is_file()


def _sorted_out(root: Path) -> tuple[list[ClientConfig], dict[str, str]]:
    """(configurations lues, {identifiant: pourquoi} de celles qui ne se lisent pas)."""
    read, broken = [], {}
    for slug in slugs(root):
        try:
            if config := load(slug, root):
                read.append(config)
        except UnreadableConfig as e:
            broken[slug] = str(e)
    return read, broken


def base_moves(before: ClientConfig, db_name: str, db_port) -> bool:
    """Cette saisie change la base ou le port d'un client qui en avait : son tunnel ouvert ne vaudrait plus."""
    return bool(before.db_name) and (before.db_name, before.db_port) != (db_name.strip(), _port(db_port))


def all_configs(root: Path = PROJECT_ROOT) -> list[ClientConfig]:
    """Clients configurés dont le yaml se lit, archivés compris ; les autres : unreadable."""
    return _sorted_out(root)[0]


def unreadable(root: Path = PROJECT_ROOT) -> dict[str, str]:
    """{identifiant: ce qui ne va pas} des yaml illisibles : la page Clients les nomme."""
    return _sorted_out(root)[1]


def active_configs(root: Path = PROJECT_ROOT) -> list[ClientConfig]:
    """Clients suivis (non archivés) : liste unique pour la synchro, la routine et « Tout rafraîchir »."""
    return [c for c in all_configs(root) if not c.archived]


def active_slugs(root: Path = PROJECT_ROOT) -> list[str]:
    return [c.slug for c in active_configs(root)]


def save(config: ClientConfig, root: Path = PROJECT_ROOT, new: bool = False) -> Path:
    """Écrit config/clients/<slug>.yaml et les requêtes du client. Refuse d'écraser un client existant à la création."""
    folder = clients_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{config.slug}.yaml"
    if new and path.exists():
        raise ConfigError(f"Un client « {config.slug} » existe déjà : choisis un autre identifiant ou modifie-le.")
    twin = next((c for c in all_configs(root) if c.slug != config.slug and c.page_id and c.page_id == config.page_id), None)
    if twin:  # deux clients sur la même fiche Notion : l'un des deux affiche les données de l'autre
        raise ConfigError(f"Cette fiche Notion est déjà celle du client « {twin.client} » ({twin.slug}).")
    _check_database_port(config.slug, config.db_port, root)
    queries.render(asdict(config))  # refuse une fiche Notion mal renseignée avant d'écrire, pas après
    _write(path, config)
    queries.write(config.slug, asdict(config), root)
    return path


def _write(path: Path, config: ClientConfig) -> None:
    extra = {}
    if path.is_file():  # clés ajoutées à la main : conservées (les commentaires, eux, ne le sont pas)
        extra = {k: v for k, v in _read(path).items() if k not in FIELDS}
    text = config.to_yaml()
    if extra:
        text += yaml.safe_dump(extra, allow_unicode=True, sort_keys=False)
    write_text(path, text)


def set_archived(slug: str, archived: bool, root: Path = PROJECT_ROOT) -> bool:
    """Archive un client (on ne travaille plus dessus) ou le remet dans le suivi. Rien ne bouge sur le disque : seul son yaml
    le note. Archivé, il sort du menu, de l'accueil, des notifications et de la synchro ; sa fiche reste consultable.
    Renvoie False s'il était déjà dans cet état."""
    config = load(slug, root)
    if config is None:
        raise ConfigError(f"Client inconnu : {slug}")
    if config.archived == archived:
        return False
    # Seul le yaml change : ni requêtes ni contrôles de save(), qui refuseraient un client à la fiche Notion mal renseignée.
    _write(clients_dir(root) / f"{slug}.yaml", replace(config, archived=archived, archived_at=date.today() if archived else None))
    return True


def set_auto_sync(slug: str, on: bool, root: Path = PROJECT_ROOT) -> bool:
    """Active ou coupe la synchro automatique de ce client. Seul son yaml change, comme pour l'archivage.
    Renvoie False s'il était déjà dans cet état."""
    config = load(slug, root)
    if config is None:
        raise ConfigError(f"Client inconnu : {slug}")
    if config.auto_sync == on:
        return False
    _write(clients_dir(root) / f"{slug}.yaml", replace(config, auto_sync=on))
    return True


DB_NAME_HABIT = "integration-db-{client}-cnpg"  # nom habituel de la base d'un client : proposé, jamais imposé
DB_FIRST_PORT = 15432  # premier port proposé pour le tunnel d'un client ; les suivants montent de un en un


def check_database_form(db_name: str, db_port: int) -> None:
    if not (DB_NAME.match(db_name) and 1024 <= db_port <= 65535):
        raise ConfigError("Base de données : un nom en minuscules, chiffres et tirets, et un port local entre 1024 et 65535.")


def _check_database_port(slug: str, db_port: int, root: Path) -> None:
    """Un port par client : « base ouverte » se lit sur lui."""
    taken = next((c.client for c in all_configs(root) if c.slug != slug and c.db_port == db_port), "") if db_port else ""
    if taken:
        raise ConfigError(f"Base de données : le port {db_port} est déjà celui de {taken}. Un port par client.")


def usual_db_name(slug: str) -> str:
    """Nom de base à proposer au premier clic, d'après l'identifiant du client : à vérifier par qui le valide."""
    return DB_NAME_HABIT.format(client=slug)


def db_ports(root: Path = PROJECT_ROOT) -> list[int]:
    """Ports des tunnels de base de tous les clients qui en ont un, dans l'ordre."""
    return sorted({c.db_port for c in all_configs(root) if c.db_port})


def free_db_port(root: Path = PROJECT_ROOT, listening=lambda port: False) -> int:
    """Port à proposer pour le tunnel d'un client qui n'en a pas : le premier que n'a aucun autre client et où rien ne répond
    déjà (listening) : « base ouverte » se lit sur lui, un port occupé la dirait ouverte sans tunnel."""
    taken = {c.db_port for c in all_configs(root)}
    return next(port for port in range(DB_FIRST_PORT, 65536) if port not in taken and not listening(port))


def set_database(slug: str, db_name: str, db_port, root: Path = PROJECT_ROOT) -> ClientConfig:
    """Base du client et port local de son tunnel, saisis au premier clic sur « Ouvrir la base ». Seul son yaml change."""
    config = load(slug, root)
    if config is None:
        raise ConfigError(f"Client inconnu : {slug}")
    db_name, db_port = db_name.strip(), _port(db_port)
    if not db_name:
        raise ConfigError("Base de données : indique le nom de la base du client.")
    check_database_form(db_name, db_port)
    _check_database_port(slug, db_port, root)
    config = replace(config, db_name=db_name, db_port=db_port)
    _write(clients_dir(root) / f"{slug}.yaml", config)
    return config


def set_orchestrator(config: ClientConfig, keys: list[str], software: str, root: Path = PROJECT_ROOT) -> None:
    """Clés orchestrator trouvées dans le catalogue des DAGs (et son logiciel) pour un client qui n'en avait pas. Seul son
    yaml change, comme pour l'archivage : ni requêtes ni contrôles de save()."""
    _write(clients_dir(root) / f"{config.slug}.yaml", replace(config, orchestrator=keys, software=software))


def retire(slug: str, root: Path = PROJECT_ROOT) -> Path:
    """Retire un client du suivi : son yaml part dans config/clients/retires/ et sa fiche dans data/deploiements/retires/.
    L'un des deux peut manquer : une fiche sans configuration se retire aussi. Rien n'est supprimé ; caches et contenu
    restent dans data/notion/<slug>/. Renvoie le fichier mis de côté, le yaml s'il y en a un."""
    path, fiche = clients_dir(root) / f"{slug}.yaml", deployments_dir(root) / f"{slug}.md"
    if not (path.is_file() or fiche.is_file()):
        raise ConfigError(f"Client inconnu : {slug}")
    stamp, moved = f"{datetime.now():%Y%m%d-%H%M%S}", path
    for file in (fiche, path):  # la fiche aussi : sinon le client resterait affiché (menu, accueil, notifications) sans plus être synchronisé
        if file.is_file():
            (file.parent / "retires").mkdir(exist_ok=True)
            moved = file.rename(file.parent / "retires" / f"{slug}-{stamp}{file.suffix}")
    return moved
