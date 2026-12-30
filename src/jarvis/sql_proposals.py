"""Les requêtes SQL qu'un agent propose dans son compte rendu, à lancer sur la base source du client par la personne, et par elle
seule (main.agent_query) : l'agent les écrit, il ne les lance pas et n'en voit jamais le résultat.
"""
from __future__ import annotations

import re
import textwrap

FENCE = re.compile(r"^[ \t]*```sql[^\n]*\n(?P<sql>.*?)\n?[ \t]*```[ \t]*$", re.I | re.M | re.S)
TITLE_MAX = 140
PROGRAMS = ("psql", "vault", "curl", "wget")  # interdits aux agents : joindre la base, ou Jarvis qui l'interroge pour la personne
RULES = """du SQL PostgreSQL, une seule requête SELECT par bloc ```sql, prête à lancer (remplace les paramètres du dépôt par leur contenu), des totaux seulement (count, avec un nom de colonne parlant), jamais de ligne ni de nom de personne. Avant chaque bloc, une ligne « VÉRIFICATION : <ce qu'elle prouve, et le résultat attendu si tu as raison> ». La personne les lance elle-même : tu ne les lances pas, et tu n'en verras pas le résultat"""
ASK = f"Ne modifie rien. Écris les requêtes (trois au plus) qui prouvent ou écartent ta réponse sur la base source du client : {RULES}. Si aucune n'est utile, dis pourquoi en une phrase."
OFFER = f"- Si une donnée de la base source du client trancherait, propose jusqu'à trois requêtes : {RULES}."


def split(report: str | None) -> tuple[str, list[dict[str, str]]]:
    """(le compte rendu sans ses requêtes, [{"title", "sql"}]) : elles se lancent à part. Le titre : ce que dit la ligne d'avant."""
    text, found, kept, at = report or "", [], [], 0
    for m in FENCE.finditer(text):
        before = text[at:m.start()]
        said = next((x.strip() for x in reversed(before.splitlines()) if x.strip()), "")
        title = re.sub(r"^\W*VÉRIFICATION\W*:\s*", "", said, flags=re.I).strip(" *_`#:-")[:TITLE_MAX]
        found.append({"title": title or f"Requête {len(found) + 1}", "sql": textwrap.dedent(m["sql"]).strip()})
        kept += [before, f"*Requête {len(found)}, à lancer plus bas.*"]
        at = m.end()
    return "".join([*kept, text[at:]]), found
