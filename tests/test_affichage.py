"""Règles d'affichage qu'une retouche des feuilles de style casse sans bruit : contrastes, anneau du clavier, largeur sur
téléphone, touche Échap. Les mesures en pixels se font dans un navigateur ; ici, on vérifie les règles qui les donnent."""
import re

import pytest

from jarvis.config import PROJECT_ROOT

STATIC = PROJECT_ROOT / "src" / "jarvis" / "static"
STYLE, COCKPIT, REPORT = ((STATIC / name).read_text(encoding="utf-8") for name in ("style.css", "cockpit.css", "rapport.css"))


def rule(css: str, selector: str) -> str:
    """Déclarations de la première règle qui porte exactement ce sélecteur (seul ou dans une liste)."""
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", css, flags=re.S)):
        if selector in (s.strip() for s in selectors.split(",")):
            return " ".join(body.split())
    raise AssertionError(f"règle absente : {selector}")


def rgb(color: str) -> tuple[float, ...]:
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def mix(a, share: float, b) -> tuple[float, ...]:
    """color-mix(in srgb, a share, b)."""
    return tuple(x * share + y * (1 - share) for x, y in zip(a, b))


def contrast(a, b) -> float:
    def light(color):
        r, g, b = ((v / 12.92 if v <= .03928 else ((v + .055) / 1.055) ** 2.4) for v in (c / 255 for c in color))
        return .2126 * r + .7152 * g + .0722 * b
    high, low = sorted((light(a), light(b)), reverse=True)
    return (high + .05) / (low + .05)


def theme(css: str, selector: str, start: dict | None = None) -> dict:
    return {**(start or {}), **dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6})", rule(css, selector)))}


LIGHT = theme(STYLE, ":root")
THEMES = {"clair": LIGHT, "nuit": theme(STYLE, ':root[data-theme="dark"]', LIGHT), "noël nuit": theme(STYLE, ':root[data-theme="noel"]', LIGHT),
          "noël clair": theme(STYLE, ':root[data-theme="noel-clair"]', LIGHT)}


@pytest.mark.parametrize("name", ["clair", "noël clair"])
def test_todo_written_as_text_is_readable_on_white(name):
    """L'ambre « à faire » vaut pour une pastille ; en texte (« 1 remarque »), il est assombri, au survol de la ligne aussi."""
    colors = THEMES[name]
    share = int(re.search(r"--todo-text: light-dark\(color-mix\(in srgb, var\(--st-todo\) (\d+)%, var\(--text\)\)", STYLE).group(1)) / 100
    text, surface = mix(rgb(colors["st-todo"]), share, rgb(colors["text"])), rgb(colors["surface"])
    assert contrast(text, surface) >= 4.5 and contrast(text, mix(rgb(colors["accent-soft"]), .4, surface)) >= 4.5
    for selector in (".ck-group-check", ".ck-row-text .ck-grp-note.is-todo"):
        assert "color: var(--todo-text)" in rule(COCKPIT, selector)


@pytest.mark.parametrize("name", THEMES)
def test_the_question_number_is_readable_in_every_theme(name):
    ink = re.search(r"color: (#[0-9a-f]{6})", rule(STYLE, ".agent-question-num")).group(1)
    assert contrast(rgb(ink), rgb(THEMES[name]["st-todo"])) >= 4.5


def test_white_on_the_orange_of_claude_is_readable():
    yes = rule(STYLE, ".cl-ask-actions button.cl-ask-yes")
    assert contrast(rgb(re.search(r"background: (#[0-9a-f]{6})", yes).group(1)), rgb("#ffffff")) >= 4.5
    share = int(re.search(r"color-mix\(in srgb, var\(--claude\) (\d+)%, #000\)", rule(STYLE, ".claude-badge")).group(1)) / 100
    assert contrast(mix(rgb(LIGHT["claude"] if "claude" in LIGHT else "#d97757"), share, rgb("#000000")), rgb("#ffffff")) >= 4.5


def test_the_session_list_of_claude_is_readable():
    colors = dict(re.findall(r"--c-([\w-]+): (#[0-9a-f]{6})", STYLE[STYLE.index(":is(.cl, .claude-panel) {"):][:900]))
    assert all(contrast(rgb(colors["muted"]), rgb(colors[back])) >= 4.5 for back in ("bg", "side", "surface", "bubble"))
    assert "opacity" not in rule(STYLE, ".cl-count")  # une opacité le ferait repasser sous le seuil


def test_the_report_warning_pill_and_dates_are_readable():
    colors = theme(REPORT, ":root")
    assert contrast(rgb(colors["mark"]), rgb(colors["mark-soft"])) >= 4.5 and contrast(rgb(colors["s-done"]), rgb(colors["surface"])) >= 4.5
    share = int(re.search(r"var\(--s-other\) (\d+)%, var\(--fg\)", rule(REPORT, ".pill.t-warn")).group(1)) / 100
    text = mix(rgb(colors["s-other"]), share, rgb(colors["fg"]))
    assert contrast(text, rgb(colors["bg"])) >= 4.5 and contrast(text, rgb(colors["surface"])) >= 4.5


def test_the_keyboard_ring_does_not_depend_on_the_shadow():
    """Beaucoup de boutons écrivent « box-shadow: none » : l'anneau du clavier, dessiné en ombre, disparaissait avec."""
    for selector in ("button:focus-visible", ".segmented a:focus-visible", ".ticket details.agent > summary:focus-visible"):
        assert "outline: var(--ring-line)" in rule(STYLE, selector)
    assert "--ring-line:" in STYLE and "--ring-line:" in (STATIC / "sobre.css").read_text(encoding="utf-8")


def test_the_top_bar_gives_way_before_overflowing():
    """Barre pleine : la recherche se resserre, puis le nom du client s'abrège ; aucune colonne n'impose sa largeur sous 1 980 px."""
    bar = STYLE[STYLE.index("@media (min-width: 1101px) {\n  .topbar"):]
    bar = bar[:bar.index("@media (min-width: 1980px)")]
    assert "grid-template-columns" not in bar and "flex: 0 99999 460px" in bar and ".bar-left { flex: 0 1 auto; min-width: 0; }" in bar
    assert "text-overflow: ellipsis" in rule(STYLE, ".client-chip.strong .client-name") and "min-width: 0" in rule(STYLE, ".client-switch")
    assert "flex-shrink: 1" in rule(COCKPIT, ".ck-bar-side:first-child")


def test_panels_stay_on_the_screen():
    phone = STYLE[STYLE.index("@media (max-width: 700px) { .notif-panel"):].split("\n")[0]
    assert "position: fixed" in phone and "left: 12px; right: 12px; width: auto" in phone  # la cloche n'est pas au bord droit
    script = (STATIC / "filters.js").read_text(encoding="utf-8")
    shift = script[script.index('document.addEventListener("toggle"'):][:700]  # menus « Branche », « Environnement », jalon, filtres
    assert "details[data-ck-menu], details.multi" in shift and "menu.style.translate = `${Math.max(edge - right, 8 - left)}px`" in shift


def test_long_words_do_not_widen_the_page():
    assert "overflow-wrap: break-word" in rule(STYLE, "body")
    assert ".refresh { flex-wrap: wrap; }" in STYLE and "min-width: 0" in rule(STYLE, ".deadline-client-pick select")
    assert ".last-sync, .to-cockpit-fiche button { white-space: normal; }" in STYLE
    assert "max-width: 100%" in rule(COCKPIT, ".dg-facets li")


def test_the_footer_is_read_above_the_claude_button():
    """Le pied de page vient après le bouton dans la page : c'est lui qui laisse la place, pas « main »."""
    assert ".claude-ask ~ .footer { padding-bottom: 104px; }" in STYLE and "main:has(~ .claude-ask)" not in STYLE


def test_the_dots_menu_of_the_bar_is_not_styled_as_a_list_line():
    """« ck-more » nomme le menu « ⋯ » et la ligne « + n autres » : le retrait et le trait ne vont qu'à la ligne."""
    assert "border-top" in rule(COCKPIT, "li.ck-more") and "border-top" not in rule(COCKPIT, ".ck-more")


def test_escape_closes_the_claude_panel_and_puts_out_the_bell():
    """Claude travaille : son champ est désactivé et le focus reste sur la page (« body ») ; Échap ferme quand même le panneau."""
    claude, notify = ((STATIC / name).read_text(encoding="utf-8") for name in ("claude.js", "notify.js"))
    line = next(row for row in claude.splitlines() if 'e.key === "Escape" && !panel.hidden' in row)
    assert "e.target === document.body" in line and ".drawer-open" in line  # pas par-dessus la fenêtre d'un ticket
    escape = notify[notify.index('e.key !== "Escape"'):][:300]
    assert "p.hidden = true" in escape and 'setAttribute("aria-expanded", "false")' in escape


def test_the_list_search_has_a_name():
    assert 'search.setAttribute("aria-label"' in (STATIC / "filters.js").read_text(encoding="utf-8")
