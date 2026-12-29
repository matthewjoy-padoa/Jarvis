"""Ce qu'un agent a le droit de lire d'un run : sa fiche d'erreur et son rapport de fin, masqués (log_mask.py).

    python -m jarvis.dag_errors DAG_ID RUN_ID --repo <clone orchestrator> [--sortie <dossier>]

La fiche d'erreur reprend, pour chaque tâche en échec, la fin de son log (là où est l'erreur, air.error_part) passée au
masquage : pile d'appels, exception, texte fixe des messages ; les données deviennent des étiquettes. Le log est lu par
l'API d'Airflow, comme le fait déjà le suivi (air.py) ; il n'est jamais écrit tel quel, ni montré.

Les fichiers masqués vont dans <AIR_STATE_DIR>/masque/, à part des rapports de fin bruts (<AIR_STATE_DIR>/air/) : seul ce
dossier est ouvert aux agents. Un texte masqué où il resterait un mot inconnu n'est pas écrit (log_mask.unknown_words).
Lancé par Jarvis avec l'environnement du suivi (AIRFLOW_URL…, AIR_STATE_DIR) : sources/dag_watch.py, dag_repair.prepare.
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import sys
from pathlib import Path

from jarvis import log_mask

MASKED = "masque"  # sous-dossier de l'état d'Airflow (data/airflow) : les seuls fichiers d'un run ouverts aux agents
MAX_TASKS = 5  # tâches en échec reprises dans une fiche
MAX_LINES = 150  # dernières lignes de la partie en erreur d'un log
NOTICE = ("> Masqué par Jarvis : seuls les mots du code de l'orchestrator passent. Une étiquette comme ⟨texte#3·9⟩ remplace une donnée "
          "(sa nature, son numéro, sa longueur) ; une même donnée garde le même numéro dans ce fichier.")


def name_of(dag_id: str, run_id: str) -> str:
    """Même racine de nom que le rapport de fin d'air.py (build_report)."""
    return re.sub(r"[^\w.-]", "_", f"{dag_id}__{run_id}")


def sheet_path(state_dir: Path, dag_id: str, run_id: str) -> Path:
    return state_dir / MASKED / f"{name_of(dag_id, run_id)}.erreurs.md"


def masked_report_path(state_dir: Path, dag_id: str, run_id: str) -> Path:
    return state_dir / MASKED / f"{name_of(dag_id, run_id)}.rapport.md"


def _write(path: Path, text: str, vocabulary: log_mask.Vocabulary, numbers: bool = True, own: frozenset[str] = frozenset()) -> bool:
    """Écrit un texte masqué, seulement s'il n'y reste aucun mot inconnu (jamais vu : le masquage le garantit). own : les
    lignes que Jarvis a écrites lui-même (ses titres), les seules que ce contrôle saute, à l'identique : une ligne de log
    qui commencerait comme un titre est contrôlée comme les autres."""
    body = "\n".join(line for line in text.split("\n") if line != NOTICE and line not in own)
    if log_mask.unknown_words(body, vocabulary, numbers):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8", errors="replace")  # un demi-caractère resté dans un log ne fait pas échouer l'écriture
    return True


_air_words: frozenset[str] | None = None
NOT_REPORT_WORDS = frozenset(("arthur", "claude"))  # prénoms écrits dans air.py mais jamais dans un rapport : là, ce serait une personne


def _report_vocabulary(vocabulary: log_mask.Vocabulary) -> log_mask.Vocabulary:
    """Le vocabulaire du dépôt, plus les mots qu'air.py écrit lui-même dans un rapport de fin (ses titres, ses libellés)."""
    global _air_words
    if _air_words is None:
        source = Path(__file__).with_name("air.py").read_text(encoding="utf-8")
        texts = (n.value for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Constant) and isinstance(n.value, str))
        _air_words = frozenset(log_mask._file_vocabulary(source, "air.py")[0] | {w.casefold() for text in texts for w in log_mask.WORD.findall(text)}) - NOT_REPORT_WORDS
    return log_mask.Vocabulary(vocabulary.words | _air_words, vocabulary.literals, vocabulary.exact)


def mask_report(report: Path, out: Path, vocabulary: log_mask.Vocabulary) -> bool:
    """Rapport de fin d'un run (air.build_report), masqué. Ce qu'air.py y écrit lui-même (titres, tableaux des volumes et
    du compare, durées) garde ses nombres : ce sont des comptes. Ce qu'il recopie du log est entre des barrières de code
    (blocs du cleaner, valeurs de mapping) et passe par le masquage strict, comme une fiche d'erreur. Faux sans rapport."""
    try:
        text = report.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    vocabulary = _report_vocabulary(vocabulary)
    strict = log_mask.Masker(vocabulary)
    loose = log_mask.Masker(vocabulary, strict.tags, keep_numbers=True)  # mêmes étiquettes dans tout le document
    lines, fenced = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            lines.append(line)
        else:
            lines.append((strict if fenced else loose).mask(line))
    return _write(out, f"{NOTICE}\n\n" + "\n".join(lines), vocabulary, numbers=False)


def error_sheet(dag_id: str, run_id: str, vocabulary: log_mask.Vocabulary, air) -> tuple[str, frozenset[str]]:
    """(le texte de la fiche d'erreur d'un run, ses lignes écrites par Jarvis : titres, compte). air : le module jarvis.air
    (lecture de l'API d'Airflow). Texte vide sans tâche en échec dont le log soit lisible."""
    failed = [t for t in air.tis(dag_id, run_id) if t.get("state") == "failed" and (t.get("try_number") or 0) > 0]
    masker, parts, own = log_mask.Masker(vocabulary), [], set()  # un seul masqueur : une donnée garde son étiquette d'une tâche à l'autre
    for t in failed[:MAX_TASKS]:
        log = air.ti_log(dag_id, run_id, t)
        if not log or log.startswith("<log indisponible"):
            continue
        kind, part = air.classify(log)
        lines = part.splitlines()[-MAX_LINES:]
        title = f"## Tâche {air.ti_label(t)} · tentative {t.get('try_number')} · échec {kind}"
        own.add(title)
        parts += [title, "```", masker.mask("\n".join(lines)), "```", ""]
    if not parts:
        return "", frozenset()
    more = f" ({len(failed) - MAX_TASKS} autre(s) non reprise(s))" if len(failed) > MAX_TASKS else ""
    head = [f"# Erreurs de {dag_id} · run {run_id}", f"{len(failed)} tâche(s) en échec{more}."]
    return "\n".join([head[0], NOTICE, "", head[1], "", *parts]).rstrip(), frozenset(own | set(head))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fiche d'erreur et rapport de fin masqués d'un run.")
    parser.add_argument("dag_id")
    parser.add_argument("run_id")
    parser.add_argument("--repo", required=True, type=Path, help="clone de l'orchestrator : son code donne le vocabulaire")
    args = parser.parse_args(argv)
    from jarvis import air  # lit AIRFLOW_URL, AIR_STATE_DIR… à l'import : après les arguments
    state = Path(air.STATE)
    vocabulary = log_mask.vocabulary(args.repo, state / "vocabulaire.json")
    done = []
    report = Path(air.RUNS) / f"{name_of(args.dag_id, args.run_id)}.md"
    if mask_report(report, masked_report_path(state, args.dag_id, args.run_id), vocabulary):
        done.append("rapport")
    try:
        text, own = error_sheet(args.dag_id, args.run_id, vocabulary, air)
    except (RuntimeError, air.Down) as e:
        print(f"Airflow n'a pas répondu : {type(e).__name__}", file=sys.stderr)
        text, own = "", frozenset()
    if text and _write(sheet_path(state, args.dag_id, args.run_id), text, vocabulary, own=own):
        done.append("erreurs")
    print(" ".join(done) or "rien")
    return 0 if done else 1


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(main())
