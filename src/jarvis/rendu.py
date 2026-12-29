"""Ce que les gabarits et les messages mettent en forme de la même façon : les nombres (compte), et le texte Markdown écrit
par un agent (compte rendu, questions).

CommonMark sans HTML brut : une balise écrite par l'agent est affichée telle quelle, jamais interprétée, et les liens
« javascript: » sont refusés par markdown-it. Les retours à la ligne simples sont gardés, comme dans le texte de l'agent.
"""

from functools import lru_cache

from markdown_it import MarkdownIt
from markupsafe import Markup

_md = MarkdownIt("commonmark", {"html": False, "breaks": True}).enable("table")


def compte(n: int, one: str, many: str = "") -> str:
    """« 1 retour ouvert », « 3 retours ouverts » (0 : singulier). many : le pluriel, quand un « s » à chaque mot ne suffit pas
    (« points de vigilance ») ; un sigle (KO) n'en prend jamais."""
    plural = many or " ".join(w if w[-1] in "sxz" or w.isupper() else f"{w}s" for w in one.split())
    return f"{n} {plural if n > 1 else one}"


@lru_cache(maxsize=256)  # un compte rendu ne change plus une fois écrit : rendu une fois
def _render(text: str) -> str:
    return _md.render(text)


def md(text: str | None) -> Markup:
    """Bloc : paragraphes, listes, code, tableaux."""
    return Markup(_render(text or ""))


def md_inline(text: str | None) -> Markup:
    """Une ligne (titre d'une question) : gras, code, liens, sans paragraphe autour."""
    return Markup(_md.renderInline(text or ""))
