"""Plaquettes de prévention (brochures) d'un client, injectées dans un de ses environnements Padoa depuis sa fiche.

Même chose que `scripts/inject_brochures.py` de l'orchestrator, sans constantes à remplir : un CSV (`file_name,title,date,owner`,
les deux premières colonnes obligatoires) et un fichier par ligne ; chaque plaquette dont le titre n'est pas déjà sur le
Portal de l'environnement y est envoyée.

- La route du Portal, le nom de son cookie et ses en-têtes ne sont pas écrits ici (ce dépôt est public) : ils sont lus,
  sans l'exécuter, dans ce script du clone local de l'orchestrator (portal_api).

- Les fichiers sont glissés sur la fiche (le CSV et ses fichiers, un dossier, ou un zip ; gardés dans
  <données>/plaquettes/<client>/, hors git) ou viennent d'un dossier déjà présent sur la machine de Jarvis (lu sur place,
  jamais copié ni modifié).
- Le token du Portal est donné à chaque injection : il ne sert qu'aux requêtes de cette injection, n'est ni écrit, ni
  journalisé, ni repris dans le compte rendu.
- Jarvis ne lit pas le contenu des plaquettes : il les transmet.
"""

import ast
import csv
import io
import json
import os
import re
import shutil
import threading
import unicodedata
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path

import httpx

from jarvis.config import data_dir
from jarvis.safe_write import write_json

SCRIPT = Path("scripts") / "inject_brochures.py"  # dans le clone de l'orchestrator : la référence de la route et des en-têtes
TOKEN_MARK = "\0jeton\0"  # place du jeton dans la valeur du cookie lue dans le script
ENVS = ("snap", "snap-recette", "integration")  # la prod s'y ajoute seulement si le réglage PROD_SETTING vaut « oui »
PROD, PROD_SETTING = "prod", "JARVIS_PLAQUETTES_PROD"
MIME_TYPES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "pdf": "application/pdf"}
META = ("title", "owner", "date")  # colonnes du CSV envoyées avec le fichier (le titre toujours, les autres si elles sont remplies)
REQUIRED = ("file_name", "title")
EXTENSION = re.compile(r"\.([A-Za-z]{3,4})$")
COOKIE_NAME = re.compile(r"[A-Za-z0-9_.\-]+")  # nom de cookie saisi : rien qui puisse casser l'en-tête
TIMEOUT = 120  # s, par requête : une plaquette peut peser plusieurs Mo
MAX_FILES, MAX_BYTES = 500, 500 * 1024 * 1024  # zip déposé : nombre de fichiers et taille une fois décompressé
SOURCE, FILES, LAST = "source.json", "fichiers", "derniere-injection.json"
_busy, _busy_guard = set(), threading.Lock()  # clients dont une injection tourne : une seule à la fois par client


class BrochureError(Exception):
    """Dépôt refusé ou injection impossible : le message dit quoi corriger."""


@dataclass(frozen=True)
class Brochure:
    """Une ligne du CSV : le nom de fichier tel qu'il sera envoyé, ses informations, et le fichier s'il est là."""
    file_name: str
    title: str
    meta: dict[str, str]
    mimetype: str
    path: Path | None = None


@dataclass
class Source:
    """Ce qui a été déposé pour un client : d'où ça vient, et ce que le CSV et les fichiers donnent une fois rapprochés."""
    kind: str  # « zip », « fichiers » (glissés en vrac) ou « dossier » (de la machine de Jarvis)
    label: str  # nom du zip, nombre de fichiers, ou chemin du dossier
    folder: Path
    at: str = ""
    brochures: list[Brochure] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)  # fichiers présents mais absents du CSV
    problem: str = ""  # CSV absent, en double ou illisible : rien à injecter

    @property
    def ready(self) -> list[Brochure]:
        return [b for b in self.brochures if b.path]

    @property
    def missing(self) -> list[Brochure]:
        return [b for b in self.brochures if not b.path]


@dataclass
class Report:
    """Compte rendu d'une injection. Jamais le token."""
    url: str
    sent: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)  # titre déjà sur le Portal : pas renvoyé
    missing: list[str] = field(default_factory=list)  # ligne du CSV sans fichier
    failed: list[tuple[str, str]] = field(default_factory=list)  # (titre, raison)
    problem: str = ""  # le Portal n'a pas répondu ou a refusé : rien n'a été envoyé
    env: str = ""
    at: str = ""
    client: str = ""  # nom du client dans l'adresse : repris par défaut à l'injection suivante, comme l'environnement et le cookie
    cookie: str = ""  # nom du cookie (pas sa valeur)

    @property
    def ok(self) -> bool:
        return not self.problem and not self.failed


def normalized(name: str) -> str:
    """Nom de fichier envoyé : minuscules, accents décomposés, apostrophes en tirets bas (comme le script)."""
    return unicodedata.normalize("NFKD", name.strip().lower()).replace("'", "_")


def _key(name: str) -> str:
    """Pour rapprocher deux noms : normalized, sans les accents, et l'apostrophe courbe comme la droite."""
    return "".join(c for c in normalized(name).replace("’", "_") if not unicodedata.combining(c))


def _zip_name(info: zipfile.ZipInfo) -> str:
    """Nom d'un fichier du zip. macOS l'écrit en UTF-8 sans poser le drapeau qui le dit : zipfile le lit alors en cp437."""
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("utf-8")
    except UnicodeError:
        return info.filename  # vraiment en cp437 (zip fait sous Windows)


def envs() -> tuple[str, ...]:
    """Environnements proposés ; la prod seulement si le réglage l'autorise."""
    return ENVS + ((PROD,) if os.getenv(PROD_SETTING, "").strip().lower() == "oui" else ())


@dataclass(frozen=True)
class PortalApi:
    """Ce que le script de l'orchestrator dit du Portal : où envoyer, et avec quels en-têtes."""
    route: str
    fixed: dict[str, str]  # en-têtes constants
    env_header: str  # en-tête qui porte l'environnement
    token_header: str  # en-tête qui porte le jeton
    token_value: str  # sa valeur, TOKEN_MARK à la place du jeton

    @property
    def cookie_name(self) -> str:
        return self.token_value.split("=", 1)[0]

    def with_cookie(self, name: str) -> "PortalApi":
        """Le même Portal, avec un autre nom de cookie (il dépend de l'application à laquelle on est connecté). Un en-tête
        constant qui nommait l'application de l'ancien cookie (« app » pour « app_suffixe ») suit le nouveau nom."""
        name, old = name.strip(), self.cookie_name
        if not name or name == old:
            return self
        if not COOKIE_NAME.fullmatch(name):
            raise BrochureError("Nom du cookie : lettres, chiffres, tirets, points et tirets bas seulement.")
        fixed = dict(self.fixed)
        for header, value in self.fixed.items():
            suffix = old[len(value):]
            if value and old.startswith(value + "_") and name.endswith(suffix) and len(name) > len(suffix):
                fixed[header] = name[:-len(suffix)]
        return replace(self, fixed=fixed, token_value=name + self.token_value[len(old):])

    def headers(self, env: str, token: str) -> dict[str, str]:
        before = self.token_value.split(TOKEN_MARK, 1)[0]
        token = ("20" if before.endswith("%") else "") + bare_token(token)  # le script attend ce qui suit « % » : « 20 » puis le jeton
        return {**self.fixed, self.env_header: "snap" if env == "snap-recette" else env,  # snap-recette partage l'environnement de snap
                self.token_header: self.token_value.replace(TOKEN_MARK, token)}


def portal_api(orchestrator_dir: Path) -> PortalApi:
    """Route et en-têtes du Portal, lus dans le script d'injection du clone local de l'orchestrator (analysé, jamais
    exécuté) : constantes BASE_ROUTE et HEADERS. Script absent ou de forme inattendue : le message dit quoi faire."""
    path = Path(orchestrator_dir) / SCRIPT
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError):
        raise BrochureError(f"Script d'injection introuvable ou illisible ({path}) : il dit à Jarvis où envoyer les plaquettes. "
                            "Mets à jour le clone de l'orchestrator ou vérifie ORCHESTRATOR_DIR.") from None
    values = {target.id: node.value for node in tree.body if isinstance(node, ast.Assign)
              for target in node.targets if isinstance(target, ast.Name)}
    route, headers = values.get("BASE_ROUTE"), values.get("HEADERS")
    fixed, env_header, token_header, token_value = {}, "", "", ""
    for key, value in zip(headers.keys, headers.values) if isinstance(headers, ast.Dict) else ():
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            continue
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            fixed[key.value] = value.value
        elif isinstance(value, ast.Name) and value.id == "ENVIRONMENT":
            env_header = key.value
        elif isinstance(value, ast.JoinedStr):
            parts = [p.value if isinstance(p, ast.Constant) else TOKEN_MARK if _is_name(p, "TOKEN") else None for p in value.values]
            if None not in parts and parts.count(TOKEN_MARK) == 1:
                token_header, token_value = key.value, "".join(parts)
    if not (isinstance(route, ast.Constant) and isinstance(route.value, str) and route.value and env_header and token_header):
        raise BrochureError(f"Le script d'injection de l'orchestrator ({path}) n'a plus la forme attendue (BASE_ROUTE, HEADERS) : "
                            "Jarvis ne sait plus où envoyer les plaquettes.")
    return PortalApi(route.value.strip("/"), fixed, env_header, token_header, token_value)


def _is_name(part: ast.AST, name: str) -> bool:
    return isinstance(part, ast.FormattedValue) and isinstance(part.value, ast.Name) and part.value.id == name


def portal_url(client: str, env: str, route: str) -> str:
    host = f"{client}.padoa.fr" if env == PROD else f"{env}-{client}.aodap-staging.fr"
    return f"https://{host}/{route}"


def store(slug: str) -> Path:
    return data_dir() / "plaquettes" / slug


# ---- Dépôt -----------------------------------------------------------------------------------------------------------

def _base(name: str) -> str:
    """Nom de fichier seul : le chemin (d'un zip, d'un dossier glissé) ne compte pas."""
    return Path(name.replace("\\", "/")).name


def _wanted(named: list[tuple[str, int, object]], where: str) -> dict[str, tuple[int, object]]:
    """Ce qu'on garde d'un dépôt, par nom de fichier : CSV, PDF et images ; ni fichiers cachés, ni le reste. Deux fichiers
    de même nom (casse et accents ignorés) : refusé, on ne saurait pas lequel envoyer."""
    kept: dict[str, tuple[int, object]] = {}
    for name, size, content in named:
        base = _base(name)
        if base.startswith(".") or "__MACOSX/" in name or base.rsplit(".", 1)[-1].lower() not in (*MIME_TYPES, "csv"):
            continue
        if _key(base) in {_key(n) for n in kept}:
            raise BrochureError(f"{where} contient deux fichiers nommés « {base} » (casse et accents ignorés) : n'en garde qu'un.")
        kept[base] = (size, content)
    return kept


def _replace(slug: str, kind: str, label: str, kept: dict[str, tuple[int, object]], copy, onto_current: bool = False) -> None:
    """Écrit un dépôt à côté, puis le met à la place de l'ancien : un dépôt refusé ou interrompu laisse intact ce qui était
    là. `copy(contenu, destination)` écrit un fichier ; onto_current : les fichiers s'ajoutent à ceux déjà déposés."""
    current, fresh = store(slug) / FILES, store(slug).with_name(f".{slug}.depot")
    already = [p for p in current.iterdir() if p.is_file()] if onto_current else []
    if len(kept) + len(already) > MAX_FILES or sum(size for size, _ in kept.values()) + sum(p.stat().st_size for p in already) > MAX_BYTES:
        raise BrochureError(f"Dépôt trop gros : {MAX_FILES} fichiers et {MAX_BYTES // 1024 ** 2} Mo au plus.")
    shutil.rmtree(fresh, ignore_errors=True)
    try:
        (fresh / FILES).mkdir(parents=True)
        for old in already:
            if _key(old.name) not in {_key(n) for n in kept}:  # un fichier redéposé remplace l'ancien
                shutil.copy2(old, fresh / FILES / old.name)
        for base, (_, content) in kept.items():
            copy(content, fresh / FILES / base)
        write_json(fresh / SOURCE, {"kind": kind, "label": label, "at": datetime.now().isoformat(timespec="minutes")})
        if (store(slug) / LAST).is_file():  # la dernière injection reste : ses choix servent de valeurs par défaut
            shutil.copy2(store(slug) / LAST, fresh / LAST)
        forget(slug)
        fresh.rename(store(slug))
    except OSError as e:  # disque plein, nom trop long…
        raise BrochureError(f"Le dépôt n'a pas pu être enregistré ({type(e).__name__}).") from None
    finally:
        shutil.rmtree(fresh, ignore_errors=True)


def _write(content, destination: Path) -> None:
    with open(destination, "wb") as out:
        shutil.copyfileobj(content, out)


def save_zip(slug: str, name: str, archive) -> None:
    """Remplace ce qui était déposé pour ce client par le contenu du zip (octets ou fichier ouvert) : son CSV et ses
    fichiers, à plat."""
    try:
        with zipfile.ZipFile(io.BytesIO(archive) if isinstance(archive, bytes) else archive) as z:
            kept = _wanted([(_zip_name(info), info.file_size, info) for info in z.infolist() if not info.is_dir()], "Le zip")
            if not any(n.lower().endswith(".csv") for n in kept):
                raise BrochureError("Le zip ne contient pas de fichier CSV.")

            def extract(info, destination: Path) -> None:
                with z.open(info) as content:
                    _write(content, destination)
            _replace(slug, "zip", _base(name or "plaquettes.zip"), kept, extract)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError):  # abîmé, protégé par mot de passe, compression inconnue
        raise BrochureError("Ce fichier n'est pas un zip lisible (abîmé ou protégé par un mot de passe).") from None


def save_files(slug: str, files: list[tuple[str, int, object]]) -> None:
    """Fichiers glissés sur la fiche, (nom, taille, fichier ouvert) : un zip seul est ouvert ; un CSV et ses fichiers
    remplacent ce qui était déposé ; des fichiers sans CSV complètent le dépôt existant (le PDF qui manquait)."""
    zips = [f for f in files if _base(f[0]).lower().endswith(".zip")]
    if zips and len(files) > 1:
        raise BrochureError("Dépose soit un zip seul, soit le CSV et ses fichiers.")
    if zips:
        return save_zip(slug, zips[0][0], zips[0][2])
    kept = _wanted(files, "Le dépôt")
    if not kept:
        raise BrochureError("Rien à garder dans ce dépôt : il faut un CSV et des fichiers PDF (ou des images), ou un zip qui les contient.")
    if any(n.lower().endswith(".csv") for n in kept):
        return _replace(slug, "fichiers", f"{len(kept)} fichiers", kept, _write)
    current = source(slug)
    if not current or current.kind == "dossier":
        raise BrochureError("Il manque le fichier CSV : dépose-le avec ses fichiers.")
    _replace(slug, current.kind, current.label, kept, _write, onto_current=True)


def use_folder(slug: str, folder: str) -> None:
    """Retient un dossier de la machine de Jarvis comme source : il est lu sur place à chaque fois, jamais copié."""
    try:
        path = Path(folder.strip()).expanduser()
    except RuntimeError:  # « ~nom » d'un utilisateur inconnu
        path = Path()
    if not folder.strip() or not path.is_absolute() or not path.is_dir():
        raise BrochureError(f"Dossier introuvable sur la machine de Jarvis : {folder.strip() or '(vide)'}. Donne son chemin complet.")
    if problem := _unreadable(path):
        raise BrochureError(problem)
    shutil.rmtree(store(slug) / FILES, ignore_errors=True)  # la dernière injection, elle, reste (comme dans _replace)
    write_json(store(slug) / SOURCE, {"kind": "dossier", "label": str(path), "at": datetime.now().isoformat(timespec="minutes")})


def _unreadable(folder: Path) -> str:
    """Pourquoi ce dossier ne peut pas être lu (droits) ; "" s'il peut l'être."""
    try:
        next(folder.iterdir(), None)
    except OSError as e:
        return f"Dossier illisible ({type(e).__name__}) : {folder}. Vérifie ses droits sur la machine de Jarvis."
    return ""


def forget(slug: str) -> None:
    """Oublie ce qui était déposé pour ce client (un dossier de la machine, lui, n'est pas touché)."""
    shutil.rmtree(store(slug), ignore_errors=True)


def source(slug: str) -> Source | None:
    """Ce qui est déposé pour ce client, relu et rapproché ; None si rien."""
    try:
        kept = json.loads((store(slug) / SOURCE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    folder = Path(kept.get("label", "")) if kept.get("kind") == "dossier" else store(slug) / FILES
    found = Source(kept.get("kind", ""), kept.get("label", ""), folder, kept.get("at", ""))
    if not folder.is_dir():
        found.problem = f"Dossier introuvable : {folder}."
        return found
    if problem := _unreadable(folder):
        found.problem = problem
        return found
    entries = [p for p in sorted(folder.iterdir()) if p.is_file() and not p.is_symlink() and not p.name.startswith(".")]  # jamais un lien vers ailleurs
    present = {_key(p.name): p for p in entries}
    if len(present) < len(entries):
        twins = sorted(p.name for p in entries if present[_key(p.name)] != p)
        found.problem = f"Des fichiers portent le même nom, casse et accents ignorés ({', '.join(twins[:5])}) : n'en garde qu'un de chaque."
        return found
    sheets = [p for name, p in present.items() if name.endswith(".csv")]
    if len(sheets) != 1:
        found.problem = "Aucun fichier CSV." if not sheets else f"{len(sheets)} fichiers CSV : n'en garde qu'un."
        return found
    try:
        found.brochures = _brochures(sheets[0], present)
    except BrochureError as e:
        found.problem = str(e)
        return found
    listed = {_key(b.file_name) for b in found.brochures}
    found.extra = [p.name for name, p in present.items() if name not in listed and p not in sheets]
    return found


def _brochures(sheet: Path, present: dict[str, Path]) -> list[Brochure]:
    try:
        text = sheet.read_text(encoding="utf-8-sig")
        header = text.split("\n", 1)[0]
        rows = list(csv.DictReader(io.StringIO(text), delimiter=";" if header.count(";") > header.count(",") else ","))  # export d'Excel
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise BrochureError(f"CSV illisible ({type(e).__name__}) : attendu en UTF-8, séparé par des virgules.") from None
    if not rows or any(column not in rows[0] for column in REQUIRED):
        raise BrochureError(f"CSV sans ligne ou sans colonne {' ou '.join(REQUIRED)} (colonnes attendues : file_name,title,date,owner).")
    brochures = []
    for row in rows:
        name, title = (row.get("file_name") or "").strip(), (row.get("title") or "").strip()
        if not name or not title:
            continue
        extension = (EXTENSION.search(name) or [None, ""])[1].lower()
        if extension not in MIME_TYPES:  # nom sans extension connue : c'est un PDF
            name, extension = name + ".pdf", "pdf"
        name = normalized(name)
        meta = {k: (row.get(k) or "").strip() for k in META if (row.get(k) or "").strip()}
        brochures.append(Brochure(name, title, meta, MIME_TYPES[extension], present.get(_key(name))))
    return brochures


# ---- Injection -------------------------------------------------------------------------------------------------------

def bare_token(pasted: str) -> str:
    """Le jeton seul, quoi qu'on ait collé : lui-même, la valeur entière du cookie (« Bearer%20… »), le cookie avec son
    nom, ou ce qui suit « Bearer% » (consigne du script)."""
    pasted = pasted.strip().strip("\"'")
    jwt = re.search(r"eyJ[\w.\-]+", pasted)  # un jeton JWT commence par eyJ : on ignore ce qui est collé autour
    return jwt.group(0) if jwt else re.sub(r"^(\w+=)?(Bearer(%20|%| )+|20)", "", pasted)


@contextmanager
def injecting(slug: str):
    """Une seule injection à la fois par client : une seconde, lancée pendant que la première tourne (double clic, autre
    onglet, relance après une coupure), relirait le Portal trop tôt et renverrait les mêmes plaquettes."""
    with _busy_guard:
        if slug in _busy:
            raise BrochureError("Une injection tourne déjà pour ce client : attends son compte rendu (il s'affichera ici), puis recharge.")
        _busy.add(slug)
    try:
        yield
    finally:
        with _busy_guard:
            _busy.discard(slug)


def keep_report(slug: str, report: Report) -> None:
    """Garde le compte rendu de la dernière injection (jamais le token) : il reste lisible si la page a perdu la réponse."""
    if (store(slug) / SOURCE).is_file():  # dépôt oublié entre-temps : rien à garder
        write_json(store(slug) / LAST, asdict(report))


def last_report(slug: str) -> Report | None:
    try:
        kept = json.loads((store(slug) / LAST).read_text(encoding="utf-8"))
        return Report(**{**kept, "failed": [tuple(pair) for pair in kept.get("failed", [])]})
    except (OSError, ValueError, TypeError):
        return None


def inject(found: Source, api: PortalApi, client: str, env: str, token: str, transport: httpx.BaseTransport | None = None) -> Report:
    """Envoie au Portal de l'environnement les plaquettes prêtes dont le titre n'y est pas encore. Le Portal est d'abord
    interrogé : s'il refuse (token d'un compte sans droit : 403), rien n'est envoyé."""
    report = Report(portal_url(client, env, api.route), missing=[b.title for b in found.missing], env=env,
                    at=datetime.now().isoformat(timespec="minutes"), client=client, cookie=api.cookie_name)
    headers = api.headers(env, token)
    try:
        # Pas de redirection suivie : le cookie ne doit jamais partir vers un autre hôte que celui visé.
        with httpx.Client(timeout=TIMEOUT, headers=headers, transport=transport, follow_redirects=False) as http:
            listing = http.get(report.url)
            if listing.status_code != 200:
                report.problem = _refusal(listing)
                return report
            online = {a.get("title") for a in listing.json().get("attachments") or []}
            for brochure in found.ready:
                if brochure.title in online:
                    report.already.append(brochure.title)
                    continue
                answer = http.post(report.url, data={"meta": json.dumps(brochure.meta)},
                                   files={"file": (brochure.file_name, brochure.path.read_bytes(), brochure.mimetype)})
                if answer.status_code == 200:
                    report.sent.append(brochure.title)
                    online.add(brochure.title)  # un titre en double dans le CSV ne part qu'une fois
                else:
                    report.failed.append((brochure.title, _refusal(answer)))
    except (httpx.HTTPError, OSError, ValueError, AttributeError, TypeError) as e:  # réseau, fichier disparu, réponse inattendue du Portal
        report.problem = f"Injection interrompue ({type(e).__name__}) : {len(report.sent)} plaquette(s) déjà envoyée(s), relance pour le reste."
    return report


def _refusal(response: httpx.Response) -> str:
    """Refus du Portal, en clair ; le 403 est le piège connu (compte du token sans droit sur cette route)."""
    detail = " ".join(response.text.split())[:200]
    if response.status_code == 403:
        return f"403 : le compte de ce token n'a pas le droit d'utiliser cette route du Portal ({detail or 'sans détail'})."
    if response.status_code == 401:
        return "401 : token refusé ou expiré, reprends-en un dans le Portal."
    return f"{response.status_code} : {detail or 'réponse vide'}"
