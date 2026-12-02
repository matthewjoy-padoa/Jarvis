"""Doublons possibles parmi les retours de recette ouverts d'une fiche : des retours du même type de données dont le titre
et le commentaire du client se ressemblent.

Jarvis propose, rien de plus : aucun retour n'est fusionné, fermé ni modifié, ni dans Notion ni dans la fiche. Le
rapprochement se fait sur les mots, pas sur la ressource (souvent absente des retours) : deux retours qui disent la même
chose avec d'autres mots ne sont pas vus, et deux retours aux mots proches peuvent décrire deux problèmes distincts. C'est
à l'utilisateur de trancher, dans Notion."""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import combinations

from deploy_hub.models import RetourRecette

# Part des mots utiles que deux retours doivent partager (indice de Jaccard : mots communs / mots de l'un ou de l'autre).
# 0,5 : la moitié des mots sont les mêmes. Plus bas, deux retours qui ne partagent que le vocabulaire de leur type de données
# (« visite », « salarié »…) se rejoignent ; plus haut, une simple reformulation suffit à séparer deux vrais doublons.
SIMILARITY_THRESHOLD = 0.5
# Mots utiles que le commentaire du client doit compter pour qu'un retour soit comparé : « Visites KO » ressemblerait à tout.
# Le titre ne suffit pas : c'est la ligne du cahier de recette, que des retours distincts peuvent partager mot pour mot.
MIN_WORDS = 3
COMMENT = ("commentaire_client",)
WORDS_SHOWN = 6  # mots communs affichés par groupe ; les autres n'apprennent plus rien
# Ce qui décrit le problème. L'exemple (noms, dates) et le suivi (analyse, solutions, échanges) diffèrent d'un doublon à
# l'autre et s'allongent avec le temps : ils noieraient la ressemblance.
COMPARED_FIELDS = ("ligne", "commentaire_client")

# Mots vides, sans accents (comparés après _plain). Les lettres seules (l', d', n'…) sont écartées par leur longueur.
STOP_WORDS = frozenset("""
    afin ai ainsi alors apres au aucun aucune aussi autre autres aux avant avec avoir avait avons bien bonjour ca car ce cela
    ces cet cette ceux chaque chez ci comme cordialement dans de depuis des donc dont du elle elles en encore entre est et
    etaient etait etant etc ete etre eux fait faire ici il ils je la le les leur leurs lors lorsque lui mais me meme merci mes
    moi mon ne ni nos notre nous on ont ou par pas pendant peu peut plus pour puis qu quand que quel quelle quelles quels qui
    sa sans se sera serait ses si soit son sont sous sur ta te tes toi ton tous tout toute toutes tres tu un une vers vos
    votre vous
""".split())

_WORD = re.compile(r"[^\W_]+")  # suite de lettres ou de chiffres : l'apostrophe et le trait d'union séparent


@dataclass(frozen=True)
class DuplicateGroup:
    """Retours ouverts qui se ressemblent tous deux à deux : un doublon possible, à vérifier dans Notion."""
    retours: tuple[RetourRecette, ...]  # dans l'ordre de la fiche
    score: float  # plus faible ressemblance entre deux retours du groupe, de SIMILARITY_THRESHOLD à 1
    words: tuple[str, ...]  # mots communs à tous, tels qu'écrits dans le premier retour

    @property
    def percent(self) -> int:
        return round(self.score * 100)

    @property
    def words_text(self) -> str:
        """Mots communs à afficher : les premiers, « … » s'il en reste."""
        return ", ".join(self.words[:WORDS_SHOWN]) + ("…" if len(self.words) > WORDS_SHOWN else "")

    @property
    def data_type(self) -> str:
        return self.retours[0].data_type


def _plain(text: str) -> str:
    """Minuscules sans accents : « Complémentaires » et « complementaires » se comparent."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


def useful_words(retour: RetourRecette, fields: tuple[str, ...] = COMPARED_FIELDS) -> dict[str, str]:
    """Mots utiles d'un retour : forme comparée → mot tel qu'écrit (première apparition), dans l'ordre du texte.
    Écartés : mots vides, lettres seules et nombres (dates, identifiants : du bruit d'un retour à l'autre). La marque du
    pluriel tombe (« visites » et « visite » se rejoignent) ; pas d'autre racinisation, la bibliothèque standard n'en a pas."""
    found: dict[str, str] = {}
    for name in fields:
        for word in _WORD.findall((getattr(retour, name) or "").lower()):
            plain = _plain(word)
            if len(plain) < 2 or plain.isdigit() or plain in STOP_WORDS:
                continue
            found.setdefault(plain[:-1] if len(plain) > 3 and plain[-1] in "sx" else plain, word)
    return found


def _similarity(a: dict[str, str], b: dict[str, str]) -> float:
    """Indice de Jaccard de deux ensembles de mots, de 0 (rien de commun) à 1 (mêmes mots)."""
    small, large = sorted((len(a), len(b)))
    if small < SIMILARITY_THRESHOLD * large:  # trop inégaux pour atteindre le seuil : inutile de compter les mots communs
        return 0.0
    common = len(a.keys() & b.keys())
    return common / (len(a) + len(b) - common)


def possible_duplicates(retours: Iterable[RetourRecette]) -> list[DuplicateGroup]:
    """Groupes de retours ouverts qui se ressemblent, les plus sûrs d'abord (puis les plus gros, puis l'ordre de la fiche).

    Seuls se comparent deux retours du même type de données et, quand les deux le précisent, du même logiciel : c'est ce qui
    garde le calcul léger chez un client qui a quelques centaines de retours ouverts. Un retour terminé, ou dont le
    commentaire du client compte moins de MIN_WORDS mots utiles, n'est jamais rapproché. Un retour rejoint un groupe seulement s'il ressemble
    à chacun de ses membres : pas de chaîne A ≈ B ≈ C où A et C n'ont rien de commun."""
    by_type: dict[str, list[int]] = {}
    items: list[tuple[RetourRecette, dict[str, str], str]] = []  # retour, ses mots utiles, son logiciel (comparable)
    for retour in retours:
        if retour.is_open and len(useful_words(retour, COMMENT)) >= MIN_WORDS:
            words = useful_words(retour)
            by_type.setdefault(_plain(retour.data_type or "").strip(), []).append(len(items))
            items.append((retour, words, _plain(retour.software or "").strip()))

    close: dict[tuple[int, int], float] = {}  # (i, j), i < j → ressemblance, pour les seules paires au-dessus du seuil
    for members in by_type.values():
        for i, j in combinations(members, 2):
            (_, words, software), (_, other_words, other_software) = items[i], items[j]
            if software and other_software and software != other_software:
                continue
            if (score := _similarity(words, other_words)) >= SIMILARITY_THRESHOLD:
                close[i, j] = score

    # Des paires les plus proches aux moins proches : deux groupes fusionnent si tous leurs retours se ressemblent deux à deux.
    group_of = {i: [i] for pair in close for i in pair}
    for i, j in sorted(close, key=lambda pair: (-close[pair], pair)):
        left, right = group_of[i], group_of[j]
        if left is not right and all((min(a, b), max(a, b)) in close for a in left for b in right):
            merged = sorted(left + right)
            group_of.update(dict.fromkeys(merged, merged))

    groups = {id(members): members for members in group_of.values() if len(members) > 1}.values()
    found = []
    for members in sorted(groups, key=lambda m: (-min(close[pair] for pair in combinations(m, 2)), -len(m), m[0])):
        shared = set.intersection(*(set(items[i][1]) for i in members))
        found.append(DuplicateGroup(
            retours=tuple(items[i][0] for i in members),
            score=min(close[pair] for pair in combinations(members, 2)),
            words=tuple(word for key, word in items[members[0]][1].items() if key in shared),
        ))
    return found
