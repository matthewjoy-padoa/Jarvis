"""Masquage d'un log (ou d'un rapport tiré d'un log) avant qu'un agent le lise.

Le principe est une liste blanche : ne passent que les mots connus pour être du code ou du texte fixe, c'est-à-dire ceux du
dépôt de l'orchestrator (identifiants, texte des messages) et un petit vocabulaire technique. Tout le reste est une donnée
jusqu'à preuve du contraire et devient une étiquette qui n'en garde que la forme : « ⟨texte#3·9⟩ » (la troisième valeur
masquée du document, 9 caractères). Une même valeur a toujours la même étiquette dans un document : on voit qu'un
identifiant revient deux fois sans le lire.

Ce n'est pas une anonymisation par détection (chercher des noms, des dates) : une donnée que le script ne reconnaît pas
est masquée, pas laissée. Rien n'est appris d'un vrai log : le vocabulaire vient du code seul.

Limite connue, voulue : un mot d'une donnée qui est aussi un mot du code (« visite », « firm ») passe. Les libellés des
fichiers de mapping ne passent qu'entiers et entre guillemets, jamais mot à mot.
"""
from __future__ import annotations

import ast
import builtins
import hashlib
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

# Mots techniques qui ne viennent pas du dépôt : texte des erreurs de Python, d'Airflow, de pandas, de HTTP, de SQL.
BASE = frozenset("""
a an and are as at be been but by can cannot could did do does done for from had has have if in into is it its may might
must no none not null of on or out over should so than that the then there this to too under up was were when where which
while with within without would yes
abort aborted after all already argument arguments array attempt attribute bad base before bool boolean bytes call called
cannot cause caused check class closed code column columns command connection constraint content convert converted could
count create created current data database dataframe date datetime default delete deleted detail dict directory done dtype
duplicate during empty end entry error errors exception execute executed exit exited expected external failed failure
false file files finished first float for format found frame function got host http https id index info input insert int
integer invalid json key keys killed last length level line list literal loaded local log logs marking max memory message
method min missing mode module most name nan new next non not number object of ok only open operation out output page
parse path port process queue raise range read reason received recent record records relation request required response
result retry return returned row rows run running schema select server set shape signal size skipped started state status
step stop str string success table task tasks time timed timeout traceback true try tuple type unable unexpected unique
unknown up update updated upstream url user value values version violates warning with worker write
aucun aucune au aux avec ce ces dans de des du en erreur est et il la le les ligne lignes ne non ou par pas pour que qui
sans sont sur un une valeur valeurs
airflow dag dagrun executor operator pandas psycopg python requests scheduler sqlalchemy taskinstance xcom
debug critical fatal trace get post put patch
above accessor ambiguous another applying backend bad being body both bulk caveats checked cleaning closing conflict copy
dbname denied defined direct documentation doesn don dsn duplicated element elements following forbidden full gateway
handling instead internal isn label many mean mustn occurred original permission pool prefix retrieving returned s see sent
slice such sslmode t trying unauthorized using utc verify
api apikey authorization basic bearer passwd password pwd secret sslcert sslkey sslrootcert token
opt dags repo integration orchestrator home lib site packages local cookie mdp pgpassword
""".split()) | frozenset(name.casefold() for name in dir(builtins))

# Séparateurs qui tiennent ensemble les chiffres d'un même nombre : espaces (insécables et fines compris), point, deux-points,
# barre, tirets. Une virgule seule aussi (« 12,5 »), mais pas « , » suivie d'une espace : « (1204, 12) » reste deux nombres.
SEPARATORS = " \t\u00a0\u2009\u202f.:/-–,"
TOKEN = re.compile(r"\d+(?:(?:[ \t\u00a0\u2009\u202f.:/\-–]{1,3}|,)\d+)+|\w+|.", re.S)  # suite de chiffres à séparateurs (date, téléphone), mot, ou tout autre caractère
DECIMAL = re.compile(r"\d{1,4}[.,]\d{1,2}")  # le seul nombre à séparateur qui passe : une durée, une taille (« 12.5 »)
# Horodatage en tête de ligne, gardé : « [2026-12-18, 10:42:03 UTC] » (interface d'Airflow), « [2026-12-18T10:42:03.123+0000] »
# (fichier de log) ; le crochet ouvrant manque parfois dans un collage, le fermant jamais : sans lui, une date en début de
# ligne est une donnée (une date de naissance en tête d'une ligne de CSV), et la fraction de seconde ne dépasse pas 6 chiffres.
STAMP = re.compile(r"^\[?\d{4}-\d{2}-\d{2}(?:T|,? )\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?(?: ?UTC|Z|[+-]\d{2}:?\d{2})?\]")
ESCAPED = re.compile(r"\\{1,2}u([0-9a-fA-F]{4})")  # « \u00e9 » : un accent échappé dans un enregistrement JSON, rendu lisible avant le masquage
BREAK = re.compile(r"\\{1,2}[nrt]")  # « \n » écrit en toutes lettres dans un message : un simple séparateur
# Un secret ne passe jamais, même s'il ressemble à un mot du code : ce qui suit ces clés, et les identifiants d'une adresse.
# La clé peut finir un nom composé (client_secret, access_token, PGPASSWORD) et être entre guillemets (« "password": "…" »).
SECRET = re.compile(r"(?i)(?<![^\W_])(password|passwd|pwd|mdp|pgpassword|token|secret|api[_-]?key|authorization|bearer|cookie|sslkey|sslcert|sslrootcert)"
                    r"([\"']?\s*[=:]\s*|\s+)((?:bearer|basic)\s+)?(\"[^\"]*\"|'[^']*'|[^\s,;'\")]+)")
CREDENTIALS = re.compile(r"://[^/\s:@]*:[^@\s]+@")
HIDDEN = "⟨secret⟩"
_HELD = "\ue000"  # place d'un secret pendant le masquage (un caractère qu'aucun log ne porte), remplacé à la fin par HIDDEN
QUOTED = re.compile(r"'((?:[^'\\\n]|\\.){1,300})'|\"((?:[^\"\\\n]|\\.){1,300})\"")
# Un nom de fichier Python (en minuscules, comme un module) : du code. Ses dossiers, eux, passent mot à mot comme le reste :
# « /data/DUPONT_Jean/x.py » ne garde que « x.py ».
PY_FILE = re.compile(r"(?<![\w.\-@])[a-z_][a-z0-9_]{0,100}\.py\b")
MAX_DIGITS = 4  # un nombre plus long peut être un identifiant : masqué (les lignes de code, les codes HTTP, les petits comptes passent)
MAX_LITERAL = 200


@dataclass(frozen=True)
class Vocabulary:
    words: frozenset[str] = frozenset()  # mots qui passent, en minuscules : identifiants du code, texte de ses messages
    literals: frozenset[str] = frozenset()  # chaînes du code : passent entières, entre guillemets
    exact: frozenset[str] = frozenset()  # chaînes du code en forme d'identifiant : passent seules, à la casse près

    def knows(self, word: str) -> bool:
        folded = word.casefold()
        if folded in self.words or folded in BASE or word in self.exact:
            return True
        parts = [p for p in folded.split("_") if p]  # identifiant composé de mots connus : transform_firm_status
        # un seul morceau en chiffres au plus : « step_2 » passe, « id_1_84_03_75 » (un numéro découpé) non
        return (len(parts) > 1 and sum(p.isdigit() for p in parts) <= 1
                and all(p in self.words or p in BASE or p.isdigit() and len(p) <= MAX_DIGITS for p in parts))


@dataclass
class Masker:
    """Masque un document : les étiquettes sont numérotées dans l'ordre d'apparition, une par valeur."""
    vocabulary: Vocabulary
    tags: dict[str, str] = field(default_factory=dict)
    keep_numbers: bool = False  # les nombres passent quelle que soit leur longueur : pour un texte écrit par Jarvis (comptes d'un rapport)

    def _tag(self, value: str) -> str:
        if value not in self.tags:
            digits, letters = sum(c.isdigit() for c in value), sum(c.isalpha() for c in value)
            kind = "nombre" if digits and not letters else "texte" if letters and not digits else "code"
            self.tags[value] = f"⟨{kind}#{len(self.tags) + 1}·{len(value)}⟩"
        return self.tags[value]

    def _plain(self, text: str) -> str:
        out = []
        for token in TOKEN.findall(text):
            if token[0].isdigit() and any(c in SEPARATORS for c in token):  # chiffres à séparateurs : une date, un téléphone, un numéro découpé
                out.append(token if self.keep_numbers or DECIMAL.fullmatch(token) else self._tag(token))
            elif token.isdigit():
                out.append(token if self.keep_numbers or len(token) <= MAX_DIGITS else self._tag(token))
            elif token[0].isalnum() or token[0] == "_":
                out.append(token if self.vocabulary.knows(token) else self._tag(token))
            else:
                out.append(token)
        return "".join(out)

    def _line(self, line: str, top: bool = True) -> str:
        # un demi-caractère (émoji échappé en deux morceaux) ou un caractère de contrôle reste échappé : illisible, mais sûr
        line = ESCAPED.sub(lambda m: c if (c := chr(int(m.group(1), 16))).isprintable() else m.group(0), line)
        line = BREAK.sub(" ↵ ", line)
        line = CREDENTIALS.sub(f"://{_HELD}@", line)
        line = SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}{_HELD}", line)
        stamp = STAMP.match(line) if top else None  # jamais dans une chaîne entre guillemets : là, une date-heure est une donnée
        head, rest = (stamp.group(0), line[stamp.end():]) if stamp else ("", line)
        out, at = [head], 0
        # Les fichiers Python et les chaînes entre guillemets connues du code passent tels quels ; le reste, mot à mot.
        for m in re.finditer(f"{PY_FILE.pattern}|{QUOTED.pattern}", rest):
            out.append(self._plain(rest[at:m.start()]))
            inner = m.group(1) if m.group(1) is not None else m.group(2)
            if inner is None or inner in self.vocabulary.literals:
                out.append(m.group(0))
            else:
                quote = m.group(0)[0]
                out.append(quote + self._line(inner, False) + quote)
            at = m.end()
        out.append(self._plain(rest[at:]))
        return "".join(out)

    def mask(self, text: str) -> str:
        return "\n".join(self._line(line.replace(_HELD, " ")) for line in text.split("\n")).replace(_HELD, HIDDEN)


def mask(text: str, vocabulary: Vocabulary) -> str:
    """Le texte masqué : mêmes lignes, même ponctuation, les données remplacées par des étiquettes."""
    return Masker(vocabulary).mask(text)


def unknown_words(masked: str, vocabulary: Vocabulary, numbers: bool = True) -> list[str]:
    """Contrôle d'un texte masqué : les mots qui ne sont ni du vocabulaire, ni dans une chaîne connue du code, ni une
    étiquette. Vide par construction ; un test s'en sert, et l'écriture d'un fichier masqué le vérifie avant de le rendre.
    numbers : faux pour un texte où les nombres passent (Masker.keep_numbers)."""
    text = re.sub(r"⟨(?:texte|nombre|code)#\d+·\d+⟩|⟨secret⟩", " ", masked)
    left = []
    for line in text.split("\n"):
        line = STAMP.sub(" ", line)
        line = PY_FILE.sub(" ", line)
        line = QUOTED.sub(lambda m: " " if (m.group(1) if m.group(1) is not None else m.group(2)) in vocabulary.literals else m.group(0), line)
        for token in TOKEN.findall(line):  # le même découpage que le masquage, sinon l'un laisse ce que l'autre refuse
            if token.isdigit() or token[0].isdigit() and any(c in SEPARATORS for c in token):
                if numbers and not DECIMAL.fullmatch(token) and (len(token) > MAX_DIGITS or not token.isdigit()):
                    left.append(token)
            elif (token[0].isalnum() or token[0] == "_") and not vocabulary.knows(token):
                left.append(token)
    return left


# --- Vocabulaire tiré du dépôt ------------------------------------------------------------------------------------------

WORD = re.compile(r"[^\W\d]\w*")
# Dossiers dont les chaînes sont des données, pas du texte de message : libellés des clients (mappings), jeux d'essai et
# leurs faux noms de personnes (tests, fixtures…). Leurs chaînes ne passent qu'entières, jamais mot à mot ; leurs identifiants
# (noms de fonctions, de variables) comptent comme ailleurs.
DATA_FOLDERS = ("mappings", "data", "seeds")
# Jeux d'essai : leurs chaînes (faux noms de personnes, fausses adresses) ne passent pas du tout, même entières ; un vrai
# « Jean Dupont » ne doit pas passer parce qu'un test en invente un.
TEST_FOLDERS = ("tests", "test", "fixtures", "fixture", "mocks", "samples")


# Chaîne d'un seul mot en forme d'identifiant (firm_status, sourceId, MAPPING_NAMES) : elle passe telle quelle, à la casse
# près. Un mot ordinaire n'en est pas un : ni à majuscule ou accentué (un prénom), ni tout en minuscules sans tiret bas
# (« lombalgie », valeur d'une énumération) ; celui-là ne passe qu'entre guillemets, comme toute chaîne du code.
KEY_LIKE = re.compile(r"[a-z][a-zA-Z0-9_]*|[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
LOG_CALLS = frozenset("debug info warning warn error exception critical fatal log print".split())  # fonctions dont l'argument est un message
PLACEHOLDER = re.compile(r"\{[^{}]*\}|%[sdrf]")  # une chaîne à trou est un gabarit de message, pas une donnée


def _message_constants(tree: ast.AST) -> set[int]:
    """Les chaînes qui sont du texte de message : morceaux d'une f-string, arguments d'un appel de journalisation, texte
    d'une exception levée. Leurs mots passent ; ceux d'un simple libellé (constante, énumération, valeur métier) non."""
    found: set[int] = set()

    def take(node: ast.AST) -> None:
        found.update(id(n) for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str))

    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            take(node)
        elif isinstance(node, ast.Raise) and node.exc is not None:
            take(node.exc)
        elif isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) else ""
            if name.lower() in LOG_CALLS:
                take(node)
    return found


def _file_vocabulary(source: str, path: str) -> tuple[set[str], set[str], set[str]]:
    """(mots, chaînes) d'un fichier Python : ses identifiants, et ses chaînes. Les mots d'une chaîne ne passent que si
    c'est du texte de message (_message_constants, ou une chaîne à trou), et jamais dans un dossier de données : un libellé
    métier du code (un terme médical, un nom dans un exemple) ne passe qu'entier et entre guillemets."""
    words, literals, exact = set(), set(), set()
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return words, literals, exact
    parts = Path(path).parts
    tests = any(part in TEST_FOLDERS for part in parts)
    data = tests or any(part in DATA_FOLDERS for part in parts)
    messages = set() if data else _message_constants(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            words.add(node.id)
        elif isinstance(node, ast.Attribute):
            words.add(node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            words.add(node.name)
        elif isinstance(node, ast.arg):
            words.add(node.arg)
        elif isinstance(node, ast.keyword) and node.arg:
            words.add(node.arg)
        elif isinstance(node, ast.alias):
            words.update((node.asname or node.name).split("."))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value and len(node.value) <= MAX_LITERAL:
            if not tests:
                literals.add(node.value)
            if not data and (id(node) in messages or PLACEHOLDER.search(node.value)):
                words.update(WORD.findall(node.value))
            elif not data and KEY_LIKE.fullmatch(node.value) and ("_" in node.value or not node.value.islower()):
                exact.add(node.value)  # une chaîne en forme d'identifiant : un nom de colonne, de ressource, de clé
    words.update(part.removesuffix(".py") for part in Path(path).parts)  # noms de dossiers et de modules : ils sont dans les piles d'appels
    return {w.casefold() for w in words}, literals, exact


def _git(repo: Path, *args: str) -> bytes:
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=60, check=False, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return b""


def repo_version(repo: Path) -> str:
    """Version du code lu : le commit, plus une empreinte des modifications non commitées (elles comptent : l'Airflow
    local exécute le clone tel qu'il est)."""
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    dirty = _git(repo, "status", "--porcelain", "--", "*.py")
    return head + ("+" + hashlib.sha1(dirty + _git(repo, "diff", "HEAD", "--", "*.py")).hexdigest()[:10] if dirty else "") if head else ""


def build_vocabulary(repo: Path) -> Vocabulary:
    """Le vocabulaire du dépôt : tous ses fichiers Python suivis par git ou nouveaux (pas ceux que git ignore)."""
    listed = _git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.py")
    words, literals, exact = set(), set(), set()
    for name in filter(None, listed.decode(errors="replace").split("\0")):
        try:
            source = (repo / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        w, l, e = _file_vocabulary(source, name)
        words |= w
        literals |= l
        exact |= e
    return Vocabulary(frozenset(words), frozenset(literals), frozenset(exact))


def vocabulary(repo: Path, cache: Path | None = None) -> Vocabulary:
    """Le vocabulaire du dépôt, gardé dans `cache` tant que le code n'a pas changé (le lire prend quelques secondes)."""
    version = repo_version(repo)
    if cache and version:
        try:
            kept = json.loads(cache.read_text(encoding="ascii"))
            if kept.get("version") == version:
                return Vocabulary(frozenset(kept["words"]), frozenset(kept["literals"]), frozenset(kept["exact"]))
        except (OSError, ValueError, KeyError):
            pass
    found = build_vocabulary(repo)
    if cache and version:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            # ensure_ascii : une chaîne du code peut porter un demi-caractère (« \ud83d ») qu'un fichier UTF-8 refuserait
            cache.write_text(json.dumps({"version": version, "words": sorted(found.words), "literals": sorted(found.literals), "exact": sorted(found.exact)}), encoding="ascii")
        except (OSError, ValueError):
            pass
    return found
