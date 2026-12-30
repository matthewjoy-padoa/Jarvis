"""Texte Markdown écrit par un agent (compte rendu, questions) mis en forme dans les pages.

CommonMark sans HTML brut : une balise écrite par l'agent est affichée telle quelle, jamais interprétée, et les liens
« javascript: » sont refusés par markdown-it. Un bloc ```diff est montré comme sur GitHub (code_diff). Les retours à la ligne simples sont gardés, comme dans le texte de l'agent.
"""

from functools import lru_cache

from markdown_it import MarkdownIt
from markdown_it.renderer import RendererHTML
from markupsafe import Markup

from jarvis import code_diff

_md = MarkdownIt("commonmark", {"html": False, "breaks": True}).enable("table")


def _fence(self, tokens, idx, options, env) -> str:
    token = tokens[idx]
    shown = code_diff.html(code_diff.parse(token.content)) if token.info.strip().lower() in ("diff", "patch") else ""
    return str(shown) or RendererHTML.fence(self, tokens, idx, options, env)


_md.add_render_rule("fence", _fence)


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
