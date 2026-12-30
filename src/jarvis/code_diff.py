"""Un changement de code montré comme sur GitHub : par fichier, les lignes retirées et ajoutées en couleur, leurs numéros à
gauche, et ce qui change dans une ligne plus soutenu.

Trois sources : le texte d'un diff (parse : un commit, ou le bloc ```diff d'un compte rendu d'agent, souvent sans en-tête ni
numéros justes), ce qu'un agent a modifié d'après son journal (sources/review.changes), et ce qu'il demande à modifier (between).
Tout est échappé ici : un diff cite du code, jamais du HTML.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from markupsafe import Markup, escape

ADD, DEL, SAME = "add", "del", "same"
ROWS_MAX = 600  # lignes montrées par fichier ; au-delà, on dit combien il en reste
OPEN_MAX = 250  # un fichier plus long arrive replié
COMPARE_MAX = 250_000  # lignes d'avant × lignes d'après : au-delà, comparer prendrait des secondes ; tout l'ancien, puis tout le nouveau
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")


@dataclass
class Row:
    kind: str
    text: str
    old: int | None = None
    new: int | None = None


@dataclass
class Hunk:
    rows: list[Row] = field(default_factory=list)
    title: str = ""


@dataclass
class FileDiff:
    path: str = ""  # vide : le diff ne nomme pas son fichier
    hunks: list[Hunk] = field(default_factory=list)
    note: str = ""  # nouveau fichier, supprimé, renommé, binaire

    @property
    def rows(self) -> list[Row]:
        return [r for h in self.hunks for r in h.rows]

    def count(self, kind: str) -> int:
        return sum(r.kind == kind for r in self.rows)


def _name(line: str) -> str:
    """Le chemin d'une ligne « --- a/x » ou « +++ b/x », sans son préfixe ni sa date ; "" pour /dev/null."""
    path = line[4:].split("\t")[0].strip().strip('"')
    return "" if path == "/dev/null" else re.sub(r"^[ab]/", "", path)


class _Counter:
    """Numérote les lignes d'un morceau, et sait combien son en-tête en annonce encore."""

    def __init__(self, found: re.Match | None):
        self.old, self.new = (int(found[1]), int(found[3])) if found else (None, None)
        self.old_left, self.new_left = (int(found[2] or 1), int(found[4] or 1)) if found else (0, 0)

    @property
    def expects(self) -> bool:
        return self.old_left > 0 or self.new_left > 0

    def row(self, kind: str, text: str) -> Row:
        made = Row(kind, text, None if kind == ADD else self.old, None if kind == DEL else self.new)
        if kind != ADD:
            self.old, self.old_left = self.old and self.old + 1, self.old_left - 1
        if kind != DEL:
            self.new, self.new_left = self.new and self.new + 1, self.new_left - 1
        return made


def parse(text: str) -> list[FileDiff]:
    """Les fichiers d'un diff unifié. Tolérant : sans en-tête, avec des numéros faux, ou coupé, il montre ce qu'il lit. Ce qui
    n'est pas du diff (le titre d'un commit entre deux) est laissé de côté."""
    lines, files, current, count = text.splitlines(), [], None, _Counter(None)

    def header(i: int) -> bool:
        """Les deux lignes de noms d'un fichier. Dans un morceau, « --- » peut aussi être une ligne retirée qui commence par « -- »."""
        if not (lines[i].startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ ")):
            return False
        return not count.expects or i + 2 < len(lines) and lines[i + 2].startswith("@@")

    i, inside = 0, False
    while i < len(lines):
        line = lines[i]
        if line.startswith("diff --git "):
            current, inside, count = FileDiff(_name(f"+++ {line.rsplit(' b/', 1)[-1]}") if " b/" in line else ""), False, _Counter(None)
            files.append(current)
        elif header(i):
            old, new = _name(line), _name(lines[i + 1])
            if current is None or current.hunks:
                files.append(current := FileDiff())
            current.path, current.note = new or old, current.note or ("supprimé" if old and not new else "nouveau fichier" if new and not old else "")
            inside, count, i = False, _Counter(None), i + 1
        elif line.startswith("@@"):
            if current is None:
                files.append(current := FileDiff())
            found = HUNK.match(line)
            count, inside = _Counter(found), True
            current.hunks.append(Hunk(title=line.strip() if found or line.strip("@ ") else ""))
        elif current is not None and not inside and line.startswith(("new file", "deleted file", "rename from ", "Binary files")):
            current.note = {"n": "nouveau fichier", "d": "supprimé", "B": "fichier binaire"}.get(line[0]) or f"renommé depuis {line.removeprefix('rename from ')}"
        elif line.startswith("\\"):  # « \ No newline at end of file »
            pass
        elif line[:1] in ("+", "-", " ") or not line and inside:
            if current is None or not (inside or current.hunks):
                if not line.strip():
                    i += 1
                    continue
                if current is None:
                    files.append(current := FileDiff())
                current.hunks.append(Hunk())
                inside = True
            if inside:
                current.hunks[-1].rows.append(count.row({"+": ADD, "-": DEL}.get(line[:1], SAME), line[1:]))
        else:
            inside = False
        i += 1
    for f in files:
        for h in f.hunks:
            while h.rows and h.rows[-1].kind == SAME and not h.rows[-1].text:  # la ligne vide qui sépare deux commits
                h.rows.pop()
    return [f for f in files if f.rows or f.note]


def between(path: str, old: str, new: str, note: str = "") -> FileDiff:
    """Le changement d'un extrait à un autre, sans numéros : on ne sait pas où il est dans le fichier."""
    before, after, rows = old.splitlines(), new.splitlines(), []
    small = len(before) * len(after) <= COMPARE_MAX
    for tag, a, b, c, d in difflib.SequenceMatcher(None, before, after).get_opcodes() if small else [("replace", 0, len(before), 0, len(after))]:
        if tag == "equal":
            rows += [Row(SAME, x) for x in before[a:b]]
        else:
            rows += [Row(DEL, x) for x in before[a:b]] + [Row(ADD, x) for x in after[c:d]]
    return FileDiff(path, [Hunk(rows)] if rows else [], note)


def patched(path: str, patch: list[dict]) -> FileDiff:
    """Un « structuredPatch » de Claude Code : les morceaux d'une modification, avec leurs vrais numéros de ligne."""
    hunks = []
    for h in patch:
        title = f"@@ -{h['oldStart']},{h['oldLines']} +{h['newStart']},{h['newLines']} @@"
        count = _Counter(HUNK.match(title))
        hunks.append(Hunk([count.row({"+": ADD, "-": DEL}.get(x[:1], SAME), x[1:]) for x in h["lines"] if not x.startswith("\\")], title))
    return FileDiff(path, hunks)


def merged(diffs: list[FileDiff]) -> list[FileDiff]:
    """Un seul bloc par fichier, dans l'ordre où ils ont été touchés ; ses modifications successives se suivent."""
    found: dict[str, FileDiff] = {}
    for d in diffs:
        kept = found.setdefault(d.path, FileDiff(d.path, note=d.note))
        kept.hunks += d.hunks
    return list(found.values())


def _marked(text: str, other: str, tag: str) -> Markup:
    """Le texte d'une ligne modifiée, avec ce qui diffère de l'autre version mis en avant."""
    start = next((i for i, (a, b) in enumerate(zip(text, other)) if a != b), min(len(text), len(other)))
    end = next((i for i, (a, b) in enumerate(zip(text[start:][::-1], other[start:][::-1])) if a != b), min(len(text), len(other)) - start)
    middle = text[start:len(text) - end]
    if not middle or start + end < len(text) * .3:  # presque tout a changé : rien à mettre en avant
        return escape(text)
    return Markup("{}<mark class='gh-word-{}'>{}</mark>{}").format(text[:start], tag, middle, text[len(text) - end:])


def _cells(rows: list[Row]) -> list[Markup]:
    """Le code de chaque ligne, échappé ; une suite de lignes retirées puis d'autant d'ajoutées est comparée ligne à ligne."""
    done, i = [], 0
    while i < len(rows):
        dels = next((n for n, r in enumerate(rows[i:]) if r.kind != DEL), len(rows) - i)
        adds = next((n for n, r in enumerate(rows[i + dels:]) if r.kind != ADD), len(rows) - i - dels)
        if dels and dels == adds:
            olds, news = rows[i:i + dels], rows[i + dels:i + 2 * dels]
            done += [_marked(a.text, b.text, DEL) for a, b in zip(olds, news)] + [_marked(b.text, a.text, ADD) for a, b in zip(olds, news)]
        else:
            done += [escape(r.text) for r in rows[i:i + max(1, dels + adds)]]
        i += max(1, dels + adds)
    return done


def _table(d: FileDiff) -> Markup:
    out, left = [], ROWS_MAX
    for h in d.hunks:
        if left <= 0:
            break
        if h.title or out:
            out.append(Markup("<tr class='gh-hunk'><td colspan='3'>{}</td></tr>").format(h.title or "…"))
        # Numéros et signes en attributs, écrits par le CSS : comme sur GitHub, copier le code ne les prend pas.
        out += [Markup("<tr class='gh-{0}'><td class='gh-n' data-n='{1}'></td><td class='gh-n' data-n='{2}'></td><td class='gh-code'>{3}</td></tr>").format(
            r.kind, r.old or "", r.new or "", cell) for r, cell in zip(h.rows[:left], _cells(h.rows[:left]))]
        left -= len(h.rows)
    if (more := len(d.rows) - ROWS_MAX) > 0:
        out.append(Markup("<tr class='gh-hunk'><td colspan='3'>… {} lignes de plus</td></tr>").format(more))
    return Markup("").join(out)


def html(files: list[FileDiff]) -> Markup:
    """Ces fichiers, l'un sous l'autre, chacun repliable ("" : rien à montrer)."""
    if not files:
        return Markup("")
    blocks = [Markup("<details class='gh-file'{}><summary><span class='gh-path'>{}</span>{}<span class='gh-stat'><b class='gh-plus'>+{}</b> <b class='gh-minus'>−{}</b></span></summary>"
                     "<div class='gh-scroll'><table class='gh-table' aria-label='{}'><tbody>{}</tbody></table></div></details>").format(
        Markup(" open") if len(f.rows) <= OPEN_MAX else "", f.path or "Modification", Markup("<span class='gh-note'>{}</span>").format(f.note) if f.note else "",
        f.count(ADD), f.count(DEL), f"Changements de {f.path}" if f.path else "Changements", _table(f)) for f in files]
    return Markup("<div class='gh-diff'>{}</div>").format(Markup("").join(blocks))


def summary(files: list[FileDiff]) -> str:
    n = len(files)
    return f"{n} fichier{'s' if n > 1 else ''}, +{sum(f.count(ADD) for f in files)} −{sum(f.count(DEL) for f in files)}"
