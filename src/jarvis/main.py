import asyncio
import calendar
import dataclasses
import json
import logging
import os
import random
import re
import secrets
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from functools import lru_cache, partial
import signal
import threading
from concurrent.futures import ThreadPoolExecutor
import time
from urllib.parse import parse_qsl, quote, urlencode, urlsplit
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated

from fastapi import BackgroundTasks, Depends, FastAPI, Form, HTTPException, Query, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers, MutableHeaders
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from jarvis import client_config
from jarvis.config import PROCESS_KEYS, PROJECT_ROOT, clients_dir, data_dir, ensure_private_dirs, load_settings
from jarvis.models import (ACTION_STATUSES, DONE, GROUP_LABELS, IN_PROGRESS, INJECTION_STATUSES, KO, TODO, MILESTONE_LABELS, RETOUR_STATUSES, Deployment,
                               actions_by_urgency, due_gap, group_counts, kanban_columns, notion_link, status_group)
from jarvis import history_trash
from jarvis import who_asks, bau, branch_pr, brief, cockpit, console, dag_creation, dag_errors, dag_mappings, dag_page, dag_repair, dag_report, dag_solution, code_diff, sql_proposals, duplicates, env_file, first_launch, group_view, history, launch_checks, live_notes, log_mask, next_steps, rail, repairs, resource_runs, run_follow, report, shell, sync_notion
from jarvis.search import Index, christmas
from jarvis.sources import ALREADY_RUNNING, MISSING, ActionResult
from jarvis.sources import brochures
from jarvis.sources import dags as dag_catalogue
from jarvis.sources.airflow import CONFIRM_PROD, PADOA_ENVS, AirflowSource
from jarvis.rendu import compte, md, md_inline
from jarvis.sources.claude_runner import (AGENT_STATUSES, FREE_KEY, PASSAGES, TO_FILL, WAITING, ClaudeRunner, agent_questions, answer_text, chosen_answer, clean_title,
                                              demande_prompt, duration_text, read_log, report_of, retour_prompt, session_folders, session_groups, thread, tokens_text,
                                              usage)
from jarvis.sources.dag_board import board, dag_name
from jarvis.sources.dag_chain import ChainRunner, MAX_STEPS, REPAIRING, Step
from jarvis.sources.dag_source import DagSource
from jarvis.sources.dag_watch import RUN_STOPPED, DagWatcher
from jarvis.sources.bau_details import DescriptionReader
from jarvis.sources.client_directory import ClientDirectory, form_of, name_key, orchestrator_keys_of, software_of
from jarvis.sources.sync_routine import SyncRoutine
from jarvis.sources import connections, notion_comment, dag_chain, flow_digger, notion_api, running_code
from jarvis.sources.external import external_statuses
from jarvis.sources.journal import changes_since, group_changes
from jarvis.sources import airflow_local, client_db, intecg
from jarvis.sources import watchers
from jarvis.sources.notifications import Notification, NotificationStore
from jarvis.sources.personal import PersonalStore, note_mark, remind_date
from jarvis.sources.pulls import PullRequests, names
from jarvis.sources import review as agent_review
from jarvis.sources.fiches import FicheSource
from jarvis.sources.web_push import WebPush

HERE = Path(__file__).parent

ensure_private_dirs()  # données et configuration des clients jamais dans un dossier que git pourrait pousser
first_launch.note_folders()  # dossiers trouvés sur la machine (orchestrator, Flow Digger, InteCG) : notés dans .env, une fois
settings = load_settings()
fiches = FicheSource(settings.deployments_dir, clients_dir())
airflow = AirflowSource.from_env()
notifications = NotificationStore(Path(os.getenv("JARVIS_NOTIFICATIONS") or settings.deployments_dir.parent / "notifications.json"))
claude = ClaudeRunner.from_env(settings.orchestrator_dir, notifications, data_dir() / "agents")
# Synchro Notion sans jeton : le bouton « Rafraîchir depuis Notion » fait suivre sync/routine.md à Claude Code (claude -p).
sync_routine = SyncRoutine(notifications)
client_directory = ClientDirectory()
descriptions = DescriptionReader()  # description d'une demande BAU (corps de sa page Notion), lue à son ouverture
pulls = PullRequests(settings.orchestrator_dir)  # PR ouvertes de l'orchestrator (gh), gardées cinq minutes
# Suivi des runs lancés (air.py d'Arthur) ; les suivis en cours au démarrage reprennent si Airflow est configuré.
dag_watch = DagWatcher(data_dir() / "airflow", notifications, airflow.air_env())
# Catalogue des DAGs : celui du clone orchestrator local tel qu'il est sur le disque (comme l'Airflow local).
dag_source = DagSource(settings.orchestrator_dir, dag_catalogue.LOCAL)
# Enchaînements de DAG : le suivant part quand le suivi du précédent finit vert. Passe par le dag_watch du moment.
dag_chains = ChainRunner(data_dir() / "airflow" / "chaines.json",
                         lambda dag_id, padoa_env, slug, card: _launch_watched(dag_id, padoa_env, fiches.get_deployment(slug), card), notifications,
                         repairer=lambda chain, step, watch: _start_repair(chain, step, watch))
dag_watch.on_end = lambda watch: _watch_ended(watch)
claude.on_end = lambda run: (_agent_ended(run), _prepare_checks(run.id))  # fin d'un agent de réparation : le DAG repart, ou l'enchaînement s'arrête
claude.on_resume = lambda run: _agent_resumed(run)
dag_chains.repair_started = lambda run_id: _repair_recheck(run_id)
dag_chains.get_watch = lambda watch_id: dag_watch.get(watch_id)  # un run déjà parti qu'un enchaînement attend
dag_chains.refuse = lambda chain, step: "" if chain.without_base else _base_check(fiches.get_deployment(chain.slug))[0]
dag_chains.reviewer = lambda watch: _soft_issues(watch)  # un DAG vert dont le compte rendu relève des erreurs non bloquantes
# État du clone au début de chaque réparation en cours, par numéro d'agent : sa branche et ce qui n'y était pas commité.
# En mémoire seulement : après un redémarrage de Jarvis, le verdict ne sait plus ce qui était là avant et demande à valider.
_repair_starts: dict[int, tuple[str, dict[str, str]]] = {}
# Le même relevé, avec le commit du clone, quand la personne écrit à un agent de réparation qui avait fini : (branche, commit, état).
_repair_followups: dict[int, tuple[str, str, dict[str, str]]] = {}
# Ce qu'un agent de réparation a lui-même laissé sans commit à la fin de son passage : {agent: {fichier: empreinte}}.
_repair_left: dict[int, dict[str, str]] = {}
_repair_gate = threading.Lock()  # deux DAGs qui échouent ensemble : une seule réparation part dans le clone
_asking: set[int] = set()  # agents de réparation qui n'écrivent que leurs vérifications SQL
repair_log = repairs.Repairs(data_dir() / "airflow" / "reparations.json")
trash = history_trash.HistoryTrash(data_dir() / "historique-corbeille.json")  # ce que la croix a retiré de l'historique « En cours »  # le rapport des réparations
# La PR unique de chaque branche de travail : les réparations réussies et les DAGs créés y sont commités et poussés.
branch_prs = branch_pr.BranchPr(data_dir() / "github" / "pr-des-branches.json", lambda: claude.orchestrator_dir)
_dag_builds: dict[tuple[str, str], int] = {}  # (client, ressource ou dag_creation.GROUP + clé) → agent qui crée son DAG ; en mémoire
_creation_starts: dict[int, "_Creation"] = {}  # créations de DAG en cours, par numéro d'agent ; en mémoire, comme les réparations
# InteCG (jeu de cartes de l'équipe, dépôt à part) : un DAG ou un agent lancé ici a une chance de rapporter un booster,
# gardé ici jusqu'à ce que le lien InteCG le porte au jeu.
boosters = intecg.Boosters(notifications)
databases = client_db.ClientDatabases()  # tunnels vers les bases des clients, ouverts depuis leur fiche
claude.on_launch = lambda run: boosters.earned("agent", run.id, run.started_at, "Agent lancé", run.client)
web_push = WebPush(data_dir() / "push")  # notifications du Mac même onglet fermé (voir sources/web_push.py)
live = live_notes.LiveNotes()  # pages ouvertes : notifications en direct, et laquelle est à l'écran
personal = PersonalStore(data_dir() / "perso.json")  # épingles, notes et rappels : à moi seul, jamais dans Notion
_refresh_lock = threading.Lock()  # un seul rafraîchissement Notion à la fois

log = logging.getLogger("uvicorn.error")  # mêmes lignes que celles de uvicorn


def _stop_on_hangup() -> None:
    """Terminal fermé ou session tmux tuée (SIGHUP) : Jarvis s'arrête comme avec Ctrl-C, en passant par la fin de lifespan. Ses
    agents ont leur propre groupe de process et ne reçoivent pas ce signal. Lancé avec nohup, il continue de l'ignorer."""
    if threading.current_thread() is threading.main_thread() and signal.getsignal(signal.SIGHUP) == signal.SIG_DFL:
        signal.signal(signal.SIGHUP, lambda *_: os.kill(os.getpid(), signal.SIGTERM))


@asynccontextmanager
async def lifespan(_app):
    _stop_on_hangup()
    # Au lancement : Airflow et Notion sont-ils vraiment joignables ? (une lecture chacun, dans le terminal de Jarvis)
    checks = await asyncio.gather(
        asyncio.to_thread(connections.airflow_status, airflow),
        asyncio.to_thread(connections.notion_status, notion_api.load_token()),
        asyncio.to_thread(_check_claude_login, True))  # écrit sa propre ligne : avertissement s'il faut se reconnecter
    for line in connections.lines(*checks[:2]):
        log.info(line)
    await asyncio.to_thread(dag_chains.reconcile, lambda watch_id: dag_watch.get(watch_id))
    for chain in dag_chains.chains:
        if chain.creating:
            _follow_creation(chain)
    await asyncio.to_thread(_reconcile_repairs)
    await asyncio.to_thread(repair_log.adopt, dag_chains.chains, claude.find,
                            lambda step: _still_wrong(w) if (w := dag_watch.get(step.watch_id) if step.watch_id else None) else "")
    await asyncio.to_thread(dag_source.refresh)  # catalogue de la branche à jour (génération en tâche de fond)
    pusher = asyncio.create_task(_push_loop())
    telling = asyncio.create_task(_notes_loop())
    preparing = asyncio.create_task(asyncio.to_thread(_prepare_missing_checks))  # lit le clone : la page n'attend pas
    yield
    pusher.cancel()
    telling.cancel()
    preparing.cancel()
    databases.shutdown()  # une ouverture de base qui attend Vault : son script survivrait à Jarvis
    claude.shutdown()  # les agents ont leur propre groupe de process : sans ça, ils survivraient à Jarvis
    dag_watch.shutdown()  # à l'arrêt (rechargement compris) : coupe les air.py, que le Jarvis suivant reprendra
    running_code.exec_if_requested()  # bouton « Redémarrer » : le processus se relance lui-même, ici, une fois tout arrêté


PUSH_EVERY = 60  # secondes, comme le compte de la cloche
NOTES_EVERY = 0.5  # secondes entre deux regards sur le fichier des notifications


def _guarded(label: str, job) -> None:
    """Tâche de fond qui ne doit jamais empêcher les suivantes (ni l'envoi des notifications)."""
    try:
        job()
    except Exception:  # noqa: BLE001
        log.exception(f"{label} en échec")


CLAUDE_CHECK_S = 3600  # connexion de Claude Code : revérifiée toutes les heures tant que Jarvis tourne
_claude_checked = time.monotonic()
_claude_login: connections.ClaudeLogin | None = None  # dernier état connu : celui que montre la page État des systèmes


def _check_claude_login(startup: bool = False) -> None:
    """Claude Code est-il toujours connecté ? Au lancement de Jarvis (une ligne dans son terminal, comme Airflow et Notion),
    puis toutes les heures : Jarvis tourne des jours, et c'est pendant ce temps que la connexion expire. Déconnecté, ou
    connexion qui expire d'ici trois jours : avertissement dans le terminal et notification dans l'app, une par jour."""
    global _claude_checked, _claude_login
    if not startup and time.monotonic() - _claude_checked < CLAUDE_CHECK_S:
        return
    _claude_checked = time.monotonic()
    _claude_login = login = connections.claude_status(sync_routine.claude_bin)
    if login.alert:
        log.warning(login.line)
        notifications.add(f"claude-login:{login.word}:{date.today()}", "sync", "info" if login.ok else "urgent",
                          "Claude Code : connexion bientôt expirée" if login.ok else "Claude Code déconnecté", login.message, "/sources")
    elif startup:
        log.info(login.line)


_code_started = running_code.head()  # commit du code chargé par ce processus ("" : dossier hors de git)
_version_started = running_code.version()  # son numéro de version (pyproject.toml), en pied de page ; monté à chaque PR, sauf correction
_restart: tuple[str, ...] = ()  # Jarvis à relancer : (installée, en service), en numéros de version, en commits si le numéro n'a pas bougé


def _check_restart() -> None:
    """Jarvis se met à jour par « git pull » puis relance du serveur : tant que la relance n'est pas faite, bandeau sur
    toutes les pages (base.html), ligne dans le terminal et notification, une fois par commit déployé."""
    global _restart
    newer = running_code.newer_code(_code_started)[:7]
    if not newer:
        _restart = ()
        return
    _restart = _labels(running_code.version(), newer)
    detail = f"La version {_restart[0]} est installée, mais c'est encore la {_restart[1]} qui tourne : relance le serveur pour l'appliquer."
    if notifications.add(f"relance:{newer}", "sync", "urgent", "Jarvis est à relancer", detail, "/sources"):  # clé déjà vue : rien
        log.warning(f"Jarvis est à relancer. {detail}")


PUBLISHED_EVERY_S = 600  # git fetch toutes les 10 minutes : une nouvelle version publiée se voit sans git pull
PUBLISHED_RETRY_S = 60  # GitHub pas joint (au démarrage, le tunnel du Mac se reconnecte) : nouvel essai après 1, 2, 4… minutes
_published = running_code.Published()  # dernière version publiée vue (rien : à jour, ou pas encore regardé) ; error : le dernier regard a échoué
_published_failures = 0  # échecs de suite
_published_checked = time.monotonic() - PUBLISHED_EVERY_S  # premier regard au premier tour de la boucle de fond
_boot = secrets.token_hex(4)  # change à chaque démarrage : la page qui attend le redémarrage sait quand recharger
_updating = threading.Lock()  # un seul « Mettre à jour et redémarrer » à la fois


def _labels(version: str, commit: str) -> tuple[str, str]:
    """(nouvelle, en service) : les numéros de version (« v0.9.0 », « v0.8.1 ») s'ils diffèrent ; sinon les commits
    (correction ajoutée à la version en cours, ou numéro illisible), faute de mieux."""
    if version and _version_started and version != _version_started:
        return f"v{version}", f"v{_version_started}"
    return commit[:7], _code_started[:7]


def _check_published() -> None:
    """Toutes les 10 minutes, plus tôt après un échec : la branche suivie (main sur GitHub) a-t-elle du code que le dossier n'a pas ? Regardé à
    part (git fetch, réseau), pour ne pas retarder la boucle de fond ; puis _look_published."""
    global _published_checked
    wait = min(PUBLISHED_RETRY_S * 2 ** (_published_failures - 1), PUBLISHED_EVERY_S) if _published_failures else PUBLISHED_EVERY_S
    if time.monotonic() - _published_checked >= wait:
        _published_checked = time.monotonic()
        threading.Thread(target=_guarded, args=("Nouvelle version publiée", _look_published), name="jarvis-version",
                         daemon=True).start()


def _look_published() -> None:
    """Bandeau « Nouvelle version disponible » sur toutes les pages et notification, une fois par commit publié. GitHub pas
    joint : la version déjà vue reste annoncée."""
    global _published, _published_failures
    found = running_code.published()
    _published_failures = _published_failures + 1 if found.error else 0
    if found.error:
        _published = dataclasses.replace(_published, error=found.error)
        log.info(f"Nouvelle version de Jarvis : pas pu regarder ({found.error}).")
        return
    _published = found
    new, running = _labels(found.version, found.commit)
    if found.commit and notifications.add(f"publiee:{found.commit}", "sync", "info", "Nouvelle version de Jarvis disponible",
                                          f"La version {new} est publiée, c'est encore la {running} qui tourne : "
                                          "« Mettre à jour et redémarrer » en haut de chaque page.", "/"):
        log.info(f"Nouvelle version de Jarvis disponible : {new}.")


def update_for() -> dict:
    """Code de Jarvis, pour le bandeau du haut de page (_update_note.html) et État des systèmes : à relancer après un git pull,
    sinon nouvelle version publiée ; vide s'il est à jour. key : ce qu'annonce le bandeau, pour savoir s'il a changé."""
    if _restart:
        return {"kind": "restart", "new": _restart[0], "running": _restart[1], "key": f"restart:{_restart[0]}"}
    if _published.commit:
        new, running = _labels(_published.version, _published.commit)
        return {"kind": "published", "new": new, "running": running, "key": f"published:{new}"}
    return {}


def _sync_running() -> bool:
    """Une synchro Notion tourne : routine Claude Code, ou rafraîchissement par l'API."""
    return sync_routine.running or _refresh_lock.locked()


def _restart_blockers() -> list[str]:
    """Ce qu'un redémarrage couperait en route : refusé tant que ça tourne."""
    out = []
    if agents := sum(r.running and not r.simulated for r in claude.runs):
        out.append(f"{agents} agent{'s' if agents > 1 else ''} Claude en cours")
    if _sync_running():
        out.append("une synchro Notion")
    if client_directory.running:
        out.append("la lecture de l'annuaire des clients")
    return out


SYNC_EVERY_MIN = 60  # réglage JARVIS_SYNC_EVERY_MIN (minutes ; 0 : jamais)
SYNC_RETRY_S = 300  # synchro automatique non partie (une autre tourne, claude introuvable) : nouvel essai 5 minutes après
_auto_sync_next = datetime.now() + timedelta(seconds=SYNC_RETRY_S)  # pas avant ce moment ; au démarrage : on laisse Jarvis se lancer


def auto_sync_every() -> int:
    """Minutes entre deux synchros automatiques (0 : jamais). Relu à chaque fois : un changement dans Réglages s'applique."""
    value = os.getenv("JARVIS_SYNC_EVERY_MIN", "").strip()
    return int(value) if value.isdecimal() else SYNC_EVERY_MIN


def auto_sync_plan() -> tuple[list[str], datetime | None]:
    """Synchro Notion automatique : les clients qui l'ont demandée (bouton « Synchro auto » de leur fiche ; aucun par
    défaut) et le moment où elle doit partir, None si rien n'est prévu (coupée dans Réglages, ou demandée par personne).
    Elle part dès que l'un d'eux n'a pas été vérifié depuis l'intervalle (une heure par défaut) : une synchro faite à la
    main compte, et un redémarrage de Jarvis ne remet rien à zéro. Jamais avant _auto_sync_next."""
    every = auto_sync_every()
    wanted = [c.slug for c in client_config.active_configs() if c.auto_sync] if every else []
    if every and bau.enabled() and bau.auto_sync():  # demandes BAU en synchro auto (bouton de la page BAU)
        wanted.append(bau.KEY)
    if not wanted:
        return [], None
    return wanted, max(sync_notion.next_check(every, wanted), _auto_sync_next)


def auto_sync_note(d) -> str:
    """« prochaine vers 14:15 », à côté de la dernière synchro d'une fiche : l'heure prévue de la synchro automatique de
    ce client (ou des demandes BAU : bau.SPACE et bau.auto_sync()). Vide s'il ne l'a pas demandée, si rien n'est prévu,
    ou pendant qu'une synchro tourne (règle d'affichage : le bouton « Rafraîchir » porte alors l'avancement)."""
    on = bau.auto_sync() if d.slug == bau.KEY else d.auto_sync
    if not on or _sync_running():
        return ""
    wanted, due = auto_sync_plan()
    if due is None or d.slug not in wanted:
        return ""
    now = datetime.now()
    if due <= now + timedelta(seconds=PUSH_EVERY):  # la boucle de fond regarde une fois par minute
        return "prochaine dans la minute"
    return f"prochaine vers {due:%H:%M}" if due.date() == now.date() else f"prochaine le {due:%d/%m} vers {due:%H:%M}"


def _auto_sync() -> None:
    """Lance la synchro Notion automatique quand son heure est venue (auto_sync_plan), pour tous les clients qui l'ont
    demandée : par l'API avec un jeton Notion, sinon par la routine Claude Code. Partie : la suivante au plus tôt un
    intervalle après, même si un client reste en échec ; pas partie : nouvel essai cinq minutes plus tard."""
    global _auto_sync_next
    wanted, due = auto_sync_plan()
    if due is None or due > datetime.now():
        return
    clients = [slug for slug in wanted if slug != bau.KEY]
    by_api = bool(clients and notion_api.load_token())
    if by_api and _refresh_lock.locked():
        started, message = False, "un rafraîchissement est déjà en cours"
    elif by_api:  # les demandes BAU ne se lisent que par la routine (notion_api ne les connaît pas)
        threading.Thread(target=_refresh, args=(clients, True), name="jarvis-sync-auto", daemon=True).start()
        started, message = True, "lancée par l'API"
        if bau.KEY in wanted:
            r = sync_routine.start([bau.KEY], auto=True)
            message += f" ; demandes BAU : {r.message}"
    else:
        r = _start_routine(wanted, auto=True)
        started, message = r.ok, r.message
    _auto_sync_next = datetime.now() + timedelta(seconds=auto_sync_every() * 60 if started else SYNC_RETRY_S)
    log.info(f"Synchro Notion automatique : {message}")


def _complete_orchestrator_keys(slugs=None) -> None:
    """Client ajouté dans Jarvis avant d'exister dans l'orchestrator : à son rafraîchissement (API ou routine, à la main
    ou automatique), s'il n'a encore aucune clé et que le catalogue des DAGs en a pour lui, sa configuration les prend,
    avec son logiciel s'il n'en a pas, et une notification le dit. Un client qui a déjà des clés n'est jamais touché ;
    ceux qui en ont ne coûtent qu'une lecture de leur configuration. slugs : les clients rafraîchis (None : tous)."""
    catalogue = dag_catalogue.catalogue()["clients"]
    if not catalogue:
        return
    configs = client_config.active_configs() if slugs is None else [c for c in map(client_config.load, slugs) if c and not c.archived]
    for cfg in configs:
        if cfg.orchestrator:
            continue
        keys = orchestrator_keys_of(name_key(cfg.slug), catalogue) or orchestrator_keys_of(name_key(cfg.client), catalogue)
        if not keys:
            continue
        new_software = "" if cfg.software else software_of(keys, catalogue)
        client_config.set_orchestrator(cfg, keys, cfg.software or new_software)
        detail = f"Ajoutées à sa configuration : {', '.join(keys)}" + (f" ; logiciel : {new_software}." if new_software else ".")
        notifications.add(f"cles-orchestrator:{cfg.slug}:{','.join(keys)}", "sync", "info",
                          f"{cfg.client} · clés orchestrator trouvées", detail, f"/clients/{cfg.slug}/configuration", cfg.slug)
        log.info(f"{cfg.slug} : clés orchestrator trouvées dans le catalogue ({', '.join(keys)})")


def _push_round() -> None:
    """Un tour : échéances du jour (créées d'habitude à l'ouverture d'une page) ;
    au passage, le catalogue des DAGs est régénéré si le clone orchestrator local a changé, et l'annuaire des clients est
    relu s'il a plus d'un jour (au démarrage, puis chaque jour) : « Ajouter un client » l'a déjà, sans attente ; enfin la
    synchro Notion part toute seule quand son intervalle est écoulé (une heure par défaut)."""
    _guarded("Catalogue des DAGs : relevé du clone", dag_source.refresh)
    _guarded("Notifications : échéances et rappels", _deadline_notes)
    _guarded("Annuaire des clients : relecture", client_directory.refresh_if_stale)
    _guarded("Connexion de Claude Code", _check_claude_login)
    _guarded("Code à jour", _check_restart)
    _guarded("Synchro Notion automatique", _auto_sync)
    _guarded("Descriptions des demandes BAU", _bau_descriptions)
    _guarded("Rangement des agents", claude.tidy)  # une fois par jour : archives, journaux anciens, worktrees
    _guarded("Nouvelle version publiée", _check_published)


def _bau_descriptions() -> None:
    """Descriptions des demandes BAU lues en fond (lots enchaînés), une fois la synchro terminée (elle charge d'abord les
    demandes) : jusqu'à ce que toutes les demandes ouvertes soient à jour, puis seulement celles qui changent. Regardé
    chaque minute."""
    if bau.enabled() and not sync_routine.running and (board := bau.load()).synced:
        descriptions.catch_up(board.demandes)


async def _push_loop() -> None:
    """Toutes les minutes, même sans onglet ouvert : les veilles, et l'annuaire des clients quand il a plus d'un jour."""
    while True:
        try:
            await asyncio.to_thread(_push_round)
        except Exception:
            log.exception("Tour de fond en échec")
        await asyncio.sleep(PUSH_EVERY)


async def _notes_loop() -> None:
    """Envoie chaque notification dès qu'elle est écrite, par ce processus ou par la synchro Notion (un autre) : aux pages
    ouvertes, et au Mac si aucune n'est à l'écran. Revu aussi chaque minute : un envoi que le réseau a manqué repart."""
    seen, again = None, 0.0
    sending = set()  # envois en cours : le réseau ne retarde pas la notification suivante
    await asyncio.sleep(live_notes.GRACE_S)  # Jarvis vient de démarrer : les pages restées ouvertes se relient d'abord
    while True:
        try:
            stamp = notifications.stamp()
            if stamp != seen or time.monotonic() >= again:
                seen, again = stamp, time.monotonic() + PUSH_EVERY  # noté d'abord : un échec attend la minute, pas le tour suivant
                await live.settle()
                quiet = live.on_screen()  # décidé une fois, pour les pages et pour le Mac
                await live.tell(notifications, quiet)
                task = asyncio.create_task(asyncio.to_thread(_guarded, "Web Push", partial(web_push.pump, notifications, quiet)))
                sending.add(task)
                task.add_done_callback(sending.discard)
        except Exception:
            log.exception("Envoi des notifications en échec")
        await asyncio.sleep(NOTES_EVERY)


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}  # lectures : jamais refusées


def _same_origin(headers) -> bool | None:
    """La requête part-elle d'une page de Jarvis ? D'après Origin (sinon Referer), comparé à l'hôte demandé. None sans l'un
    ni l'autre : pas un navigateur. Une origine « null » (page isolée, fichier local) n'est l'hôte de personne : False."""
    source, host = headers.get("origin") or headers.get("referer"), headers.get("host", "")
    return (bool(host) and urlsplit(source).netloc == host) if source else None


def _from_another_site(headers) -> bool:
    """Le navigateur dit que la requête part de la page d'un autre site (« same-site » : un autre port de cette machine)."""
    return _same_origin(headers) is False or headers.get("sec-fetch-site") in ("cross-site", "same-site")


class LocalNamesOnly:
    """Refuse toute requête, lecture comprise, qui demande Jarvis sous un autre nom que localhost ou 127.0.0.1. Un site hostile
    peut faire pointer son propre nom vers cette machine (DNS rebinding) : pour le navigateur, ses pages et Jarvis auraient
    alors la même origine, et il pourrait tout lire et tout lancer. Les WebSockets font le même contrôle eux-mêmes
    (shell.not_from_jarvis)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not shell.is_local_name(Headers(scope=scope).get("host", "")):
            port = (scope.get("server") or ("", None))[1] or 8765
            refusal = PlainTextResponse(f"Jarvis ne s'ouvre que par une adresse locale. Ouvre http://localhost:{port}", status_code=403)
            return await refusal(scope, receive, send)
        await self.app(scope, receive, send)


class SameOriginOnly:
    """Refuse toute écriture (POST…) envoyée par la page d'un autre site : ouverte dans le même navigateur, elle pourrait
    sinon lancer un DAG ou un agent, ou changer un réglage, sans que personne clique dans Jarvis. Un navigateur annonce
    toujours d'où part un POST ; sans Origin ni Referer, c'est un script lancé sur la machine, qui passe."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in SAFE_METHODS:
            if _from_another_site(Headers(scope=scope)):
                refusal = PlainTextResponse("Demande refusée : elle ne vient pas d'une page de Jarvis.", status_code=403)
                return await refusal(scope, receive, send)
        await self.app(scope, receive, send)


class SaysItsCode:
    """Dit dans chaque réponse quel code tourne (X-Jarvis-Code) : une page ouverte avant une mise à jour se recharge (base.html).
    Et interdit à un autre site d'afficher Jarvis dans un cadre : il pourrait y faire cliquer sans qu'on le voie."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def named(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Jarvis-Code"] = _code_started[:7]
                headers["X-Frame-Options"] = "SAMEORIGIN"
            await send(message)
        await self.app(scope, receive, named if scope["type"] == "http" else send)


app = FastAPI(title="Jarvis", lifespan=lifespan)
app.add_middleware(SameOriginOnly)
app.add_middleware(SaysItsCode)
app.add_middleware(LocalNamesOnly)  # ajouté en dernier, donc passé en premier : rien n'est lu sous un autre nom
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
# Choix d'affichage de ce navigateur, connus de tous les gabarits, fragments htmx compris : `plain`, la vue classique (cookie
# STYLE_COOKIE) ; `still`, animations coupées (MOTION_COOKIE). Un gabarit relu sur le disque avant la relance, par un processus
# qui ne les fournit pas encore, les voit faux : vue originale, animations actives. `cockpit` : l'interface cockpit
# (INTERFACE_COOKIE), menu à gauche et écran du client rangé par étape ; faux : l'interface d'avant.
templates = Jinja2Templates(directory=HERE / "templates", context_processors=[lambda request: {
    "plain": request.cookies.get(STYLE_COOKIE) == "sobre", "still": request.cookies.get(MOTION_COOKIE) == "off",
    "cockpit": _in_cockpit(request)}])
def when_text(moment: datetime | None) -> str:
    """« aujourd'hui à 14:04 », « hier à 16:00 », « le 12/11 à 09:03 » (« le 12/11/2025 à … » une autre année)."""
    if not moment:
        return ""
    days = (date.today() - moment.date()).days
    day = "aujourd'hui" if days == 0 else "hier" if days == 1 else \
        f"le {moment:%d/%m}" if moment.year == date.today().year else f"le {moment:%d/%m/%Y}"
    return f"{day} à {moment:%H:%M}"


templates.env.filters["quand"] = when_text
# Réglages cités dans un message (« renseigne ORCHESTRATOR_DIR dans Réglages ») → lien vers leur champ de la page Réglages ;
# Le plus long d'abord : JARVIS_AGENT_MAX ne doit pas couper JARVIS_AGENT_MAX_TURNS.
SETTING_MENTION = re.compile(r"\b(" + "|".join(sorted(map(re.escape, env_file.BY_KEY), key=len, reverse=True)) + r")\b")


def settings_links(text) -> Markup:
    """Message en texte (échappé ici) → même texte, chaque réglage cité en lien vers son champ de la page Réglages."""
    def link(m: re.Match) -> str:
        return f'<a href="/reglages#reglage-{m.group(1)}">{m.group(0)}</a>'
    return Markup(SETTING_MENTION.sub(link, str(escape(text or ""))))


templates.env.filters["reglages"] = settings_links
templates.env.filters["duree"] = duration_text


def parse_iso(iso: str | None) -> datetime | None:
    """Date ISO (fichier d'état, Airflow : « 2026-12-18T09:12:03.1+00:00 ») ; None si elle manque ou est illisible."""
    try:
        return datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None


def since_text(iso: str | None) -> str:
    """Durée écoulée depuis une date ISO : « 3 min » ; "" si illisible."""
    start = parse_iso(iso)
    return duration_text(datetime.now(start.tzinfo) - start) if start else ""


templates.env.filters["depuis"] = since_text  # tâche d'un DAG en cours depuis… (colonne « En cours »)
templates.env.filters["agent_group"] = lambda status: status_group(status, AGENT_STATUSES)  # passages d'un agent
templates.env.filters["agent_report"] = report_of  # compte rendu sans le bloc de questions en JSON
templates.env.filters["tokens"] = tokens_text


def pick(items, seed):
    """Élément tiré au hasard, toujours le même pour une même graine : la tête d'un agent ne change pas d'une page à l'autre."""
    return random.Random(seed).choice(items)


templates.env.filters["au_hasard"] = pick


def when_iso(iso: str) -> str:
    """when_text d'une date ISO (fichier d'état) ; vide si elle manque ou est illisible."""
    moment = parse_iso(iso)
    return when_text(moment) if moment else ""


templates.env.filters["quand_iso"] = when_iso
templates.env.filters["md"] = md
templates.env.filters["md_inline"] = md_inline
templates.env.filters["diff"] = lambda text: code_diff.html(code_diff.parse(text or ""))  # un diff comme sur GitHub
templates.env.globals["code_diff"] = code_diff
templates.env.globals["status_group"] = lambda s: status_group(s, INJECTION_STATUSES)
# « Proposer une solution » (_cockpit_bits.solve) : parmi ces suivis, ceux d'un run fini en erreur
templates.env.globals["failed_runs"] = lambda ids: [i for i in dict.fromkeys(ids) if i and dag_solution.failed(dag_watch.get(int(i)))]
templates.env.globals["resumable_run"] = lambda watch_id: bool((w := dag_watch.get(watch_id)) and w.resumable) if watch_id else False  # « Reprendre » (bits.rerun)
templates.env.globals["kanban_columns"] = kanban_columns
templates.env.globals["actions_by_urgency"] = actions_by_urgency  # tableau des actions : retards en tête
templates.env.globals["due_gap"] = due_gap
templates.env.filters["group_counts"] = group_counts  # [groupe, …] → {groupe: nombre} (barre de répartition)
templates.env.globals["auto_sync_every"] = auto_sync_every  # bouton « Synchro auto » d'une fiche
templates.env.globals["auto_sync_note"] = auto_sync_note
templates.env.tests["drive"] = client_config.is_drive  # {% if l.url is drive %} : logo Google Drive dans le dock
templates.env.globals["link_kind"] = client_config.link_kind  # « drive », « notion » ou « stack » : le logo d'un lien
templates.env.tests["notion"] = client_config.is_notion  # {% if l.url is notion %} : logo Notion dans le dock
templates.env.globals["intecg_url"] = intecg.url  # lien InteCG du pied de page et animation du booster gagné (base.html)
templates.env.globals["intecg_waiting"] = boosters.waiting  # boosters gagnés ici, pas encore portés au jeu
templates.env.globals["jarvis_version"] = _version_started  # pied de page ; historique dans CHANGELOG.md
templates.env.globals["jarvis_commit"] = _code_started[:7]
templates.env.globals["update_for"] = update_for  # bandeau « à relancer » ou « nouvelle version » (_update_note.html)
templates.env.globals["update_problem"] = lambda: _published.error  # GitHub pas joint : dit dans « État des systèmes »
templates.env.globals["ACTION_STATUSES"] = ACTION_STATUSES
templates.env.globals["RETOUR_STATUSES"] = RETOUR_STATUSES
templates.env.globals["possible_duplicates"] = duplicates.possible_duplicates  # bloc « Doublons possibles » (onglet Recette d'une fiche)
templates.env.globals["console_commands"] = list(console.COMMANDS)  # complétion par Tab dans la console


RUNS_SHOWN = 25  # runs d'une ligne de l'onglet Injections : le dernier s'affiche, « Voir plus » ajoute les suivants 3 par 3


def _runs_of(choices, limit: int = RUNS_SHOWN) -> list[tuple]:
    """Derniers runs suivis (air.py) des DAG d'une ligne de l'onglet Injections, le plus récent d'abord : (suivi, DAG).
    Au-delà de la limite, la ligne renvoie à Agents → DAG, qui les a tous."""
    by_id = {c.dag_id: c for c in choices}
    return [(w, by_id[w.dag_id]) for w in dag_watch.watches if w.dag_id in by_id][:limit]


templates.env.globals["runs_of"] = _runs_of
templates.env.globals["RUNS_SHOWN"] = RUNS_SHOWN
templates.env.globals["dag_source_status"] = lambda: dag_source.status(dag_catalogue.CATALOGUE)  # bandeau Injections

# Pages globales et onglets d'une fiche, calqués sur les blocs du dashboard Notion.
# On travaille sur un client à la fois : la barre du haut montre le client en cours (sélecteur) et NAV_PAGES ;
# « Clients » (tous les clients, réglages) se rejoint depuis le sélecteur. PAGES reste la liste complète (palette ⌘K).
PAGES = [
    ("/", "Cockpit"),  # la page d'ouverture : l'écran du client en cours (opening_page)
    ("/accueil", "Accueil"),
    ("/clients", "Clients"),
    ("/deadlines", "Deadlines"),
    ("/agents", "Agents"),
    ("/claude", "Claude"),
    ("/bau", "BAU"),
]
NAV_PAGES = [p for p in PAGES if p[0] not in ("/", "/clients", "/claude")]  # « BAU » toujours : la page de l'équipe intégration est suivie par défaut


CLIENT_COOKIE = "jarvis_client"  # client en cours : celui de la dernière fiche ouverte
# Deux vues, choisies dans Réglages ou en pied de page. « sobre » : même squelette, couleurs neutres, formes plus carrées, ni
# armures, ni Noël (sobre.css, branches `plain` des gabarits). Les animations se règlent à part, dans les deux vues (MOTION_COOKIE,
# `still`, data-motion="off" dans style.css). Gardés dans des cookies, pas dans le navigateur seul : le serveur rend la page
# telle quelle dès le premier affichage. Les noms affichés des vues ne sont écrits qu'ici : « sobre » (cookie, data-style,
# sobre.css) et `plain` (gabarits) désignent la vue « Classique » de l'écran ; l'identifiant reste, pour les cookies déjà posés.
STYLE_COOKIE, MOTION_COOKIE = "jarvis_affichage", "jarvis_animations"
# Interface, par navigateur : « cockpit » (cockpit.py, _cockpit_bar.html, cockpit.html), celle de tout navigateur qui n'a rien
# choisi, ou « classique », celle d'avant. On passe de l'une à l'autre par la roue du menu (cockpit), la barre du haut (l'autre) ou le
# pied de page (interface d'avant).
INTERFACE_COOKIE, DEFAULT_INTERFACE = "jarvis_interface", "cockpit"


def _in_cockpit(request: Request) -> bool:
    return (request.cookies.get(INTERFACE_COOKIE) or DEFAULT_INTERFACE) == "cockpit"


def _me() -> str:
    """Mon nom dans Notion : ce qui m'est attribué. Le réglage JARVIS_NOTION_ME, sinon la personne de l'annuaire que désigne
    l'adresse git de cette machine. Vide : je ne suis pas reconnu."""
    return os.environ.get("JARVIS_NOTION_ME", "").strip() or cockpit.person_of(_git_email(), fiches.users().values())


@lru_cache(maxsize=1)
def _git_email() -> str:
    return dag_repair.git(PROJECT_ROOT, "config", "user.email").strip()


def _me_unknown() -> bool:
    """Mon nom est réglé mais l'annuaire lu par la synchro (uuid → nom) ne le connaît pas : rien ne me sera attribué. Il
    faut le nom tel que la synchro l'a noté, ou attendre qu'elle rencontre une carte à mon nom."""
    me = _me().casefold()
    return bool(me) and me not in (name.casefold() for name in fiches.users().values())


def _todo(deployments: list[Deployment]) -> cockpit.Todo:
    return cockpit.todo(deployments, bau.load().demandes if bau.enabled() else [], _me())


templates.env.globals["style_names"] = {"jarvis": "Originale", "sobre": "Classique"}  # pied de page, Réglages
templates.env.globals["christmas"] = lambda: christmas(date.today())  # le thème Noël existe encore (Réglages)
# Vues tous clients, proposées sur la page Clients (et toujours joignables par leur URL).
CROSS_PAGES = [
    ("/injections", "Injections"),
    ("/actions", "Actions"),
    ("/recette", "Recette"),
]  # actives sous « Clients »
DEPLOYMENT_TABS = [
    ("synthese", "Synthèse"),
    ("injections", "Injections"),
    ("actions", "Actions"),
    ("recette", "Recette"),
    ("pr", "PR"),
    ("regles", "Règles"),
    ("accompagnement", "Accompagnement"),
]
TABS_COOKIE = "jarvis_onglets"  # vue de la fiche, par navigateur : « simple:injections.recette.pr » ou « complete:… » (pas de virgule dans un cookie)
SIMPLE_TABS = ("injections", "recette", "pr")  # onglets que garde la vue simplifiée tant qu'on n'en a pas choisi d'autres


def _deployments(request: Request) -> list[Deployment]:
    """Fiches des clients suivis (les archivés n'y sont pas), lues une seule fois par requête (menu et contenu de la page
    partagent la même liste)."""
    if not hasattr(request.state, "deployments"):
        request.state.deployments = fiches.list_deployments()
    return request.state.deployments


def _closest_go_live(d: Deployment) -> tuple:
    """Ordre par défaut : le déploiement à venir le plus proche d'abord, puis les autres."""
    upcoming = bool(d.go_live) and d.days_left >= 0
    return (not upcoming, d.days_left if upcoming else 0, d.client)


def _current(request: Request) -> Deployment | None:
    """Client en cours : celui du cookie (dernière fiche ouverte), sinon le déploiement le plus proche. Jamais un client
    archivé : archiver le client en cours passe au suivant."""
    if not hasattr(request.state, "current"):
        deployments = _deployments(request)
        slug = request.cookies.get(CLIENT_COOKIE)
        request.state.current = next((d for d in deployments if d.slug == slug), None) or \
            (min(deployments, key=_closest_go_live) if deployments else None)
    return request.state.current


VIEWS_COOKIE = "jarvis_vues"  # choix de vue gardés : « recette.vue:kanban|recette.tous:true|deadlines.periode:semaine »


def _views(request: Request, page: str, *keys: str) -> dict[str, str]:
    """Choix de vue d'une page (vue, tous, periode… ; "" : le défaut). Si l'adresse en porte un, elle seule compte : une
    pastille ou un lien direct disent tout ce qu'ils veulent, le reste vaut le défaut. Sinon (on arrive par le menu), les
    derniers choix faits sur les pastilles : filters.js les note dans le cookie au clic, le serveur n'y écrit jamais."""
    if any(k in request.query_params for k in keys):
        return {k: request.query_params.get(k, "") for k in keys}
    kept = dict(p.split(":", 1) for p in request.cookies.get(VIEWS_COOKIE, "").split("|") if ":" in p)
    return {k: kept.get(f"{page}.{k}", "") for k in keys}


def _list_view(request: Request, page: str) -> dict:
    """Présentation (vue) et étendue d'une liste, pour son gabarit : show_all, terminés compris ; only_open (actions), toutes
    celles qui ne sont pas terminées, sans les cartes d'injection (Deployment.open_actions)."""
    views = _views(request, page, "vue", "tous")
    return {"vue": views["vue"], "show_all": views["tous"].lower() in ("true", "1"), "only_open": views["tous"] == "ouvertes"}


def _tab_view(request: Request) -> tuple[bool, list[str]]:
    """Vue de la fiche (cookie) : la vue simplifiée est-elle active, et les onglets qu'elle garde, dans l'ordre de la fiche."""
    mode, _, keys = request.cookies.get(TABS_COOKIE, "").partition(":")
    return mode == "simple", _known_tabs(keys.split(".")) or list(SIMPLE_TABS)


def _known_tabs(keys) -> list[str]:
    return [k for k, _ in DEPLOYMENT_TABS if k in keys]


def _fiche_url(request: Request, slug: str) -> str:
    """Onglet sur lequel s'ouvre une fiche : la synthèse, sauf si la vue simplifiée ne la garde pas. Les liens « ouvrir la
    fiche » visent /deploiements/<slug>, qui redirige ici. Dans le cockpit, la fiche est son écran, sans onglet."""
    if _in_cockpit(request):
        return f"/deploiements/{slug}"
    simple, kept = _tab_view(request)
    return f"/deploiements/{slug}/{kept[0] if simple and 'synthese' not in kept else 'synthese'}"


def _keep(response, cookie: str, value: str):
    """Préférence gardée un an dans ce navigateur (client en cours, vue des fiches)."""
    response.set_cookie(cookie, value, max_age=365 * 24 * 3600, samesite="lax")
    return response


@app.post("/affichage")
def display_style(affichage: str = Form(""), animations: str = Form(""), vers: str = Form("")):
    """Vue (« jarvis » ou « sobre ») et animations (« on » ou « off »), pour ce navigateur ; un choix absent du formulaire
    ne change pas. Retour à la page d'où vient le choix."""
    response = RedirectResponse(_local_path(vers, "/reglages#affichage"), status_code=303)
    for choice, cookie, kept in ((affichage, STYLE_COOKIE, "sobre"), (animations, MOTION_COOKIE, "off")):
        if choice == kept:
            _keep(response, cookie, kept)
        elif choice:  # le choix par défaut ne laisse pas de cookie
            response.delete_cookie(cookie)
    return response


@app.post("/interface")
def interface(interface: str = Form(""), vers: str = Form("")):
    """Bascule entre le cockpit et l'interface d'avant, pour ce navigateur. Retour à la page d'où vient le choix ; depuis un
    onglet de fiche, le cockpit s'ouvre sur l'écran du client (c'est lui qu'on vient essayer)."""
    target = _local_path(vers, "/")
    if interface != "cockpit":  # choix gardé : sans cookie, ce navigateur reviendrait au cockpit
        return _keep(RedirectResponse(target, status_code=303), INTERFACE_COOKIE, "classique")
    if (m := re.match(r"^(/deploiements/[^/]+)/([a-z]+)$", target.partition("?")[0])) and m[2] in dict(DEPLOYMENT_TABS):
        target = m[1]
    return _keep(RedirectResponse(target, status_code=303), INTERFACE_COOKIE, "cockpit")


def _remember(response, slug: str):
    return _keep(response, CLIENT_COOKIE, slug)


def _rail_badges(d: Deployment | None) -> dict[str, rail.Badge]:
    """Compteurs du menu de gauche du cockpit : ce que le client attend de moi, et ce qui tourne."""
    needs = [r for r in claude.runs if _agent_need(r)]
    stopped = sum(len(some) for key, some in _client_chains(d).items() if key != "chains") if d else 0
    return rail.badges(d, waiting=stopped + sum(d.slug in (r.slug, r.about) for r in needs) if d else 0,
                       dags_running=sum(w.running for w in dag_watch.watches if w.slug == d.slug) if d else 0,
                       agents_running=sum(r.running for r in claude.runs), agents_waiting=len(needs))


def _rail(request: Request) -> SimpleNamespace:
    d = _current(request)
    return SimpleNamespace(client_pages=rail.client_pages(d), team_pages=rail.TEAM_PAGES, tabs=rail.tabs(d), badges=_rail_badges(d),
                           page=rail.current_page(request.url.path, d), **rail.route(d))


@app.get("/menu/compteurs", response_class=HTMLResponse)
def rail_badges(request: Request, client: str = ""):
    """Compteurs du menu de gauche, relus par chaque page du cockpit. client : celui de la page, pas celui d'un autre onglet."""
    d = fiches.get_deployment(client) if client else None
    pages = (*(rail.CLIENT_PAGES if d else ()), *rail.TEAM_PAGES)
    return templates.TemplateResponse(request, "_rail_badges.html", {"badges": _rail_badges(d), "keys": [key for key, *_ in pages], "tab_keys": [key for key, *_ in rail.tabs(d)]})


PEEK_ROWS = 4  # lignes d'une bulle du menu fermé


def _menu_peek(key: str, d: Deployment | None, deployments: list[Deployment]) -> tuple[str, list[tuple[str, str]]]:
    """Ce que dit la bulle d'une page, menu fermé : une phrase et quelques lignes (texte, détail). Rien qui interroge Airflow ou GitHub."""
    today, runs = date.today(), claude.runs
    days = lambda day: "aujourd'hui" if day == today else f"{day:%d/%m}"
    if key == "echeances":
        coming = [i for i in _deadlines(deployments) if i["kind"] == "Jalon" and i["date"] >= today][:PEEK_ROWS]
        return "Prochains jalons" if coming else "Aucun jalon à venir", [(f"{i['label']} · {i['d'].client}", days(i["date"])) for i in coming]
    if key == "clients":
        return compte(len(deployments), "client suivi"), [(x.client, " · ".join(filter(None, (f"J{-x.days_left:+d}" if x.go_live else "", f"{x.progress} %")))) for x in deployments[:PEEK_ROWS]]
    if key == "agents":
        needs, working = [r for r in runs if _agent_need(r)], [r for r in runs if r.running and not _agent_need(r)]
        said = [compte(len(needs), "t'attend", "t'attendent") if needs else "", f"{len(working)} au travail" if working else ""]
        return ", ".join(filter(None, said)) or "Aucun agent au travail", [(r.name, "t'attend") for r in needs][:PEEK_ROWS] + [(r.name, "au travail") for r in working][:max(0, PEEK_ROWS - len(needs))]
    if d is None:
        return "", []
    if key == "client":
        ahead = next((m for m in rail.route(d)["marks"] if m.state == "next"), None)
        late = f"attendu {d.expected_progress} %" if d.expected_progress is not None else ""
        return " · ".join(filter(None, (f"J{-d.days_left:+d}" if d.go_live else "", f"{d.progress} % intégré", late))), [(ahead.label, days(ahead.day))] if ahead else []
    if key == "cockpit":
        waiting = _rail_badges(d)["cockpit"].title or "Rien ne t'attend"
        ko = d.retour_groups.get(KO, 0)
        return waiting, [(compte(len(d.open_retours), "retour de recette ouvert", "retours de recette ouverts"), f"dont {ko} KO" if ko else "")] if d.open_retours else []
    lead = _rail_badges(d)[key].title if key in ("injections", "dags") else ""
    if key == "actions":
        found = [a for _, a in actions_by_urgency([d]) if a.counts_as_open]
        late = sum(due_gap(a.due, today)[0] == "late" for a in found)
        return (compte(len(found), "action ouverte") + (f", {late} en retard" if late else "")) if found else "Aucune action ouverte", [(a.title, days(a.due) if a.due else "") for a in found[:PEEK_ROWS]]
    if key == "injections":
        return lead or "Aucune injection lue", [(GROUP_LABELS[g], str(d.injection_groups[g])) for g in (KO, IN_PROGRESS, TODO) if d.injection_groups[g]]
    if key == "dags":
        mine = [w for w in dag_watch.watches if w.slug == d.slug]  # le plus récent d'abord
        rows = [(dag_name(w.dag_id)[0], f"en cours · {w.padoa_env}") for w in mine if w.running][:PEEK_ROWS - 1]
        last = next((w for w in mine if not w.running), None)
        return lead or "Rien ne tourne", rows + ([(dag_name(last.dag_id)[0], f"{_issue(last)[1]} · {last.padoa_env}")] if last else [])
    if key == "pr":
        return "Les PR de l'orchestrator pour ce client", [(r.name, "PR d'agent") for r in _open_agent_prs(d)[:PEEK_ROWS]]
    return "", []


@app.get("/menu/apercu/{key}", response_class=HTMLResponse)
def menu_peek(request: Request, key: str, client: str = ""):
    """Bulle d'une icône du menu fermé, lue au survol (rail.js)."""
    lead, rows = _menu_peek(key, fiches.get_deployment(client) if client else None, _deployments(request) if key in ("echeances", "clients") else [])
    return templates.TemplateResponse(request, "_rail_peek.html", {"lead": lead, "rows": rows})


def _render(request: Request, template: str, active: str, **context) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        template,
        {
            "pages": NAV_PAGES,
            "current": _current(request),
            # Dock de l'équipe BAU (ses liens) : sur ses pages, et partout quand aucun client n'est suivi (sinon : celui du client).
            "bau_dock": bau.load_links() if bau.enabled() and (active == "/bau" or _current(request) is None) else None,
            "shell_token": shell.TOKEN if shell.enabled() else "",  # onglet « Shell » de la console (JARVIS_SHELL=1, VM)
            "cross_pages": CROSS_PAGES,
            "clients": _deployments(request),
            "active": active,
            "claude_problem": claude.problem(),
            "airflow": airflow,
            "dags_for": dag_catalogue.dags_for,
            "own_dags_for": dag_catalogue.own_dags_for,
            "own_dag_id": _own_dag_id,
            "ced_for": dag_catalogue.ced_for,
            "groups_for": dag_catalogue.groups_for,
            "padoa_envs": PADOA_ENVS,
            "notion_ready": notion_api.load_token() is not None or sync_routine.problem() is None,  # jeton, ou routine via Claude
            "sync_running": sync_routine.running,  # synchro lancée avant ce chargement : le bouton reprend son avancement
            "today": date.today(),
            "todo_count": _todo(_deployments(request)).count if _in_cockpit(request) else 0,  # pastille de « Ma todo » (barre du cockpit)
            "rail": _rail(request) if _in_cockpit(request) else None,
            **context,
        },
    )


def _get(slug: str) -> Deployment:
    deployment = fiches.get_deployment(slug)
    if deployment is None:
        raise HTTPException(404, f"Déploiement inconnu : {slug}")
    return deployment


def _deadlines(deployments: list[Deployment]) -> list[dict]:
    """Jalons, actions non terminées et retours de recette ouverts, triés par date."""
    items = []
    for d in deployments:
        items += [{"date": v, "kind": "Jalon", "label": MILESTONE_LABELS.get(k, k), "d": d, "url": f"/deploiements/{d.slug}/synthese"}
                  for k, v in d.milestones.items()]
        items += [{"date": a.due, "kind": "Action", "label": a.title, "d": d, "url": ticket_url(d.slug, "action", a.ref) if a.ref else a.notion_url, "action": a}
                  for a in d.actions if a.due and a.group != DONE]
        items += [{"date": r.due, "kind": "Retour", "label": r.label, "d": d, "url": ticket_url(d.slug, "retour", r.id), "retour": r}
                  for r in d.open_retours if r.due]
    return sorted(items, key=lambda i: i["date"])


def _result(request: Request, result: ActionResult) -> HTMLResponse:
    return templates.TemplateResponse(request, "_action_result.html", {"result": result})


PERIODS = {"retard": "En retard", "aujourdhui": "À échéance aujourd'hui", "semaine": "Dans les 7 jours"}


def _in_period(item: dict, periode: str, today: date) -> bool:
    """Périodes de l'accueil (jalons exclus) : mêmes règles pour ses compteurs et pour la liste qu'ils ouvrent."""
    if item["kind"] == "Jalon":
        return False
    return {"retard": item["date"] < today, "aujourdhui": item["date"] == today,
            "semaine": today < item["date"] <= today + timedelta(days=7)}[periode]


def _tile_link(items: list, list_url: str, ticket_of=lambda i: i.get("url")) -> dict | None:
    """Où mène un compteur : le ticket lui-même s'il n'y en a qu'un (ouvert dans le panneau), sinon la liste filtrée."""
    if not items:
        return None
    url = ticket_of(items[0]) if len(items) == 1 else None
    if url and "/ticket/" in url:
        return {"href": url, "ticket": True}
    return {"href": list_url, "ticket": False}


@app.get("/", response_class=HTMLResponse)
def opening_page(request: Request):
    """Page sur laquelle Jarvis s'ouvre (app, logo) : le cockpit du client en cours. Dans l'interface d'avant, ou sans client
    suivi, l'accueil."""
    current = _current(request)
    return RedirectResponse(f"/deploiements/{current.slug}") if current and _in_cockpit(request) else today_page(request)


@app.get("/accueil", response_class=HTMLResponse)
def today_page(request: Request):
    """Ce qui demande de l'attention aujourd'hui chez le client en cours : retards, échéances, KO, jalons, « Quoi de neuf »."""
    current = _current(request)
    deployments = [current] if current else []
    today = date.today()
    items = _deadlines(deployments)
    by_period = {p: [i for i in items if _in_period(i, p, today)] for p in PERIODS}
    ko = [(d, a) for d in deployments for a in d.injection_cards if a.group == "ko"]
    ko_url = f"/deploiements/{current.slug}/injections?vue=liste#groupe=ko" if current else ""
    links = {p: _tile_link(found, f"/deadlines?periode={p}") for p, found in by_period.items()}
    links["ko"] = _tile_link(ko, ko_url, lambda da: ticket_url(da[0].slug, "action", da[1].ref) if da[1].ref else None)
    return _render(
        request,
        "today.html",
        "/accueil",
        now=datetime.now(),
        deployments=deployments,
        late=by_period["retard"],
        due_today=by_period["aujourdhui"],
        due_week=by_period["semaine"],
        ko=ko,
        links=links,
        ko_url=ko_url,
        milestones=[i for i in items if i["kind"] == "Jalon" and today <= i["date"] <= today + timedelta(days=21)],
        pins=(_pinned(current) if current else []) + _bau_pins(),
        bau_board=bau.load(),
        **_reminders_context(current.slug if current else ""),
    )


_index: tuple[tuple, Index] | None = None  # index de la palette, refait quand une fiche, le catalogue des DAGs, le jour, un agent ou l'adresse des environnements change


def _search_index(deployments: list[Deployment]) -> Index:
    """Les fiches sont gardées en mémoire par FicheSource : tant que ce sont les mêmes objets, l'index reste valable.
    La clé compare des id() : sûr parce que l'Index garde ces fiches en vie (self.deployments), Python ne peut pas réutiliser leurs id."""
    global _index
    key = (tuple(id(d) for d in deployments), dag_catalogue.catalogue(), date.today(), tuple((r.id, r.status) for r in claude.runs), os.environ.get("PADOA_ENV_URL"))
    if _index is None or _index[0] != key:
        _index = (key, Index(deployments, claude.runs, date.today(), PAGES + CROSS_PAGES, DEPLOYMENT_TABS, ticket_url, _all_links))
    return _index[1]


@app.get("/palette", response_class=HTMLResponse)
def palette(request: Request, q: str = ""):
    """Résultats de la palette de commandes (⌘K) : pages, clients, retours, cartes, règles et agents qui répondent à q."""
    return templates.TemplateResponse(request, "_palette.html", {"r": _search_index(_deployments(request)).search(q), "today": date.today()})


@app.post("/console")
def console_run(request: Request, ligne: str = Form("")):
    """Une ligne de la console : texte de terminal sur le client en cours ; une action passe par une confirmation (o/N)
    puis par sa route existante, appelée par le navigateur."""
    deployments = _deployments(request)
    ctx = console.Context(_current(request), deployments, date.today(), _search_index(deployments).search, _deadlines,
                          dag_catalogue.dags_for, dag_watch.watches, tuple(e for e in PADOA_ENVS if e != "prod"), ticket_url, DEPLOYMENT_TABS)
    out = console.run(ligne, ctx)
    slug = out.client or (ctx.current.slug if ctx.current else "")
    response = JSONResponse({"lines": out.lines, "prompt": f"jarvis:{slug or '~'}", "confirm": out.confirm, "navigate": out.navigate,
                             "ticket": out.ticket, "clear": out.clear, "close": out.close, "history": out.history})
    return _remember(response, out.client) if out.client else response


@app.websocket("/terminal/ws")
async def terminal_ws(websocket: WebSocket):
    """Shell de la VM dans la console (shell.py) : refusé sans JARVIS_SHELL=1, hors connexion locale, origine ou jeton."""
    await shell.bridge(websocket)


@app.get("/palette/dag/{slug}/{dag_id}", response_class=HTMLResponse)
def palette_dag(request: Request, slug: str, dag_id: str):
    """Formulaire de lancement ouvert par la commande « >dag » : stack de test au choix, confirmation par dag.js, envoi à /actions/injection."""
    d = _get(slug)
    choice = next((c for c in dag_catalogue.dags_for(d.orchestrator) if c.dag_id == dag_id), None)
    if choice is None:
        raise HTTPException(404, f"{dag_id} n'est pas un DAG de {d.client} dans le catalogue")
    return templates.TemplateResponse(request, "_palette_dag.html", {"d": d, "c": choice, "envs": [e for e in PADOA_ENVS if e != "prod"]})


@app.get("/quoi-de-neuf", response_class=HTMLResponse)
def whats_new(request: Request, depuis: str = "", client: str = ""):
    """Changements notés par la synchro depuis une date (par défaut 24 h), un client ou tous."""
    try:
        since = datetime.fromisoformat(depuis.replace("Z", "+00:00")).astimezone().replace(tzinfo=None) if depuis else None
    except ValueError:
        since = None
    since = since or datetime.now() - timedelta(days=1)
    deployments = [_get(client)] if client else _deployments(request)
    changes = sorted((c for d in deployments for c in changes_since(d, settings.deployments_dir, since)), key=lambda c: c.when, reverse=True)
    return templates.TemplateResponse(request, "_whats_new.html", {"changes": changes, "days": group_changes(changes), "since": since,
                                                                    "show_client": not client})


@app.get("/clients", response_class=HTMLResponse)
def index(request: Request, enregistre: str = "", retire: str = "", archive: str = "", desarchive: str = ""):
    everyone = _deployments(request)
    deployments = [d for d in everyone if not d.pending]  # cartes : clients synchronisés
    broken = [d for d in everyone if d.unreadable]  # fiche ou configuration illisible : à réparer, signalées en tête
    pending = [c for d in everyone if d.pending and not d.unreadable and (c := client_config.load(d.slug))]  # configurés, pas encore synchronisés
    archived = sorted(fiches.archived_deployments(), key=lambda d: d.client.lower())
    names = {d.slug: d.client for d in everyone + archived}  # les messages nomment le client, pas son identifiant
    return _render(request, "index.html", "/clients", deployments=deployments, pending=pending, broken=broken, archived=archived, saved=enregistre,
                   retired=retire, archived_now=names.get(archive, archive), restored=names.get(desarchive, desarchive))


@app.exception_handler(client_config.UnreadableConfig)
def _unreadable_config(request: Request, error: client_config.UnreadableConfig) -> Response:
    """Un yaml client illisible, là où il en faut un : dit dans le fragment demandé, sinon sur la page Clients, qui le nomme."""
    if request.headers.get("HX-Request"):
        return _result(request, ActionResult(False, str(error), simulated=False))
    if request.url.path == "/clients":  # la page Clients elle-même : le dire, pas se renvoyer à elle-même sans fin
        return PlainTextResponse(str(error), status_code=500)
    return RedirectResponse("/clients", status_code=303)


def _client_form(request: Request, cfg, error: str = "", new: bool = True, form: dict | None = None, notice: str = "",
                 chosen: dict | None = None, directory: dict | None = None, keys=None) -> HTMLResponse:
    """directory, keys : annuaire et clés orchestrator déjà lus par l'appelant (sinon lus ici)."""
    keys = sorted(keys if keys is not None else dag_catalogue.catalogue()["clients"])
    chosen = chosen or {}
    directory = (directory if directory is not None else client_directory.directory()) if new else {}
    followed = {key for c in client_config.all_configs() for key in (name_key(c.client), name_key(c.slug))} if new else set()
    fiches = list({f["url"]: f for f in chosen.get("fiches", []) + directory.get("fiches", [])}.values())  # les siennes d'abord
    return _render(request, "client_form.html", "/clients", cfg=cfg, error=error, new=new, form=form or {}, suggestions=keys,
                   notice=notice, directory=directory, followed=followed, chosen=chosen, fiches=fiches,
                   annuaire=client_directory.state() if new else {},
                   archivable=not new and client_config.exists(cfg.slug))  # fiche sans configuration : rien à archiver


@app.get("/clients/nouveau", response_class=HTMLResponse)
def client_new(request: Request, client: str = ""):
    """Choisir le client dans l'annuaire Notion (relu en fond par Jarvis au démarrage, puis chaque jour) : le formulaire se
    remplit, à relire avant l'ajout. Sans annuaire (pas de Claude Code), le formulaire à la main."""
    directory = client_directory.refresh_if_stale()  # en secours : Jarvis lancé sans sa boucle de fond, ou annuaire effacé
    entry = client_directory.entry(directory, client) if client else None
    if not entry:
        return _client_form(request, None, directory=directory)
    keys = dag_catalogue.catalogue()["clients"]
    form = form_of(entry, keys)
    missing = [label for key, label in (("page_id", "sa fiche « Clients en déploiement » (choisis-la dans la liste du champ)"),
                                        ("notion_url", "son dashboard intégration")) if not form[key]]
    notice = f"{entry['client']} : relis, complète au besoin, puis ajoute." + (f" À compléter : {', '.join(missing)}." if missing else "")
    return _client_form(request, None, form=form, notice=notice, chosen=entry, directory=directory, keys=keys)


@app.post("/clients/annuaire", response_class=HTMLResponse)
def client_directory_refresh(request: Request, lu: str = Form("")):
    """« Relire » : la liste des clients est relue dans Notion (une vingtaine de secondes)."""
    result = client_directory.refresh()
    return _directory_status(request, lu, "" if result.ok else result.message)


@app.get("/clients/annuaire/etat", response_class=HTMLResponse)
def client_directory_status(request: Request, lu: str = ""):
    return _directory_status(request, lu)


def _directory_status(request: Request, lu: str, error: str = "") -> HTMLResponse:
    """Suivi de la lecture. Une première liste arrive : la page se recharge pour l'afficher. Une liste plus récente remplace
    celle affichée (lu) : un lien propose de l'afficher, sans recharger la page sous les doigts de qui remplit le formulaire."""
    directory = client_directory.directory()
    newer = not client_directory.running and directory.get("lu", "") != lu  # lecture finie, liste différente de celle affichée
    if not error and newer and not lu:
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    return templates.TemplateResponse(request, "_client_directory.html", {
        "annuaire": client_directory.state(), "message": error, "directory": directory, "lu": lu, "updated": newer and bool(lu)})


def _config_or_fiche(slug: str):
    """Configuration du client, ou, pour une fiche qui n'en a pas encore, une configuration de départ tirée de la fiche."""
    cfg = client_config.load(slug)
    if cfg is not None:
        return cfg, ""
    return client_config.ClientConfig.from_deployment(_get(slug)), "Ce client n'a pas encore de configuration : renseigne au moins sa fiche Notion."


@app.get("/clients/{slug}/configuration", response_class=HTMLResponse)
def client_edit(request: Request, slug: str):
    cfg, notice = _config_or_fiche(slug)
    return _client_form(request, cfg, notice, new=False)


def _local_path(value: str, default: str) -> str:
    """Page de retour : seulement un chemin de Jarvis (jamais une adresse externe ni « //hôte »)."""
    return value if value.startswith("/") and not value.startswith("//") else default


def _links_page(request: Request, cfg, vers: str, error: str = "", rows: dict | None = None) -> HTMLResponse:
    """rows : la saisie refusée, à réafficher telle quelle ; sinon les liens de la configuration (« integration » : le
    dashboard intégration, une seule ligne, gardé à part dans la configuration)."""
    fiche = next((d for d in _deployments(request) if d.slug == cfg.slug), None)  # ses liens à lui, lus dans Notion
    return _render(request, "client_links.html", "/clients", cfg=cfg, vers=vers, error=error,
                   rows=rows or {"drive": cfg.drive, "dashboards": cfg.dashboards, "stacks": cfg.stacks,
                                 "integration": [{"label": cfg.notion_label, "url": cfg.notion_url}] if cfg.notion_url else []},
                   fiche_links=fiche.links if fiche else [])


DASHBOARD_LABEL = "Dashboard intégration"  # libellé par défaut du dashboard intégration, non enregistré


def _form_rows(form, group: str) -> list[dict]:
    """Lignes d'un groupe de la page « Liens » (champs répétés <groupe>_env, _label, _url), dans leur ordre ; une ligne
    entièrement vide est ignorée. Aucune ligne (toutes retirées) : le groupe est vide."""
    urls = form.getlist(f"{group}_url")
    envs = form.getlist(f"{group}_env") or [""] * len(urls)
    rows = [{"env": e.strip(), "label": l.strip(), "url": u.strip()}
            for e, l, u in zip(envs, form.getlist(f"{group}_label"), urls, strict=True)]
    return [r for r in rows if any(r.values())]


@app.get("/clients/{slug}/liens", response_class=HTMLResponse)
def client_links(request: Request, slug: str, vers: str = ""):
    """Seulement les liens du client (Drive, dashboard Notion, stacks) : ce qu'on ajoute le plus souvent."""
    cfg = client_config.load(slug)
    if cfg is None:  # pas encore de configuration : il faut d'abord sa fiche Notion
        return RedirectResponse(f"/clients/{slug}/configuration", status_code=303)
    return _links_page(request, cfg, _local_path(vers, _fiche_url(request, slug)))


@app.post("/clients/{slug}/liens", response_class=HTMLResponse)
async def client_links_save(request: Request, slug: str):
    cfg = client_config.load(slug)
    if cfg is None:
        raise HTTPException(404, f"Client sans configuration : {slug}")
    form = await request.form()
    vers = _local_path(str(form.get("vers") or ""), _fiche_url(request, slug))
    rows = {group: _form_rows(form, group) for group in ("integration", "drive", "dashboards", "stacks")}
    try:
        client_config.save(_with_links(cfg, rows))
    except client_config.ConfigError as e:
        return _links_page(request, cfg, vers, str(e), rows)
    return RedirectResponse(vers, status_code=303)


def _link_rows(d: Deployment) -> list[dict]:
    """Les liens d'un client en une seule liste, pour la fenêtre « Modifier » de la barre des liens (_client_links.html)."""
    return [{"label": l.label, "url": l.url} for l in d.drive] + (
        [{"role": "integration", "label": d.notion_label or DASHBOARD_LABEL, "url": d.notion_url}] if d.notion_url else []) + [
        {"label": l.label, "url": l.url} for l in d.dashboards] + [{"env": s.env, "kept": s.label, "label": s.env or s.label, "url": s.url} for s in d.stacks]


def _client_pages(d: Deployment) -> list[SimpleNamespace]:
    """Les liens Drive et Notion d'un client, et ceux de sa fiche Notion, dans l'ordre où la barre des liens les montre."""
    mine = [SimpleNamespace(label=r["label"], url=r["url"]) for r in _link_rows(d) if "env" not in r]
    return mine + [l for l in d.links if l.url not in {m.url for m in mine}]


def _all_links(d: Deployment) -> list[tuple[str, str]]:
    """Tous les liens d'un client (nom, adresse), pour la recherche ⌘K : environnements, stacks, Drive et Notion."""
    return _env_links(d) + [(s.env or s.label, s.url) for s in d.stacks] + [(p.label, p.url) for p in _client_pages(d)]


templates.env.globals.update(link_rows_of=_link_rows, client_pages=_client_pages, all_links=_all_links)


LINK_FIELDS = ("role", "env", "kept", "label", "url")  # une ligne de la fenêtre des liens


def _with_links(cfg, rows: dict[str, list[dict]]):
    """La configuration avec ces liens ; ConfigError si une adresse ne convient pas."""
    check = client_config.checked_links
    integration = (check(rows["integration"], "notion") or [{"label": "", "url": ""}])[0]  # retiré : plus de dashboard
    return dataclasses.replace(
        cfg, notion_url=integration["url"], notion_label="" if integration["label"] in ("Notion", DASHBOARD_LABEL) else integration["label"],
        drive=check(rows["drive"], "drive"), dashboards=check(rows["dashboards"], "notion"), stacks=check(rows["stacks"], "stack"))


@app.post("/clients/{slug}/menu-liens", response_class=HTMLResponse)
async def client_menu_links(request: Request, slug: str):
    """Fenêtre « Modifier » de la barre des liens : la liste entière est renvoyée, une ligne par lien."""
    cfg = client_config.load(slug)
    if cfg is None:
        raise HTTPException(404, f"Client sans configuration : {slug}")
    form = await request.form()
    rows = [dict(zip(LINK_FIELDS, map(str.strip, r))) for r in zip(*(form.getlist(k) for k in LINK_FIELDS), strict=True)]
    rows, error = [r for r in rows if r["label"] or r["url"]], ""
    try:
        client_config.save(_with_links(cfg, client_config.links_by_kind(rows)))
    except client_config.ConfigError as e:
        error = str(e)
    d = _get(slug)
    return templates.TemplateResponse(request, "_client_links.html", {"current": d, "rail_stack": rail.route(d)["stack"], "link_error": error, "link_rows": rows if error else None})


@app.post("/clients/enregistrer", response_class=HTMLResponse)
async def client_save(request: Request, background: BackgroundTasks):
    form = dict(await request.form())
    existing = (form.get("existing_slug") or "").strip() or None
    moved = False
    try:
        cfg = client_config.from_form(form, existing)
        if not existing and _just_added(cfg):  # double clic sur « Ajouter » : le client vient d'être ajouté, on y va
            return RedirectResponse(_fiche_url(request, cfg.slug), status_code=303)
        if existing and (previous := client_config.load(existing)):  # ce que le formulaire ne porte pas est gardé
            cfg = dataclasses.replace(cfg, archived=previous.archived, archived_at=previous.archived_at, auto_sync=previous.auto_sync,
                                      notion_label=previous.notion_label)  # libellé : page « Liens » seulement
            if (moved := client_config.base_moves(previous, cfg.db_name, cfg.db_port)) and _dag_runs(existing):
                raise client_config.ConfigError(BASE_IN_USE.format(client=previous.client))
        client_config.save(cfg, new=existing is None)
    except client_config.ConfigError as e:
        return _client_form(request, _config_or_fiche(existing)[0] if existing else None, str(e), new=existing is None, form=form)
    if moved:
        await asyncio.to_thread(databases.close, previous)  # comme la fenêtre du bouton « Base » : l'ancien tunnel passerait pour la nouvelle base
    if existing:
        return RedirectResponse(f"/clients?enregistre={cfg.slug}", status_code=303)
    _sync_new_client(cfg.slug, background)  # nouveau client : ses données arrivent sans attendre la routine ni « Rafraîchir »
    return RedirectResponse(_fiche_url(request, cfg.slug), status_code=303)


BASE_IN_USE = "Un DAG de {client} tourne encore et lit sa base : attends sa fin, ou arrête son suivi, avant de changer la base ou le port."


def _dag_runs(slug: str) -> bool:
    """Un DAG de ce client tourne ou part, ou un de ses enchaînements est en cours : couper son tunnel le ferait échouer."""
    return any(x.slug == slug for x in _departures) or any(w.running and w.slug == slug for w in dag_watch.watches) or any(c.running and c.slug == slug for c in dag_chains.chains)


def _just_added(cfg) -> bool:
    """Ce client existe déjà, tel que le formulaire vient de le renvoyer (ses clés et son logiciel ont pu être complétés depuis)."""
    known = client_config.load(cfg.slug)
    return known is not None and known == dataclasses.replace(cfg, orchestrator=cfg.orchestrator or known.orchestrator,
                                                              software=cfg.software or known.software)


def _start_routine(*args, **kwargs):
    """sync_routine.start (mêmes arguments ; premier : les clients, vide : tous), précédé de la complétion des clés
    orchestrator de ces clients : le pendant, pour la routine, de celle que _refresh fait pour l'API."""
    slugs = args[0] if args else ""
    wanted = [slugs] if isinstance(slugs, str) else slugs
    _guarded("Clés orchestrator des clients rafraîchis", lambda: _complete_orchestrator_keys([s for s in wanted if s] or None))
    return sync_routine.start(*args, **kwargs)


def _sync_new_client(slug: str, background: BackgroundTasks) -> None:
    """Synchro lancée dès l'ajout d'un client, sans la faire attendre : par l'API avec un jeton Notion (juste après la réponse),
    sinon par la routine Claude Code, pour ce client seulement, dont sa fiche montre l'avancement. Une synchro déjà
    en cours : il sera pris à la suivante."""
    if notion_api.load_token():
        background.add_task(_refresh, [slug])
    else:
        _start_routine(slug)  # lui seul : les autres clients n'ont pas à être relus pour un ajout
        client_directory.refresh_icons()  # sans jeton : son emoji (icône de son dashboard) est lu à part, tout de suite


def _set_archived(slug: str, archived: bool) -> bool:
    try:
        return client_config.set_archived(slug, archived)
    except client_config.ConfigError as e:
        raise HTTPException(404, str(e))


@app.post("/clients/{slug}/synchro-auto", response_class=HTMLResponse)
def client_auto_sync(request: Request, slug: str, actif: str = Form("")):
    """Bouton « Synchro auto » de la fiche : Jarvis relit ou non Notion tout seul pour ce client (non par défaut)."""
    try:
        client_config.set_auto_sync(slug, actif == "1")
    except client_config.ConfigError as e:
        raise HTTPException(404, str(e))
    return templates.TemplateResponse(request, "_auto_sync.html", {"d": _get(slug)})


def _client_db(request: Request, slug: str, state: client_db.State | None = None, ask: dict | None = None):
    """ask : la fenêtre « quelle base, quel port ? » à rouvrir, avec la saisie refusée et pourquoi."""
    config = client_config.load(slug)
    return templates.TemplateResponse(request, "_client_db.html", {
        "slug": slug, "cfg": config, "ask": ask, "free_port": client_config.free_db_port(listening=client_db.listening) if config and not config.db_name else 0,  # proposé au premier clic seulement
        "usual_name": client_config.usual_db_name(slug),
        "db": state or (databases.state(config) if config else client_db.State())})


@app.get("/clients/{slug}/base", response_class=HTMLResponse)
def client_db_state(request: Request, slug: str):
    """Bouton « Base » de la fiche : où en est le tunnel vers la base du client (relu seul pendant une ouverture)."""
    return _client_db(request, slug)


@app.post("/clients/{slug}/base", response_class=HTMLResponse)
def client_db_action(request: Request, slug: str, action: str = Form(""), db_name: str = Form(""), db_port: str = Form("")):
    """Ouvre (ou relance) le tunnel vers la base du client avec le script de connexion de l'équipe, ou le coupe.
    La fenêtre du bouton envoie aussi la base et le port : au premier clic (« ouvrir » : enregistrés, puis le tunnel
    s'ouvre) ou pour les modifier (« enregistrer » : le tunnel ouvert sur l'ancien réglage est coupé ; refusé tant qu'un
    DAG du client tourne)."""
    config = client_config.load(slug)
    if not config:
        raise HTTPException(404, f"Client inconnu : {slug}")
    if action == "couper":
        return _client_db(request, slug, databases.close(config))
    if db_name.strip() or action == "enregistrer" or not config.db_name:
        try:
            if (moved := client_config.base_moves(config, db_name, db_port)) and _dag_runs(slug):
                raise client_config.ConfigError(BASE_IN_USE.format(client=config.client))
            saved = client_config.set_database(slug, db_name, db_port)
        except client_config.ConfigError as e:
            return _client_db(request, slug, ask={"db_name": db_name.strip(), "db_port": db_port.strip(), "error": str(e)})
        if moved:
            databases.close(config)  # l'ancien tunnel ne correspond plus à ce qui est affiché
        config = saved
    if action == "enregistrer":
        return _client_db(request, slug)
    return _client_db(request, slug, databases.open(config))


def _base_check(d: Deployment | None, opening: bool = False) -> tuple[str, client_db.State]:
    """Pourquoi un DAG lancé maintenant ne lirait pas la base de ce client ("" : elle répond, ou rien à vérifier : Airflow
    n'est pas réglé, ou le client n'a pas de configuration), et où en est son tunnel. opening : la demande d'abord ouverte."""
    try:
        config = client_config.load(d.slug) if d and airflow.live else None
    except client_config.UnreadableConfig as e:  # un enchaînement s'arrête en le disant
        return str(e), client_db.State()
    if not config:
        return "", client_db.State()
    if not config.db_name or not config.db_port:
        return f"La base de {d.client} n'est pas renseignée dans Jarvis.", client_db.State()
    state = databases.open(config) if opening else databases.state(config)  # lu une fois : la raison et l'affichage disent la même chose
    if state.status == "ouvert" and client_db.answers(config.db_port):
        return "", state
    return {"erreur": f"La base de {d.client} ne s'est pas ouverte : {state.error}", "ouvert": f"La base de {d.client} ne répond plus.",
            "fermé": f"La base de {d.client} est fermée."}.get(state.status, f"La base de {d.client} est en cours d'ouverture."), state


async def _sent_fields(request: Request) -> list[tuple[str, str]]:
    """La demande de lancement telle qu'envoyée, pour la renvoyer une fois la base ouverte (_base_first.html)."""
    return [(name, value) for name, value in (await request.form()).multi_items() if name != "base" and isinstance(value, str)]


Sent = Annotated[list, Depends(_sent_fields)]
WITHOUT_BASE, OPEN_BASE, CANCEL_BASE = "sans", "ouvrir", "annuler"  # choix du bloc _base_first.html ; « attendre » : il se renvoie seul


def _base_first(request: Request, d: Deployment | None, base: str, sent: list, prod: bool = False) -> dict | None:
    """Avant tout lancement : None si la base du client répond (ou si la personne lance sans elle), le DAG peut partir ; sinon
    de quoi proposer de l'ouvrir puis de lancer (_base_first.html)."""
    if base == WITHOUT_BASE:
        return None
    reason, state = _base_check(d)
    if not reason:
        return None
    config = client_config.load(d.slug)
    known = bool(config.db_name and config.db_port)
    if base == OPEN_BASE and known and not prod:
        reason, state = _base_check(d, opening=True)
    return {"client": d.client, "slug": d.slug, "reason": reason, "db": state, "known": known, "prod": prod,
            "url": request.url.path, "fields": sent}


def _base_answer(request: Request, d: Deployment | None, base: str, sent: list, prod: bool = False) -> HTMLResponse | None:
    """La réponse à rendre au lieu de lancer, quand la base n'est pas prête (None : lancer). Le bouton « Base » de l'écran suit."""
    if base == CANCEL_BASE:  # ce lancement seulement : la base continue de s'ouvrir, un autre DAG peut l'attendre
        return HTMLResponse("")
    ask = _base_first(request, d, base, sent, prod)
    return templates.TemplateResponse(request, "_base_first.html", {"base_ask": ask},
                                      headers={"HX-Trigger": "jarvis-base"} if base == OPEN_BASE else None) if ask else None


def _chain_base_answer(request: Request, chain, base: str, sent: list) -> HTMLResponse | None:
    """Comme _base_answer, avant de reprendre un enchaînement ; lancé sans la base, il ne la redemande pas."""
    return None if chain.without_base else _base_answer(request, fiches.get_deployment(chain.slug), base, sent)


@app.post("/clients/{slug}/archiver")
def client_archive(slug: str):
    """On ne travaille plus sur ce client : il sort du menu, de l'accueil, des notifications et de la synchro. Sa fiche,
    ses données et son historique restent en place, consultables depuis Clients → Archivés."""
    _set_archived(slug, True)
    return RedirectResponse(f"/clients?archive={slug}", status_code=303)


@app.post("/clients/{slug}/desarchiver")
def client_unarchive(slug: str, background: BackgroundTasks):
    """Le client revient dans le suivi ; ses données, figées depuis l'archivage, sont resynchronisées comme à un ajout."""
    if _set_archived(slug, False):
        _sync_new_client(slug, background)
    return RedirectResponse(f"/clients?desarchive={slug}", status_code=303)


@app.post("/clients/{slug}/retirer")
def client_retire(request: Request, slug: str):
    """Retire le client et coupe son tunnel : son port redevient libre, un autre client ouvert dessus lirait la base de
    celui-ci. Refusé tant qu'un de ses DAGs tourne : couper le tunnel le ferait échouer."""
    try:
        config = client_config.load(slug)
    except client_config.UnreadableConfig:  # il se retire quand même ; la base de son tunnel n'est plus connue
        config = None
    if _dag_runs(slug):
        cfg = config or client_config.ClientConfig.from_deployment(_get(slug))
        return _client_form(request, cfg, f"Un DAG de {cfg.client} tourne encore : attends sa fin, ou arrête son suivi, puis retire-le.", new=False)
    try:
        client_config.retire(slug)
    except client_config.ConfigError:  # déjà retiré (double clic, onglet resté ouvert) : la liste le montre
        return RedirectResponse("/clients", status_code=303)
    if config and config.db_name:
        databases.close(config)
    return RedirectResponse(f"/clients?retire={slug}", status_code=303)


@app.get("/injections", response_class=HTMLResponse)
def injections(request: Request):
    return _render(request, "list.html", "/injections", title="Injections", part="injections", deployments=_deployments(request),
                   **_views(request, "injections", "vue"))


@app.get("/actions", response_class=HTMLResponse)
def actions(request: Request):
    return _render(request, "list.html", "/actions", title="Actions", part="actions", deployments=_deployments(request),
                   **_list_view(request, "actions"))


@app.get("/recette", response_class=HTMLResponse)
def recette(request: Request):
    return _render(request, "list.html", "/recette", title="Retours de recette", part="recette", deployments=_deployments(request),
                   **_list_view(request, "recette"))


def _month(value: str, today: date) -> date:
    """Premier jour du mois demandé (AAAA-MM), sinon du mois en cours."""
    try:
        year, month = (int(x) for x in value.split("-"))
        return date(year, month, 1)
    except ValueError:
        return today.replace(day=1)


@app.get("/deadlines", response_class=HTMLResponse)
def deadlines(request: Request, tous: bool = False, client: str = ""):
    """Échéances en liste ou en calendrier. client : un slug, ou « tous » (tous=true : idem) ; vide = client en cours.
    periode : retard, aujourdhui ou semaine (compteurs de l'accueil) ; mois (AAAA-MM) : mois affiché par le calendrier.
    Sans periode, vue ni mois dans l'adresse : la période et la vue du dernier choix fait sur les pastilles de la page."""
    periode, vue, mois = _views(request, "deadlines", "periode", "vue", "mois").values()
    current = _current(request)
    everyone = _deployments(request)
    chosen = next((d for d in everyone if d.slug == client), None) if client and client != "tous" else None
    if chosen is None and (tous or client == "tous" or not current):
        deployments, selected = everyone, "tous"
    else:
        deployments, selected = [chosen or current], (chosen or current).slug
    items = _deadlines(deployments)
    today = date.today()
    if periode in PERIODS:
        items = [i for i in items if _in_period(i, periode, today)]
    vue = "calendrier" if vue == "calendrier" else "liste"
    first = _month(mois, today)
    by_day: dict[date, list] = {}
    for i in items:
        by_day.setdefault(i["date"], []).append(i)
    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month)
    prev_month = (first - timedelta(days=1)).replace(day=1)
    next_month = (first + timedelta(days=32)).replace(day=1)
    return _render(request, "deadlines.html", "/deadlines", items=items, all_clients=selected == "tous", selected=selected,
                   clients=sorted(everyone, key=lambda d: d.client.lower()), periode=periode if periode in PERIODS else "",
                   periods=PERIODS, vue=vue, month=first, weeks=weeks, by_day=by_day, prev_month=prev_month, next_month=next_month)


@app.get("/agents", response_class=HTMLResponse)
def agents(request: Request):
    """Historique des lancements : agents, et une carte par run de DAG (suivis, enchaînements, lancements sans suivi)."""
    for run in claude.runs:
        claude.refresh_context(run)  # agents en cours : où en est leur contexte
    runs = [r for _, r in sorted(enumerate(claude.runs), key=lambda p: (not p[1].pinned, p[1].rank is None, p[1].rank or 0, p[0]))]  # épinglés, ordre choisi, récents
    archived = claude.archived()
    # Agents qui attendent une réponse : (agent, ses questions, la suite qui traite déjà la réponse ou None s'il reste à répondre)
    asking = [(r, agent_questions(r.summary)[1], None if claude.can_reply(r, reply) else reply)
              for r in runs if r.status == WAITING for reply in [claude.follow_up(r.id)]]
    return _render(request, "agents.html", "/agents", runs=runs, archived_count=len(archived), asking=asking,
                   cards=board(dag_watch, dag_chains.chains, airflow.runs), usage=usage(claude.runs + archived))


@app.get("/agents/archives", response_class=HTMLResponse)
def agents_archives(request: Request):
    """Agents archivés (à la main ou par le rangement automatique) : lisibles, et qu'on peut ressortir."""
    return _render(request, "agents_archives.html", "/agents", runs=claude.archived(), archive_days=claude.archive_days,
                   log_days=claude.log_days)


@app.post("/agents/ordre")
async def agents_order(request: Request):
    """Ordre d'une colonne du schéma après un glisser-déposer : « ids » = numéros dans l'ordre voulu."""
    form = await request.form()
    ids = [int(x) for x in str(form.get("ids", "")).split(",") if x.strip().isdigit()]
    claude.reorder(ids)
    return Response(status_code=204)


def _run_or_404(run_id: int):
    run = claude.find(run_id)  # suivi ou archivé
    if not run:
        raise HTTPException(404, f"Agent #{run_id} inconnu")
    return run


def _agent_context(run) -> dict:
    """Journal de l'agent, et sa relecture guidée dès qu'il a fini (un agent simulé, d'un ancien historique, n'a rien à relire)."""
    path = claude.log_path(run)
    claude.refresh_context(run)
    follow_up = None if run.running else claude.follow_up(run.id)
    relaunch = claude.relaunched(run.id) if run.group == KO else None  # seul un agent en erreur peut avoir été relancé
    waiting = claude.can_reply(run, follow_up)
    intro, questions = agent_questions(run.summary) if waiting else ("", [])  # contexte écrit par l'agent, puis ses questions
    review = None if run.running or run.simulated or run.chat else agent_review.build(run, path)  # discussion : pas de branche à relire
    if review and run.slug == FREE_KEY and not (review.files or review.tests or review.refused):
        review = None  # demande libre restée une question ou une analyse : pas de correctif à relire, donc pas d'alerte « pas de PR »
    return {"relaunch": relaunch, "relaunchable": run.group == KO and (relaunch is None or relaunch.group == KO),  # relance en échec : on peut réessayer
            "run": run, "log": read_log(path), "review": review, "files": agent_review.changes(run, path) if not run.running else [],
            "follow_up": follow_up, "waiting": waiting, "intro": intro, "questions": questions, "archivable": claude.archivable(run),
            "sayable": claude.can_say(run)}


@app.get("/agents/{run_id}", response_class=HTMLResponse)
def agent_detail(request: Request, run_id: int):
    run = _run_or_404(run_id)
    return _render(request, "agent.html", "/agents", **_agent_context(run))


@app.get("/agents/{run_id}/journal", response_class=HTMLResponse)
def agent_journal(request: Request, run_id: int):
    """Rafraîchi toutes les 5 s par la page de l'agent tant qu'il travaille."""
    run = _run_or_404(run_id)
    return templates.TemplateResponse(request, "_agent_log.html", _agent_context(run))


def _open_agent(request: Request, result: ActionResult) -> HTMLResponse:
    """Refus affiché sous le bouton ; sinon la page de l'agent qui repart s'ouvre (la même fiche, ou une nouvelle pour un ancien agent)."""
    if not result.ok:
        return _result(request, result)
    return HTMLResponse("", headers={"HX-Redirect": f"/agents/{result.run_id}"})


@app.post("/agents/{run_id}/repondre")
async def agent_reply(request: Request, run_id: int):
    """« Répondre et relancer » : par question, l'option cochée (choix_1…) et une réponse libre (reponse_1…), plus une précision
    libre (reponse), assemblées
    question par question ; l'agent repart avec elles, sur la même fiche et la même branche."""
    run = _run_or_404(run_id)
    form = await request.form()
    _, questions = agent_questions(run.summary)
    answers = [chosen_answer(q, str(form.get(f"choix_{i}", "")), str(form.get(f"reponse_{i}", ""))) for i, q in enumerate(questions, 1)]
    answer = answer_text(questions, answers, str(form.get("reponse", "")))
    result = await asyncio.to_thread(claude.reply, run_id, answer)  # git (vérifs, worktree) : hors de la boucle
    return _open_agent(request, result)


@app.post("/agents/{run_id}/continuer")
def agent_say(request: Request, run_id: int, message: str = Form("")):
    """« Continuer » sur la page d'un agent fini : il repart avec ce message, sur la même fiche et la même branche."""
    _run_or_404(run_id)
    return _open_agent(request, claude.say(run_id, message))


@app.post("/agents/{run_id}/relancer")
def agent_relaunch(request: Request, run_id: int):
    """Relance d'un agent fini en erreur, quelle qu'elle soit : même fiche, même branche, même brief."""
    _run_or_404(run_id)
    return _open_agent(request, claude.relaunch(run_id))


@app.post("/agents/{run_id}/archiver")
def agent_archive(request: Request, run_id: int):
    """Bouton « Archiver » de la page d'un agent, ou agent déposé sur la zone d'archive du schéma : refus en 409, lisible."""
    _run_or_404(run_id)
    result = claude.archive(run_id)
    if not result.ok:
        return HTMLResponse(result.message, status_code=409)
    return HTMLResponse(result.message, headers={"HX-Redirect": "/agents"})


@app.post("/agents/{run_id}/renommer")
def agent_rename(request: Request, run_id: int, titre: str = Form("")):
    """Nom de l'agent, modifié depuis sa page ; vide : il reprend son sujet."""
    _run_or_404(run_id)
    claude.rename(run_id, titre)
    return RedirectResponse(f"/agents/{run_id}", status_code=303)


@app.post("/agents/{run_id}/epingler")
def agent_pin(request: Request, run_id: int):
    """Épingle ou désépingle depuis la page de l'agent (retour sur la page d'où vient le clic)."""
    _run_or_404(run_id)
    claude.toggle_pin(run_id)
    back = request.headers.get("referer") or f"/agents/{run_id}"
    return RedirectResponse(back if back.startswith(str(request.base_url)) or back.startswith("/") else f"/agents/{run_id}", status_code=303)


@app.post("/agents/{run_id}/ressortir")
def agent_unarchive(request: Request, run_id: int):
    _run_or_404(run_id)
    result = claude.unarchive(run_id)
    return _result(request, result) if not result.ok else HTMLResponse("", headers={"HX-Redirect": f"/agents/{run_id}"})


@app.post("/agents/{run_id}/arreter")
def agent_stop(run_id: int):
    _run_or_404(run_id)
    claude.stop(run_id)
    return RedirectResponse(f"/agents/{run_id}", status_code=303)


# --- page Claude : parler à un agent comme dans une messagerie ---------------------------------------------------------
# Agents que Jarvis lance depuis l'écran d'un client (création de DAG, analyse des DAGs) : suivis sur cet écran, colonne
# « En cours », où ils sont mis en avant quand ils attendent une autorisation ou une réponse. Jamais sur la page Claude.
CLIENT_CATEGORIES = (dag_creation.CATEGORY, dag_report.CATEGORY, dag_repair.CATEGORY, launch_checks.CATEGORY, dag_solution.CATEGORY)
QUESTION_SHOWN = timedelta(hours=24)  # un de ces agents fini sur une question reste mis en avant ce temps-là dans « En cours »


def _sessions() -> list:
    """Sessions de la page Claude : les agents lancés sur un texte libre, le plus récent d'abord. Pas ceux lancés depuis
    l'écran d'un client (CLIENT_CATEGORIES) : ils se suivent là-bas (bandeau des autorisations, colonne « En cours », leur
    carte) et n'ajoutent ni discussion à la liste, ni pastille, ni message au champ « Demande à Claude… »."""
    return [r for r in claude.runs if r.slug == FREE_KEY and r.category not in CLIENT_CATEGORIES]


def _agent_need(run) -> str:
    """Ce qu'un agent attend de toi : "autorisation" (il travaille et demande à faire quelque chose), "question" (il a fini
    en posant une question, pas encore répondue), "" (rien). Un agent lancé depuis l'écran d'un client pose ses questions
    dans son compte rendu : elle reste signalée QUESTION_SHOWN, ou jusqu'à ce que tu lui écrives."""
    if run.running:
        return "autorisation" if run.chat and claude.pending(run) else ""
    if run.status == WAITING:
        return "question" if claude.can_reply(run, claude.follow_up(run.id)) else ""
    recent = run.chat and run.category in CLIENT_CATEGORIES and not run.archived_at and run.ended_at and datetime.now() - run.ended_at < QUESTION_SHOWN
    return "question" if recent and agent_questions(run.summary)[1] else ""


def _side(opened: int = 0, error: str = "") -> dict:
    """Volet des sessions (_claude_sessions.html) : groupes, dossiers proposés au classement, session ouverte, refus à dire."""
    sessions = _sessions()
    return {"groups": session_groups(sessions), "folders": session_folders(sessions), "opened": opened, "side_error": error,
            "work_folders": claude.folders(), "orchestrator_name": claude.orchestrator_dir.name}  # dossiers où une discussion peut tourner


def claude_status() -> SimpleNamespace | None:
    """Ce que dit le champ « Demande à Claude… » de chaque page quand une session a besoin de toi ou travaille : celle qui
    demande une autorisation ou attend une réponse d'abord, sinon celle qui tourne ; rien à dire : None."""
    sessions = _sessions()
    for kind, text, wanted in (("waiting", "Claude demande une autorisation", lambda r: bool(claude.pending(r))),
                               ("waiting", "Claude attend ta réponse", lambda r: r.status == WAITING),
                               ("running", "Claude travaille", lambda r: r.running),
                               ("unread", "Claude a répondu", lambda r: r.unread)):
        if (run := next((r for r in sessions if wanted(r)), None)):
            return SimpleNamespace(kind=kind, text=text, run=run, short="Claude t'attend" if kind == "waiting" else text)  # short : au menu, étroit
    return None


templates.env.globals["claude_status"] = claude_status


@app.get("/claude/etat", response_class=HTMLResponse)
def claude_state(request: Request):
    """Le bouton Claude du menu, relu par claude.js : il suit une session qui finit ou qui demande quelque chose sans recharger la page."""
    return templates.TemplateResponse(request, "_claude_button.html")


templates.env.globals["claude_unread"] = lambda: sum(r.unread for r in _sessions())  # pastille du bouton Claude


def _session_context(run) -> dict:
    claude.mark_read(run)  # ouverte (page, panneau, fil rechargé à la fin du tour) : sa réponse est lue
    waiting = claude.can_reply(run, claude.follow_up(run.id))
    return {"run": run, "turns": thread(run, read_log(claude.log_path(run))), "waiting": waiting, "sayable": claude.can_say(run),
            "asks": claude.pending(run),  # autorisations que Claude attend dans une discussion
            "options": waiting and any(q.options for q in agent_questions(run.summary)[1])}  # options à cocher : sur la page de l'agent


IN_PANEL = {"HX-Retarget": "#claude-body", "HX-Reswap": "innerHTML"}  # la réponse remplace le contenu du panneau, d'où qu'elle soit demandée


def _panel(request: Request, run=None, headers: dict | None = None) -> HTMLResponse:
    """Contenu du panneau flottant : une session, ou l'accueil (champ d'écriture et sessions)."""
    context = {**_side(), "run": run, "panel": True, "claude_problem": claude.problem(), **(_session_context(run) if run else {})}
    return templates.TemplateResponse(request, "_claude_panel.html", context, headers=headers)


def _open_session(request: Request, result: ActionResult, panel: bool = False) -> HTMLResponse:
    """Refus affiché sous le champ d'écriture ; sinon la session s'ouvre (ou se recharge) sur son fil, dans le panneau ou en grand."""
    if not result.ok:
        return _result(request, result)
    if panel:
        return _panel(request, claude.get(int(result.run_id)), IN_PANEL)
    return HTMLResponse("", headers={"HX-Redirect": f"/claude/{result.run_id}"})


@app.get("/claude", response_class=HTMLResponse)
def claude_home(request: Request):
    """Nouvelle session : un champ pour écrire ce que l'agent doit faire, sans retour de recette ni demande BAU."""
    return _render(request, "claude.html", "/claude", **_side(), run=None)


@app.post("/claude", response_class=HTMLResponse)
def claude_new(request: Request, demande: str = Form(""), titre: str = Form(""), dossier: str = Form(""), panneau: bool = False):
    return _open_session(request, claude.launch_free(demande, titre, dossier), panneau)


@app.get("/claude/panneau", response_class=HTMLResponse)
def claude_panel_home(request: Request):
    return _panel(request)


@app.get("/claude/panneau/{run_id}", response_class=HTMLResponse)
def claude_panel_session(request: Request, run_id: int):
    """Session rouverte par le panneau après un changement de page ; si elle n'existe plus, l'accueil plutôt qu'une erreur."""
    return _panel(request, claude.find(run_id))


@app.get("/claude/{run_id}", response_class=HTMLResponse)
def claude_session(request: Request, run_id: int):
    """Fil d'un agent : ce que tu as écrit, ce qu'il a fait et répondu. Tout agent s'ouvre ainsi ; la liste ne montre que les sessions libres."""
    return _render(request, "claude.html", "/claude", **_side(run_id), **_session_context(_run_or_404(run_id)))


@app.get("/claude/{run_id}/fil", response_class=HTMLResponse)
def claude_thread(request: Request, run_id: int, panneau: bool = False):
    """Rafraîchi toutes les 3 s par la session tant que l'agent travaille ; dès qu'il a fini, le panneau (ou la page) se
    recharge et le champ d'écriture se rouvre."""
    return _thread(request, _run_or_404(run_id), panneau)


def _thread(request: Request, run, panel: bool) -> HTMLResponse:
    """Fil d'une session qui travaille ; finie : le panneau (ou la page) se recharge."""
    if not run.running:
        return _panel(request, run, IN_PANEL) if panel else HTMLResponse("", headers={"HX-Refresh": "true"})
    return templates.TemplateResponse(request, "_claude_thread.html", {**_session_context(run), "panel": panel})


@app.post("/claude/{run_id}/message", response_class=HTMLResponse)
def claude_message(request: Request, run_id: int, message: str = Form(""), panneau: bool = False):
    """Ce que tu écris dans une session : la réponse à ses questions s'il en attend une, sinon un message de suite."""
    run = _run_or_404(run_id)
    return _open_session(request, claude.reply(run_id, message) if run.status == WAITING else claude.say(run_id, message), panneau)


def _side_after(request: Request, run_id: int, actif: int, reload: bool = False, error: str = "") -> HTMLResponse:
    """Après une action du volet : le volet à jour ; si elle change ce que montre la session ouverte (son nom), la page."""
    if reload and run_id == actif and not error:
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    return templates.TemplateResponse(request, "_claude_sessions.html", {**_side(actif, error), "panel": False})


@app.post("/claude/{run_id}/renommer", response_class=HTMLResponse)
def claude_rename(request: Request, run_id: int, titre: str = Form(""), actif: int = 0):
    """Volet des sessions : nom de la session ; vide : elle reprend ses premiers mots."""
    _run_or_404(run_id)
    claude.rename(run_id, titre)
    return _side_after(request, run_id, actif, reload=True)


@app.post("/claude/{run_id}/epingler", response_class=HTMLResponse)
def claude_pin(request: Request, run_id: int, actif: int = 0):
    _run_or_404(run_id)
    claude.toggle_pin(run_id)
    return _side_after(request, run_id, actif)


@app.post("/claude/{run_id}/classer", response_class=HTMLResponse)
def claude_file(request: Request, run_id: int, dossier: str = Form(""), actif: int = 0):
    """Volet des sessions : range la session dans un dossier (nouveau ou existant) ; vide : elle retourne au classement par date."""
    _run_or_404(run_id)
    claude.file(run_id, dossier)
    return _side_after(request, run_id, actif)


@app.post("/claude/{run_id}/archiver", response_class=HTMLResponse)
def claude_archive(request: Request, run_id: int, actif: int = 0):
    """Volet des sessions : la session part aux archives (page Agents) ; refusé tant qu'elle travaille, dit en haut du volet."""
    _run_or_404(run_id)
    result = claude.archive(run_id)
    if result.ok and run_id == actif:
        return HTMLResponse("", headers={"HX-Redirect": "/claude"})
    return _side_after(request, run_id, actif, error="" if result.ok else result.message)


@app.post("/claude/{run_id}/autorisation/{ask_id}", response_class=HTMLResponse)
def claude_permission(request: Request, run_id: int, ask_id: str, choix: str = Form("non"), panneau: bool = False):
    """Ta réponse à une autorisation que Claude demande dans une discussion : « oui », « toujours » (pour la suite de la
    discussion) ou « non ». Le fil revient à jour ; une demande déjà partie (répondue ailleurs, discussion finie) ne change rien."""
    claude.answer(run_id, ask_id, choix)
    return _thread(request, _run_or_404(run_id), panneau)


@app.post("/claude/{run_id}/arreter")
def claude_stop(request: Request, run_id: int, panneau: bool = False):
    run = _run_or_404(run_id)
    claude.stop(run_id)  # l'arrêt prend un instant : le fil rechargé le suit comme une fin d'agent
    return _panel(request, run, IN_PANEL) if panneau else HTMLResponse("", headers={"HX-Refresh": "true"})


def _watch_or_404(watch_id: int):
    w = dag_watch.get(watch_id)
    if not w:
        raise HTTPException(404, f"Suivi #{watch_id} inconnu")
    return w


def _watch_context(watch_id: int) -> dict:
    return _follow_context(_watch_or_404(watch_id))


def _follow_context(w) -> dict:
    """Ce que montre le suivi d'un run (_run_follow.html) : son déroulé, son résultat et son journal."""
    log, d = dag_watch.log(w), fiches.get_deployment(w.slug)
    resources = dag_page.in_order(sorted(_dag_resources(d, w.dag_id)), dag_page.all_needs(dag_catalogue.dependencies())) if d else []
    chain = next((c.id for c in dag_chains.chains if c.running and any(s.watch_id == w.id and not s.adopted for s in c.steps)), None)
    return {"w": w, "log": log, "chain_stopped": chain, "f": run_follow.build(w, dag_watch.watches, airflow.run_tasks(w.dag_id, w.run_id, w.run_over), resources, w.run_over, log,
                                                      dag_watch.report(w), airflow.base_url if airflow.live else "")}


@app.get("/agents/suivis/{watch_id}", response_class=HTMLResponse)
def dag_watch_detail(request: Request, watch_id: int):
    """Suivi d'un run lancé depuis Jarvis (run_follow.py). Ouvert dans la fenêtre de drawer.js (htmx) : la carte qui le résume ;
    sinon, ou si son client n'a plus de fiche, tout : son déroulé, son rapport de fin, son journal."""
    if request.headers.get("HX-Request"):
        w = _watch_or_404(watch_id)
        return cockpit_card(request, w.slug, "suivi", str(w.id)) if fiches.get_deployment(w.slug) else dag_watch_journal(request, watch_id)
    return _render(request, "dag_watch.html", "/agents", full=True, **_watch_context(watch_id))


@app.get("/agents/suivis/{watch_id}/journal", response_class=HTMLResponse)
def dag_watch_journal(request: Request, watch_id: int):
    """Relu toutes les 5 s par la page du suivi tant qu'il tourne."""
    return templates.TemplateResponse(request, "_run_follow.html", _watch_context(watch_id) | {"full": True})


@app.post("/agents/suivis/{watch_id}/arreter")
def dag_watch_stop(watch_id: int):
    _watch_or_404(watch_id)
    dag_watch.stop(watch_id)
    return RedirectResponse(f"/agents/suivis/{watch_id}", status_code=303)


@app.post("/agents/suivis/{watch_id}/arreter-dag", response_class=HTMLResponse)
def dag_run_stop(request: Request, watch_id: int):
    """Arrête le run d'un suivi en cours dans Airflow, et son suivi avec ; un enchaînement s'arrête là."""
    _watch_or_404(watch_id)
    return _result(request, dag_watch.stop_run(watch_id, airflow.stop_run))


@app.post("/deploiements/{slug}/dags/arreter", response_class=HTMLResponse)
def dag_run_stop_elsewhere(request: Request, slug: str, dag_id: str = Form(...), run_id: str = Form(...)):
    """Arrête un run en cours d'un DAG de ce client que Jarvis ne suit pas (lancé ailleurs, ou suivi arrêté)."""
    d = _get(slug)
    if not dag_catalogue.known_dag(d.orchestrator, dag_id) and dag_id not in {r.dag_id for r in d.resources}:
        return _result(request, ActionResult(False, f"{dag_id} n'est pas un DAG de {d.client} dans le catalogue.", simulated=False))
    followed = next((w for w in dag_watch.watches if w.running and (w.dag_id, w.run_id) == (dag_id, run_id)), None)
    return _result(request, dag_watch.stop_run(followed.id, airflow.stop_run) if followed else airflow.stop_run(dag_id, run_id))


@app.get("/sources", response_class=HTMLResponse)
def sources(request: Request):
    return _render(request, "sources.html", "/sources", externals=external_statuses(notion_api.load_token() is not None), settings=settings,
                   claude_login=_claude_login or connections.claude_status(sync_routine.claude_bin),  # dernier contrôle (une heure au plus)
                   airflow_message="" if airflow.live else connections.airflow_status(airflow)[1])


@app.get("/deploiements/{slug}")
def deployment_root(request: Request, slug: str, etape: str = "", qui: str = "", jalon: str = "", autorisation: int = 0):
    """Fiche d'un client : dans le cockpit, son écran par étape ; sinon l'onglet sur lequel s'ouvrent les fiches.
    qui=moi : « Actions à faire » réduite à ce qui est à moi, avec toutes les sous-tâches de mes cartes ; le
    choix est gardé comme les autres choix de vue (_views, pastille « cockpit.qui »). jalon=<référence> : la colonne
    « Injections » réduite aux injections à faire de ce jalon inté (pastille « cockpit.jalon », gardée d'un client à l'autre :
    les jalons portent les mêmes numéros partout)."""
    if not _in_cockpit(request):  # hors cockpit, une autorisation demandée (lien de sa notification) se donne sur la page Claude
        return RedirectResponse(f"/claude/{autorisation}" if autorisation else _fiche_url(request, slug))
    d = _get(slug)
    request.state.current = d  # la fiche ouverte devient le client en cours
    scope = _cockpit_scope(request, d, etape)
    shown, real, who, by_ticket, tickets, picked = scope.shown, scope.real, scope.who, scope.by_ticket, scope.tickets, scope.picked
    page = _render(
        request, "cockpit.html", f"/deploiements/{slug}", d=d, stages=cockpit.STAGES, shown=shown, real=real,
        marks=report.milestones(d, date.today()), setup=cockpit.setup_steps(d), open_first=cockpit.open_first,
        page_env=scope.stack, page_envs=_test_stacks(), stage_env=cockpit.airflow_env(cockpit.STAGES[real]),
        # Partie « Groupes » de la colonne « Injections » : les groupes de ressources de l'orchestrator, une ligne chacun.
        resource_groups=lambda pairs: cockpit.resource_groups(pairs, dag_catalogue.groups_for(d.orchestrator)),
        group_risks=lambda group: cockpit.group_risks(d, group.resources, group.has_etl, dag_catalogue.dependencies()),
        **_running(d), **_next_steps(request, d, etape, scope),
        mappings=cockpit.missing_mappings([w for w in dag_watch.watches if w.slug == d.slug], dag_watch.report)
        if "mappings" in cockpit.STAGES[shown].columns else [],  # les rapports ne sont lus que pour l'écran qui les montre
        me=_me(), nobody=who is not None and (not who or _me_unknown()), mine_only=who is not None, is_mine=cockpit.is_mine, keep=lambda items: cockpit.mine(items, who),
        tickets=tickets, exchanges_of=scope.nested, exchange_count=sum(len(by_ticket.get(a.ref, ())) for a in tickets),
        lines=cockpit.injection_lines(d, scope.all_exchanges),
        milestones=scope.milestones, milestone=picked,  # le jalon montré ; None : tous
        jalon=scope.jalon, all_milestones=ALL_MILESTONES,  # leurs valeurs dans une adresse
        launchable=next_steps.launchable_milestone(scope.milestones, picked) if d.orchestrator else None,
        asked_elsewhere=cockpit.asked_elsewhere(cockpit.STAGES[shown], tickets, by_ticket),
        missing_dags=_missing_dags(d) if "injections" in cockpit.STAGES[shown].columns else [],
        **_client_asks(d),
    )
    return page if d.archived else _remember(page, slug)  # une fiche archivée se consulte sans devenir le client en cours


DEFAULT_COCKPIT_VIEW = "a-faire"  # l'autre : « colonnes »
ALL_MILESTONES = "toutes"  # « Tous les jalons », choisi dans le menu ; pas « tous », que les navigateurs ont gardé du temps où c'était le défaut


def _cockpit_scope(request: Request, d: Deployment, etape: str) -> SimpleNamespace:
    """Ce que montre l'écran d'un client : son étape (shown ; real : celle du projet), et ce que gardent le filtre « Moi »
    (who : mon nom ; None : tout le monde ; il ne réduit que les actions : by_ticket, nested et tickets, jamais les
    injections, qui prennent all_exchanges) et le jalon montré (picked ; None : tous ; jalon : sa valeur dans une adresse).
    listed : colonnes triées (next_steps), pas « Affichage d'avant ». Là, sans choix, ou quand le jalon gardé par le
    navigateur est fini, c'est le jalon en cours, le premier où il reste une injection à faire."""
    shown, real = cockpit.pick_stage(d, etape)
    views = _views(request, "cockpit", "qui", "jalon")
    who = _me() if views["qui"] == "moi" else None
    all_exchanges = cockpit.exchanges_by_ticket(d)
    by_ticket = all_exchanges if who is None else cockpit.exchanges_by_ticket(d, who)
    nested = cockpit.subtasks_by_ticket(d, by_ticket, who)
    milestones = cockpit.injection_milestones(d, all_exchanges)
    picked = next((g for g in milestones if g.ref == views["jalon"]), None)
    listed = cockpit.STAGES[shown].listed and (_views(request, "cockpit", "vue")["vue"] or DEFAULT_COCKPIT_VIEW) != "colonnes"
    outdated = picked and picked.done and "jalon" not in request.query_params  # gardé par le navigateur, fini depuis
    if listed and views["jalon"] != ALL_MILESTONES and (not picked or outdated):
        picked = next_steps.current_milestone(milestones)
    groups = listed and bool(d.orchestrator) and _by_groups(request)  # colonne « Injections » : vue « Groupes »
    return SimpleNamespace(shown=shown, real=real, listed=listed, groups=groups, jalon=picked.ref if picked else ALL_MILESTONES, views=views, who=who, by_ticket=by_ticket, nested=nested, all_exchanges=all_exchanges, tickets=cockpit.tickets(d, nested, who),
                           milestones=milestones, picked=picked, stack=_page_stack(request, d))


def _watch_live(w, where: str = "") -> next_steps.Live:
    done = f" · {w.progress['finies']}/{w.progress['total']} tâches" if w.running and w.progress.get("total") else ""
    return next_steps.Live(f"{'en cours' if w.running else w.status} sur {w.padoa_env}{done}{where}", cockpit.card_url(w.slug, "suivi", w.id), w.group, 0, stopped_on="" if w.running else w.padoa_env, running=w.running)


def _step_live(chain, n: int, step, latest) -> next_steps.Live | None:
    """Où en est le DAG d'une étape ; None s'il est vert. latest : son dernier run suivi sur cet environnement, qui l'emporte
    s'il est parti après l'arrêt de l'enchaînement (DAG relancé seul)."""
    if latest and not chain.running and chain.ended_at and latest.started_at > chain.ended_at:
        return None if latest.group == DONE else _watch_live(latest)
    if step.group == DONE:
        return None
    where, watch = f" · étape {n}/{len(chain.steps)} de l'enchaînement #{chain.id}", dag_watch.get(step.watch_id) if step.watch_id else None
    if step.status == dag_chain.RUNNING and watch:
        return _watch_live(watch, where)
    if step.status in (dag_chain.WAITING, dag_chain.SKIPPED):
        return next_steps.Live(("en attente" if chain.running else "pas lancé, l'enchaînement est arrêté") + where, "", TODO, 2, stopped_on="" if chain.running else chain.padoa_env)
    card = cockpit.card_url(chain.slug, "agent", step.repair_run) if step.repair_run else cockpit.card_url(chain.slug, "suivi", watch.id) if watch else ""
    if step.status == REPAIRING:
        return next_steps.Live(f"en réparation, tentative {step.repairs} sur {dag_repair.MAX_REPAIRS}{where}", card, IN_PROGRESS, 1)
    return next_steps.Live(f"{step.status} sur {chain.padoa_env}{where}", card, step.group, 0, stopped_on="" if chain.running else chain.padoa_env, running=step.status == dag_chain.RUNNING)


def _live_dags(d: Deployment, chains: dict[str, list]) -> dict[str, next_steps.Live]:
    """Où en est chaque DAG lancé ou prévu d'un enchaînement : {dag_id: Live}. Les DAGs verts n'y sont pas : ils sont finis."""
    latest = {}
    for w in sorted((w for w in dag_watch.watches if w.slug == d.slug), key=lambda w: w.started_at):
        latest[w.dag_id, w.padoa_env] = w
    found = {}
    for chain in [*chains["paused"], *chains["to_validate"], *chains["chains"]]:  # ceux qui tournent l'emportent
        for n, step in enumerate(chain.steps, 1):
            found[step.dag_id] = _step_live(chain, n, step, latest.get((step.dag_id, chain.padoa_env)))
    alone = {w.dag_id: _watch_live(w) for w in latest.values() if w.running and not found.get(w.dag_id)}
    return {dag_id: x for dag_id, x in (found | alone).items() if x}


def _off_catalogue(d: Deployment, states: dict, stack: str) -> list:
    """Les DAGs lancés d'ici que la branche du clone n'a plus (resource_runs.off_catalogue)."""
    return resource_runs.off_catalogue(d, states, dag_watch.watches, stack)


def _group_outcomes(d: Deployment, states: dict, stack: str) -> dict:
    """Ce que les groupes du client ont donné pour chaque ressource sur cet environnement (resource_runs.by_customer)."""
    return resource_runs.by_customer([*states.values(), *_off_catalogue(d, states, stack)], stack, airflow.run_tasks, dag_watch.report)


def _next_steps(request: Request, d: Deployment, etape: str, scope: SimpleNamespace, column: str = "", opened: list[str] | None = None) -> dict:
    """Colonnes « Actions à faire » et « Injections » d'un client (_cockpit_next.html, next_steps.py). column : la seule à
    préparer ; celle des actions ne lit ni Airflow ni les rapports. steps vaut None quand l'écran garde ses colonnes d'avant : étape non triée (Stage.listed), ou vue « colonnes » choisie (pastille « cockpit.vue »).
    opened : les groupes dépliés de la vue « Groupes »."""
    stage = cockpit.STAGES[scope.shown]
    if not scope.listed:
        return {"steps": None, "next_groups": None}
    with_dags, chains = column != next_steps.ACTIONS, _client_chains(d)
    source = dag_source.status(dag_catalogue.CATALOGUE)
    can_create = bool(d.orchestrator and source.get("local") and source.get("label"))
    states = next_steps.dag_states(d, dag_watch.watches, airflow.last_runs, scope.stack) if with_dags else {}
    live = _live_dags(d, chains) if with_dags else {}
    outcomes = {}  # ce que les groupes ont donné pour chaque ressource ; la vue « Groupes » lit elle-même les siens
    if with_dags and not scope.groups:
        outcomes = resource_runs.by_name(_group_outcomes(d, states, scope.stack))
    steps = next_steps.sections(
        d, tickets=scope.tickets, exchanges_of=scope.nested, loose=cockpit.loose_exchanges(d, scope.who),
        milestones=[scope.picked] if scope.picked else scope.milestones,
        retours=cockpit.mine(cockpit.open_first(d.open_retours), scope.who) if "retours" in stage.columns else [],
        states=states,
        report_lines=dag_report.lines(d, dag_watch.watches, dag_watch.report, scope.stack) if with_dags and not scope.groups else [],  # la vue « Groupes » ne montre pas ces lignes
        busy={s.dag_id for some in chains.values() for c in some for s in c.steps}, live=live, outcomes=outcomes, stack=scope.stack,
        can_create=can_create, ticket_url=ticket_url,
        narrowed=bool(scope.picked))
    counts = d.injection_groups
    by_column = {column: [s for s in steps if s.column == column] for column in (next_steps.ACTIONS, next_steps.INJECTIONS)}
    todo, replies = next_steps.tally(by_column[next_steps.ACTIONS])
    groups = group_view.build(d, dag_catalogue.all_groups(d.orchestrator), states, live, dag_catalogue.dependencies(), scope.stack, airflow.run_tasks,
                              scope.picked, opened or (), can_create) if with_dags and scope.groups else None
    return {"steps": by_column, "next_env": scope.stack, "next_groups": groups, "next_milestone": scope.picked,
            "next_notes": {next_steps.ACTIONS: f"{todo} à faire" + (f", dont {replies} retour{'s' if replies > 1 else ''}" if replies else ""),
                           next_steps.INJECTIONS: f"{counts[DONE]} terminée{'s' if counts[DONE] > 1 else ''} sur {sum(counts.values())}"},
            "next_query": urlencode({"vue": "a-faire", "etape": etape,  # la vue affichée, quoi que dise le cookie : sinon la page se rechargerait sans fin
                                     "qui": scope.views["qui"], "jalon": scope.jalon, "injections": "groupes" if scope.groups else "ressources",  # le jalon affiché, même fini entre-temps
                                     "stack": scope.stack})}  # l'environnement affiché : une carte ou un autre onglet a pu changer celui du cookie, et « Lancer » partirait ailleurs


@app.get("/deploiements/{slug}/a-faire/{column}", response_class=HTMLResponse)
def client_next_steps(request: Request, slug: str, column: str, etape: str = "", ouvert: Annotated[list[str] | None, Query()] = None):
    """Lignes de « Actions à faire » ou d'« Injections » (next_steps), relues par la page toutes les 10 secondes. ouvert : les
    groupes dépliés de la vue « Groupes » (group_view)."""
    d = _get(slug)
    if column not in (next_steps.ACTIONS, next_steps.INJECTIONS):
        raise HTTPException(404, f"Colonne inconnue : {column}")
    found = _next_steps(request, d, etape, _cockpit_scope(request, d, etape), column, ouvert)
    if found["steps"] is None:  # le projet a changé d'étape depuis l'affichage : la page se remet à jour
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    return templates.TemplateResponse(request, "_cockpit_next.html", {"d": d, **found, "next_column": column, "next_oob": True})


def _client_chains(d: Deployment) -> dict[str, list]:
    """Les enchaînements d'un client qui tournent, ou qui attendent une décision depuis peu."""
    mine = [c for c in dag_chains.chains if c.slug == d.slug]
    waiting = [c for c in mine if c.ended_at and datetime.now() - c.ended_at < PAUSED_SHOWN]
    return {"chains": [c for c in mine if c.running],
            # Arrêtés depuis peu sur un DAG vert dont une tâche a échoué : la colonne propose de les continuer.
            "paused": [c for c in waiting if c.paused],
            # Arrêtés depuis peu sur une réparation automatique que Jarvis n'a pas pu conclure seul : à valider, puis relancer.
            "to_validate": [c for c in waiting if c.to_validate]}


def _in_error(d: Deployment, shown: dict[str, list], running: set[str]) -> dict[str, list]:
    """Partie « En erreur » de la colonne « En cours », à relancer d'ici : les enchaînements arrêtés sur un DAG (failed_chains) et les
    DAGs lancés seuls dont le dernier run sur leur environnement a échoué ou est incomplet (failed_dags). Pas ceux arrêtés par la
    personne, ni ce qui a été relancé depuis (running : les DAGs en cours). shown : les enchaînements déjà montrés (_client_chains)."""
    since, latest = datetime.now() - ERRORS_SHOWN, {}
    for w in dag_watch.watches:  # le plus récent d'abord
        if w.slug == d.slug:
            latest.setdefault((w.dag_id, w.padoa_env), w)
    mine, visible = [c for c in dag_chains.chains if c.slug == d.slug], {c.id for some in shown.values() for c in some}

    def replayed(c) -> bool:
        """Son DAG arrêté est reparti depuis, seul ou dans un autre enchaînement."""
        dag_id, w = c.stopped_step.dag_id, latest.get((c.stopped_step.dag_id, c.padoa_env))
        return bool(w and w.started_at > c.ended_at) or any(x.padoa_env == c.padoa_env and x.id != c.id and (x.running or x.ended_at and x.ended_at > c.ended_at)
                                                            and any(s.dag_id == dag_id and s.status != dag_chain.SKIPPED for s in x.steps) for x in mine)
    chains = [c for c in mine if c.id not in visible and c.group == KO and c.status != dag_chain.STOPPED_BY_HAND and not c.abandoned
              and c.ended_at and c.ended_at > since and c.stopped_step and not replayed(c)]
    chained = {s.watch_id for c in mine for s in c.steps if s.watch_id}
    return {"failed_chains": chains,
            "failed_dags": [w for w in latest.values() if w.resumable and w.id not in chained
                            and w.dag_id not in running and w.padoa_env in _test_stacks() and w.ended_at and w.ended_at > since]}


def _branch_pr(branch: str, slug: str = "") -> dict:
    """La PR de cette branche, sans celle qui est fusionnée ou fermée ; slug : seulement si Jarvis y a envoyé quelque chose
    pour ce client. Un envoi qui a échoué reste dit, même sans PR ouverte."""
    found = branch_prs.get(branch)
    if not found or (slug and slug not in found["clients"]):
        return {}
    at = datetime.fromisoformat(found["at"])
    url = "" if found["url"] and pulls.ended(found["url"], at) else found["url"]
    return {**found, "branch": branch, "at": at, "url": url} if url or found["problem"] else {}


def _running(d: Deployment) -> dict:
    """Ce qui tourne pour un client (colonne « En cours », _cockpit_running.html) : ses agents qui travaillent ou attendent
    une réponse, les PR qu'ils ont ouvertes, ses DAGs suivis, ses enchaînements en cours, et ses DAGs en cours d'après
    Airflow, lancés d'ici ou non. running_resources : les ressources de ces DAGs, dont la ligne d'injection dit « En cours »
    à la place de « Lancer » ; l'écran les relit avec la liste, pour qu'un DAG fini rende son bouton sans recharger."""
    mine = [r for r in claude.runs if d.slug in (r.slug, r.about)]  # ses agents, et les discussions ouvertes à son sujet (rapport des DAGs)
    # Les agents qui travaillent et ceux qui attendent quelque chose de toi (pas ceux dont la suite traite déjà la réponse) ;
    # ces derniers en tête : la colonne les met en avant.
    needs = {r.id: need for r in mine if (need := _agent_need(r))}
    # Une création de DAG n'y est que si elle attend quelque chose : son avancement est la barre de son bouton (_dag_build).
    busy = sorted((r for r in mine if (r.running and r.category != dag_creation.CATEGORY) or r.id in needs), key=lambda r: r.id not in needs)
    # Un agent qui vient de finir reste sous les yeux AGENT_DONE_SHOWN : son compte rendu est à lire, sa PR à relire, sa
    # discussion à continuer ; il descend ensuite dans l'historique. La croix le range tout de suite dans la corbeille.
    hidden = trash.hidden(d.slug)
    done = [r for r in mine if _agent_done_recently(r) and r.id not in needs and history_trash.key("agent", r.id) not in hidden]
    dags_running = [e for e in dag_page.entries(d, dag_watch.watches, airflow.last_runs) if e.state == "run"]
    chains = _client_chains(d)
    errors = _in_error(d, chains, {e.dag_id for e in dags_running})
    return {"agents": busy, "agents_done": done, "trash_count": len(trash.items(d.slug)), "agent_needs": needs, "agent_prs": [r for r in _open_agent_prs(d) if r not in busy][:3],
            "branch_pr": _branch_pr(dag_source.status(dag_catalogue.CATALOGUE).get("label", ""), d.slug),
            "watches": [w for w in dag_watch.watches if w.slug == d.slug and w.running],
            **chains, **errors,
            "max_repairs": dag_repair.MAX_REPAIRS,
            "outside_code": {r.agent for r in repair_log.items if r.kind == dag_repair.OUTSIDE},  # agents qui ont conclu « hors code »
            "repair_summary": repairs.summary(_repair_rows(d.slug, days=7)),
            "dags_running": dags_running,
            "running_resources": {r for e in dags_running for r in e.resources},
            "history": _run_history(d, errors, hidden)}


HISTORY_ROWS = 10  # derniers runs, enchaînements et agents finis montrés sous « En cours »
AGENT_DONE_SHOWN = timedelta(hours=24)  # un agent fini reste ce temps-là dans « En cours », puis descend dans l'historique


def _agent_done_recently(run) -> bool:
    """Fini depuis moins d'AGENT_DONE_SHOWN : il reste dans « En cours ». Pas une création de DAG (sa carte la suit), ni un
    agent archivé."""
    return (not run.running and run.category != dag_creation.CATEGORY and not run.archived_at and bool(run.ended_at)
            and datetime.now() - run.ended_at < AGENT_DONE_SHOWN)
ERRORS_SHOWN = timedelta(days=7)  # un échec que rien n'a relancé reste ce temps-là dans « En erreur »
PAUSED_SHOWN = timedelta(hours=24)  # un enchaînement arrêté sur un DAG vert incomplet reste proposé à la reprise ce temps-là dans « En cours »
HISTORY_STATES = {"ok": ("done", "vert"), "warn": ("todo", "vert, incomplet"), "ko": ("ko", "en échec"), "lost": ("other", "suivi interrompu")}  # état → (pastille, mot)


def _issue(w) -> tuple[str, str]:
    """(pastille, mot) d'un run suivi et fini : dans l'historique et dans la bulle « DAGs » du menu."""
    return HISTORY_STATES[dag_page.watch_state(w)] if w.status != RUN_STOPPED else ("other", "arrêté par toi")


def _open_agent_prs(d: Deployment) -> list:
    """Les agents de ce client, ou d'une discussion à son sujet, dont la PR est encore ouverte."""
    return [r for r in claude.runs if d.slug in (r.slug, r.about) and r.pr_url and not pulls.ended(r.pr_url, r.ended_at)]


def _run_history(d: Deployment, errors: dict[str, list] | None = None, hidden: set[str] | None = None) -> list[dict]:
    """Historique sous « En cours » : les derniers DAGs suivis, enchaînements et agents finis de ce client, le plus récent
    d'abord, sans ceux qui sont dans « En erreur » (errors : _in_error) ni ceux que la croix a mis à la corbeille (hidden).
    Un run lancé par un enchaînement n'est pas répété : il se lit dans la ligne de son enchaînement. Un agent fini depuis
    peu est encore dans « En cours » (_agent_done_recently) : il n'y descend qu'après."""
    hidden = trash.hidden(d.slug) if hidden is None else hidden
    # un enchaînement arrêté depuis peu sur un DAG vert incomplet est déjà au-dessus, avec « Continuer » (_running, paused)
    errors = errors or {"failed_chains": [], "failed_dags": []}
    chains = [c for c in dag_chains.chains if c.slug == d.slug and not c.running and c not in errors["failed_chains"]
              and not ((c.paused or c.to_validate) and c.ended_at and datetime.now() - c.ended_at < PAUSED_SHOWN)]
    chained = {s.watch_id for c in dag_chains.chains if c.slug == d.slug for s in c.steps if s.watch_id}
    rows = []
    for w in dag_watch.watches:
        if w.slug == d.slug and not w.running and w.id not in chained and w not in errors["failed_dags"]:
            group, word = _issue(w)
            rows.append({"at": w.ended_at or w.started_at, "group": group, "title": f"DAG {w.dag_id}", "sub": f"{w.padoa_env} · {word}",
                         "href": cockpit.card_url(d.slug, "suivi", w.id), "ticket": True, "kind": "suivi", "ref": w.id})
    for c in chains:
        dags = [s for s in c.steps if not s.creates]
        done = sum(s.group == DONE for s in dags)
        last = next((s for s in reversed(c.steps) if s.watch_id), None)
        rows.append({"at": c.ended_at or c.started_at, "group": c.group, "title": f"Enchaînement #{c.id} · {done}/{len(dags)} vert{'s' if done > 1 else ''}",
                     "sub": f"{c.padoa_env} · {c.status}" + (", suite non lancée" if c.abandoned else ""), "href": cockpit.card_url(d.slug, "suivi", last.watch_id) if last else "/agents", "ticket": bool(last),
                     "kind": "chaine", "ref": c.id})
    for r in claude.runs:  # les agents de ce client et les discussions à son sujet, une fois sortis de « En cours »
        if d.slug in (r.slug, r.about) and not r.running and r.ended_at and r.category != dag_creation.CATEGORY and not r.archived_at \
                and not _agent_done_recently(r) and not _agent_need(r):
            rows.append({"at": r.ended_at, "group": r.group, "title": f"Agent #{r.id} · {r.name}", "sub": r.status + (" · PR" if r.pr_url else ""),
                         "href": cockpit.card_url(d.slug, "agent", r.id), "ticket": True, "kind": "agent", "ref": r.id})
    rows = [r for r in rows if history_trash.key(r["kind"], r["ref"]) not in hidden]
    return sorted(rows, key=lambda r: r["at"], reverse=True)[:HISTORY_ROWS]


@app.post("/deploiements/{slug}/historique/retirer", response_class=HTMLResponse)
def history_remove(request: Request, slug: str, sorte: str = Form(...), ref: str = Form(...), titre: str = Form("")):
    """La croix d'une ligne de l'historique (ou d'un agent fini de « En cours ») : elle part dans la corbeille du client,
    d'où « Remettre » la fait revenir. Rien n'est effacé. La ligne disparaît (réponse vide, hx-swap)."""
    d = _get(slug)
    if not trash.put(d.slug, sorte, ref, titre):
        return HTMLResponse(f'<p class="result ko">Rien à retirer : {sorte} {ref}</p>', status_code=409)
    return HTMLResponse("")


@app.post("/deploiements/{slug}/historique/remettre", response_class=HTMLResponse)
def history_restore(request: Request, slug: str, sorte: str = Form(...), ref: str = Form(...)):
    """« Remettre » dans la corbeille : l'élément revient dans l'historique (ou dans « En cours », s'il y était)."""
    d = _get(slug)
    trash.restore(d.slug, sorte, ref)
    return _card(request, d, "corbeille", "tout")


def _trash_card(d: Deployment, ref: str) -> dict:
    """Carte « Corbeille » : ce que la croix a retiré de l'historique de ce client, avec de quoi le rouvrir et le remettre."""
    links = {"suivi": lambda r: cockpit.card_url(d.slug, "suivi", r), "agent": lambda r: cockpit.card_url(d.slug, "agent", r)}
    return {"items": [{**i, "at": datetime.fromisoformat(i["at"]), "href": links[i["kind"]](i["ref"]) if i["kind"] in links else ""}
                      for i in trash.items(d.slug)]}


@app.get("/deploiements/{slug}/en-cours", response_class=HTMLResponse)
def client_running(request: Request, slug: str, retours: int = 0):
    """Liste « En cours » de l'écran d'un client, relue par la page toutes les 5 secondes. retours : le nombre de tickets
    avec retour affichés au-dessus d'elle (ils comptent dans son en-tête)."""
    d = _get(slug)
    return templates.TemplateResponse(request, "_cockpit_running.html", {"d": d, **_running(d), "running_extra": max(retours, 0), "running_oob": True})


@app.get("/ma-todo", response_class=HTMLResponse)
def my_todo(request: Request, client: str = ""):
    """Volet « Ma todo » du cockpit : les trois blocs de la page Notion du même nom (retours inté ↔ delivery, actions client,
    actions BAU inté), plus la to-do perso des notes. client : seulement ce client ; vide : tous les clients suivis."""
    deployments, current = _deployments(request), _current(request)
    only = next((d for d in deployments if d.slug == client), None)
    everything = _todo(deployments)
    return templates.TemplateResponse(request, "_todo_panel.html", {
        "todo": everything.only(only) if only else everything, "only": only, "current": current, "me": _me(), "me_unknown": _me_unknown(),
        "is_mine": cockpit.is_mine, "today": date.today(), "all_count": everything.count,
        "current_count": everything.only(current).count if current else 0})


templates.env.globals["card_url"] = cockpit.card_url
templates.env.globals["card_key"] = cockpit.card_key


def _stage_card(d: Deployment, ref: str) -> dict | None:
    index = next((i for i, s in enumerate(cockpit.STAGES) if s.key == ref), None)
    if index is None:
        return None
    return {"report": cockpit.stage_report(
        d, index, changes=changes_since(d, settings.deployments_dir, datetime.min), watches=[w for w in dag_watch.watches if w.slug == d.slug],
        runs=[r for r in claude.runs + claude.archived() if r.slug == d.slug], points=history.load(history.path(settings.deployments_dir, d.slug)),
        journal_days=sync_notion.JOURNAL_DAYS)}


def _milestone_card(d: Deployment, ref: str) -> dict | None:
    mark = next((m for m in report.milestones(d, date.today()) if m.key == ref), None)
    if mark is None:
        return None
    return {"mark": mark, "due": sorted((a for a in d.actions if a.due and a.due <= mark.day and a.group != DONE), key=lambda a: a.due)}


def _resource_card(d: Deployment, ref: str) -> dict | None:
    block = next((b for b in d.injection_lines if ref in b["resources"] or b["id"] == ref), None)
    resource = next((r for r in d.resources if r.name == ref), None)
    if not block and not resource:
        return None
    # Lancement depuis la carte : les stacks de test seulement (la prod se lance de l'onglet Injections, en tapant PROD), celle
    # de l'étape du projet proposée d'abord (cockpit.airflow_env). Sans DAG : la création, sur la branche du clone (dag_creation).
    treated_by, source = dag_catalogue.dags_for(d.orchestrator, [ref]), dag_source.status(dag_catalogue.CATALOGUE)
    has_dag = _has_dag(d, ref)
    # Sans DAG à elle, aucun choix par défaut : celui de son groupe se lance à part, en disant tout ce qu'il injecte.
    groups = [] if has_dag else [(c, dag_page.in_order(sorted(_dag_resources(d, c.dag_id)), dag_page.all_needs(dag_catalogue.dependencies()))) for c in treated_by if c.groupe]
    return {"block": block, "resource": resource, "treated_by": treated_by, "choices": [c for c in treated_by if not c.groupe], "own_dag_id": _own_dag_id(d, ref), "group_dags": groups,
            **_creation_context(d, ref, ref, dag_creation.problem(d, ref, dag_report.resources(d), source, has_dag), source),
            "retours": [r for r in d.open_retours if r.resource == ref],
            "padoa_envs": _test_stacks(), "stack": cockpit.airflow_env(cockpit.STAGES[cockpit.stage_index(d)]),
            "card_groups": cockpit.by_milestone(block["cards"]) if block else []}


def _find_group(d: Deployment, key: str) -> dict | None:
    return next((g for g in dag_catalogue.all_groups(d.orchestrator) if group_view.key_of(g) == key), None)


def _creation_context(d: Deployment, name: str, build_name: str, problem: str, source: dict) -> dict:
    """Ce que montre une carte qui propose de créer un DAG : pour une ressource, ou pour un groupe (« groupe <nom> »).
    build_name : son nom dans _dag_builds."""
    return {"source": source, "creation_problem": problem, "proposed_branch": dag_creation.proposed_branch(d, name),
            "default_branch": dag_creation.default_branch(d, name, source.get("label", "")),
            "kept": claude.kept_labels(dag_creation.CATEGORY), "kept_for": dag_creation.CATEGORY,
            "build_names": [build_name], "build": _dag_build(d, [build_name])}


def _group_card(d: Deployment, ref: str) -> dict | None:
    """Carte d'un groupe de ressources sans DAG à lui (vue « Groupes ») : le créer, comme celui d'une ressource."""
    if not (group := _find_group(d, ref)):
        return None
    source = dag_source.status(dag_catalogue.CATALOGUE)
    return {"group": group, **_creation_context(d, dag_creation.label(dag_creation.GROUP + ref), dag_creation.GROUP + ref, dag_creation.group_problem(d, group, source), source)}


def _injection_milestone_card(d: Deployment, ref: str) -> dict | None:
    group = cockpit.milestone_group(d, ref)
    return group and {"group": group}


def _milestone_launch_card(d: Deployment, ref: str) -> dict | None:
    """Carte « Lancer le jalon » : les DAGs de ses injections à faire, dans l'ordre conseillé. Elle s'ouvre tout de suite, et
    demande leurs vérifications (milestone_checks) : elles interrogent Airflow, quelques secondes."""
    group = cockpit.milestone_group(d, ref)
    return group and {"group": group, "stacks": _test_stacks(), "stack": cockpit.airflow_env(cockpit.STAGES[cockpit.stage_index(d)]),
                      "for_stack": lambda request, stack: {"by_groups": _by_groups(request), "plan": _milestone_plan(d, group, stack, by_groups=_by_groups(request))[0]}}


def _by_groups(request: Request) -> bool:
    """Vue « Groupes » de la colonne « Injections » : « Lancer le jalon » y lance des groupes."""
    return _views(request, "cockpit", "injections")["injections"] == "groupes"


def _milestone_plan(d: Deployment, group, stack: str, extra=(), by_groups: bool = False):
    """(les DAGs du jalon dans l'ordre, l'état de tous les DAGs du client sur cet environnement). extra : DAGs ajoutés.
    by_groups : les DAGs de ses groupes, plutôt que ceux de ses ressources."""
    states = next_steps.dag_states(d, dag_watch.watches, airflow.last_runs, stack)
    groups = dag_catalogue.all_groups(d.orchestrator) if by_groups else None
    return next_steps.milestone_plan(group, states, dag_catalogue.dependencies(), extra, groups, (d.orchestrator or [""])[0]), states


def _launch_checks(d: Deployment, group, stack: str, extra=(), by_groups: bool = False):
    """Le plan d'un jalon et le verdict de chacun de ses DAGs (launch_checks)."""
    plan, states = _milestone_plan(d, group, stack, extra, by_groups)
    seen, problem = launch_checks.previews([e.dag_id for e in plan.entries], stack, airflow.preview)
    # DAG par DAG : missing_mappings ne garde qu'une fois un mapping relevé par plusieurs
    mappings = [m for e in plan.entries if e.runs for m in cockpit.missing_mappings(e.runs, dag_watch.report)]
    return plan, launch_checks.check(d, plan.entries, states, dag_catalogue.dependencies(), stack, mappings, MAX_STEPS, seen, problem, airflow.loading,
                                     group.number, by_groups, None if by_groups else _group_outcomes(d, states, stack), _off_catalogue(d, states, stack),
                                     plan.new, {e.dag_id: why for e in plan.new if (why := _cannot_create(d, e.dag_id))})


def _creation_problem(d: Deployment, name: str) -> str:
    """Ce qui empêche de créer ce DAG ("" : rien). name : une ressource, ou un groupe (dag_creation.GROUP + clé)."""
    source = dag_source.status(dag_catalogue.CATALOGUE)
    if name.startswith(dag_creation.GROUP):
        return dag_creation.group_problem(d, _find_group(d, name.removeprefix(dag_creation.GROUP)), source)
    return dag_creation.problem(d, name, dag_report.resources(d), source, _has_dag(d, name))


def _being_created(d: Deployment, name: str) -> bool:
    build = _dag_build(d, [name])
    return bool(build and build.going)


def _cannot_create(d: Deployment, name: str) -> str:
    """Pourquoi « Lancer le jalon » ne propose pas de créer ce DAG ("" : il le propose)."""
    return _creation_problem(d, name) or ("création déjà en cours, revérifie dans une minute" if _being_created(d, name) else "")


@app.get("/deploiements/{slug}/jalon/{ref}/verifications", response_class=HTMLResponse)
def milestone_checks(request: Request, slug: str, ref: str, stack: str, avec: list[str] = Query(default=[])):
    """Les vérifications de la carte « Lancer le jalon » : un verdict par DAG, de quoi régler ce qui coince, puis
    de quoi lancer. avec : des DAGs d'un autre jalon à lancer aussi, parce que ceux-ci en ont besoin. Lecture seule."""
    d = _get(slug)
    group = cockpit.milestone_group(d, ref)
    if not group or stack not in _test_stacks():
        raise HTTPException(404, f"Jalon ou environnement inconnu : {ref}, {stack}")
    plan, checks = _launch_checks(d, group, stack, avec, _by_groups(request))
    source = dag_source.status(dag_catalogue.CATALOGUE)
    return templates.TemplateResponse(request, "_cockpit_launch.html", {
        "d": d, "ref": ref, "group": group, "by_groups": _by_groups(request), "stack": stack, "added": avec, "airflow_url": airflow.base_url, "plan": plan, "checks": checks, "colors": launch_checks.COLORS, "at": datetime.now(),
        "source": source, "creation_branch": dag_creation.default_branch(d, "", source.get("label", "")), "protected_branches": dag_creation.PROTECTED,
        "kept": _kept(launch_checks.CATEGORY), "kept_for": launch_checks.CATEGORY})


def _follow(d: Deployment, entry, stack: str) -> int | None:
    """Le numéro du suivi du run en cours de ce DAG, pour qu'un enchaînement attende sa fin. Lancé hors de Jarvis : Jarvis se
    met à le suivre (relances automatiques comprises, comme tout suivi)."""
    run = entry.airflow or {}
    followed = [w for w in dag_watch.watches if w.dag_id == entry.dag_id and w.running]
    watch = next((w for w in followed if w.run_id == run.get("run_id")), None) or next((w for w in followed if w.padoa_env == stack), None)
    if not watch and entry.state == "run" and run.get("run_id"):
        watch = dag_watch.start(d.slug, d.client, entry.customer, entry.dag_id, run["run_id"], run.get("env") or "", "")
    return watch.id if watch else None


def _with_waits(d: Deployment, stack: str, dag_ids: list[str]) -> list[Step]:
    """Les étapes d'un enchaînement de ces DAGs. Un run en cours qui gêne l'un d'eux est attendu avant lui (Step.adopted) ;
    un DAG qui tourne déjà sur cet environnement est attendu, pas relancé."""
    states = next_steps.dag_states(d, dag_watch.watches, airflow.last_runs, stack)
    checks = launch_checks.check(d, [states[x] for x in dag_ids if x in states], states, dag_catalogue.dependencies(), stack, [], MAX_STEPS,
                                 others=_off_catalogue(d, states, stack))
    lines, steps = {line.entry.dag_id: line for line in checks.lines}, []
    needed = {x for line in checks.lines for x in line.needs_green}
    for dag_id in dag_ids:
        line = lines.get(dag_id)
        for entry in line.after if line else ():
            if (watch := _follow(d, entry, stack)) and not any(s.watch_id == watch for s in steps):
                steps.append(Step(entry.dag_id, watch_id=watch, adopted=True, needed=entry.dag_id in needed))
        if not (line and line.runs_here and any(s.dag_id == dag_id and s.adopted for s in steps)):  # un run impossible à suivre : pas oublié, son lancement le refusera s'il tourne encore
            steps.append(Step(dag_id))
    return steps


@app.post("/deploiements/{slug}/activer-client", response_class=HTMLResponse)
def activate_customer(request: Request, slug: str, client: str = Form(...)):
    """« Activer le client » : l'ajoute aux clients actifs d'Airflow, pour qu'il charge ses DAGs. Seulement un client
    orchestrator de cette fiche."""
    if client not in _get(slug).orchestrator:
        return _result(request, ActionResult(False, f"{client} n'est pas un client orchestrator de cette fiche.", simulated=False))
    return _result(request, airflow.activate(client))


@app.post("/deploiements/{slug}/debloquer-dag", response_class=HTMLResponse)
def dag_unblock(request: Request, slug: str, dag_id: str = Form(...), padoa_env: str = Form(...)):
    """« Chercher la cause » : une discussion Claude, dans le clone, sur un DAG qu'Airflow ne charge pas. Elle propose un
    correctif et attend l'accord avant de modifier."""
    d = _get(slug)
    entry = next((e for e in dag_page.entries(d) if e.dag_id == dag_id), None)
    if not entry or padoa_env not in _test_stacks():
        return _result(request, ActionResult(False, f"DAG ou environnement inconnu : {dag_id}, {padoa_env}", simulated=False))
    result = claude.launch_about(launch_checks.brief(d, dag_id, padoa_env, airflow.loading(entry.customer)), f"{dag_id} pas chargé", d.slug, launch_checks.CATEGORY)
    if result.ok:
        result = ActionResult(True, "Un agent cherche la cause ; il te propose un correctif avant de toucher à quoi que ce soit. Suis-le dans « En cours ».",
                              result.simulated, result.run_id)
    return _discussion_opened(_result(request, result), result)


def _listed_card(items):
    """Carte d'une règle ou d'une remontée, retrouvée par sa clé de contenu (cockpit.card_key)."""
    def build(d: Deployment, ref: str) -> dict | None:
        item = next((i for i in items(d) if cockpit.card_key(i) == ref), None)
        return item and {"item": item}
    return build


def _agent_card(d: Deployment, ref: str) -> dict | None:
    """Carte d'un agent : toute sa conversation (_agent_chat.html)."""
    run = claude.find(int(ref)) if ref.isdecimal() else None
    if not run or d.slug not in (run.slug, run.about):
        return None
    chat = _agent_chat(d, run)
    return {**chat, "kept": _kept(run.category) if chat["own"] else [], "kept_for": run.category}


def _agent_chat(d: Deployment, run, first: int = 0) -> dict:
    """La conversation avec un agent, à partir du message n° first : chacun avec les requêtes qu'il propose mises à part, et le
    code changé, une fois l'agent arrêté."""
    turns = list(enumerate(thread(run, claude.log(run))))
    own = bool(run.chat) and run.category in CLIENT_CATEGORIES  # lancé depuis cet écran : on lui répond dans sa carte
    split = lambda t: sql_proposals.split(t.text) if t.role == "claude" and not t.running else (t.text, [])
    messages = [{"n": n, "turn": t, "text": text, "queries": queries} for n, t in turns[first:] for text, queries in [split(t)]]
    return {"item": run, "own": own, "need": _agent_need(run), "can_reply": claude.can_reply(run, claude.follow_up(run.id)), "messages": messages, "shown": len(turns),
            "files": [] if run.running else agent_review.changes(run, claude.log_path(run)),
            "ask_query": sql_proposals.ASK if own and not run.running and run.category != dag_repair.CATEGORY and not (messages and messages[-1]["queries"]) else ""}


def _kept(category: str) -> list[str]:
    """Ce que tu as déjà autorisé aux agents de cette sorte et qui vaut pour le prochain (« Oublier » le retire). Une
    réparation ne reprend pas les règles à risque : elles n'y figurent pas."""
    return claude.kept_labels(category, dag_repair.NOT_KEPT if category == dag_repair.CATEGORY else ())


def _dag_reports(d: Deployment) -> list:
    """Analyses des DAGs déjà demandées pour ce client (discussions Claude), la plus récente d'abord."""
    return [r for r in claude.runs if r.about == d.slug and r.category == dag_report.CATEGORY]


def _dag_report_card(d: Deployment, ref: str) -> dict | None:
    """Carte « Rapport des DAGs » : pour l'environnement de l'écran (celui de l'étape sans choix), le dernier run suivi de
    chaque DAG et ce qu'il faut y regarder ; de là, un agent à lancer sur les DAGs à regarder, et les analyses déjà faites.
    Le rapport est calculé pour l'environnement que la carte retient (for_stack) : cockpit_card le fixe après coup."""
    return {"stacks": _test_stacks(), "stack": cockpit.airflow_env(cockpit.STAGES[cockpit.stage_index(d)]),
            "for_stack": lambda request, stack: {"lines": dag_report.lines(d, dag_watch.watches, dag_watch.report, stack)},
            "reports": _dag_reports(d)[:5], "kept": claude.kept_labels(dag_report.CATEGORY), "kept_for": dag_report.CATEGORY}


def _dags_creation_card(d: Deployment, ref: str) -> dict | None:
    """Carte « Créer des DAGs » : les ressources sans DAG à cocher, et la branche où les créer. ref : le jalon inté choisi
    dans la colonne Injections (MilestoneGroup.ref) : ses ressources à faire sont cochées d'avance et listées d'abord ;
    « tous » : rien n'est coché (un client peut avoir plus de cent ressources sans DAG)."""
    source = dag_source.status(dag_catalogue.CATALOGUE)
    missing = _missing_dags(d)
    group = cockpit.milestone_group(d, ref)
    wanted = set(group.to_inject) if group else set()
    missing = [r for r in missing if r in wanted] + [r for r in missing if r not in wanted]
    # Une création en route : sa barre prend la place du formulaire ; finie sans tous ses DAGs : il revient, avec la raison.
    builds = {r: b for r in missing if (b := _dag_build(d, [r]))}
    build = next((b for b in builds.values() if b.going), next(iter(builds.values()), None))
    return {"build": build, "build_names": [r for r, b in builds.items() if build and b.agent == build.agent],
            "missing": missing, "checked": wanted & set(missing), "milestone": group, "source": source, "proposed_branch": dag_creation.proposed_branch(d),
            "default_branch": dag_creation.default_branch(d, "", source.get("label", "")),
            "creation_problem": dag_creation.problem(d, missing[0], missing, source, False) if missing else "",
            "kept": claude.kept_labels(dag_creation.CATEGORY), "kept_for": dag_creation.CATEGORY}


def _test_stacks() -> list[str]:
    """Stacks proposées par le cockpit pour lancer un DAG : jamais la prod (elle se lance de l'onglet Injections, en tapant PROD)."""
    return [e for e in PADOA_ENVS if e != "prod"]


def _page_stack(request: Request, d: Deployment) -> str:
    """Environnement du cockpit pour ce client : le dernier choisi (bouton « Environnement » de l'écran du client, liste
    d'une carte, pastilles de « Tous les DAGs » : même choix gardé, dags.stack), sinon celui de l'étape du projet."""
    stacks = _test_stacks()
    wanted, staged = _views(request, "dags", "stack")["stack"], cockpit.airflow_env(cockpit.STAGES[cockpit.stage_index(d)])
    return next((s for s in (wanted, staged) if s in stacks), stacks[0])


@app.get("/deploiements/{slug}/dags", response_class=HTMLResponse)
def all_dags(request: Request, slug: str):
    """Page « Tous les DAGs » du cockpit : tous les DAGs du client au catalogue, à filtrer, à lancer seuls ou à la suite.
    stack=<stack> : celle de tous les lancements de la page, gardée (pastille « dags.stack ») ; sans choix, celle de l'étape
    du projet. L'interface d'avant garde son onglet Injections."""
    if not _in_cockpit(request):
        return RedirectResponse(f"/deploiements/{slug}/injections")
    d = _get(slug)
    request.state.current = d
    found = dag_page.entries(d, dag_watch.watches, airflow.last_runs)
    page = _render(request, "dags.html", f"/deploiements/{slug}", d=d, entries=found, facets=dag_page.facets(found), stacks=_test_stacks(),
                   ranks=dag_page.advised_ranks(found, dag_catalogue.dependencies()),
                   protected_branches=dag_creation.PROTECTED,
                   stack=_page_stack(request, d), source=dag_source.status(dag_catalogue.CATALOGUE),
                   max_steps=MAX_STEPS, airflow_read=any(e.airflow is not None for e in found))
    return page if d.archived else _remember(page, slug)


@app.get("/deploiements/{slug}/airflow/chargement", response_class=HTMLResponse)
def airflow_trouble(request: Request, slug: str):
    """Pourquoi des DAGs de ce client manquent dans Airflow (fichiers qui ne se lisent plus, client inactif…), ou dans la liste
    de Jarvis. Demandé par la page une fois affichée, puis toutes les 10 secondes : Airflow ne retarde pas l'écran."""
    d = _get(slug)
    trouble = airflow.trouble(d.orchestrator, [e.dag_id for e in dag_page.entries(d)])
    return templates.TemplateResponse(request, "_airflow_trouble.html", {
        "d": d, "trouble": trouble, "airflow_url": airflow.base_url,
        "catalogue_error": dag_source.status(dag_catalogue.CATALOGUE).get("error", "") if d.orchestrator else ""})


@app.get("/deploiements/{slug}/dags/etats")
def dag_states(slug: str):
    """État du dernier run de chaque DAG du client, relu par la page « Tous les DAGs » toutes les dix secondes :
    {dag_id: [état, d'où il vient]}."""
    return {e.dag_id: [e.state, e.state_note] for e in dag_page.entries(_get(slug), dag_watch.watches, airflow.last_runs)}


@app.get("/deploiements/{slug}/dags/detail", response_class=HTMLResponse)
def dag_detail(request: Request, slug: str, dag_id: str, stack: str = ""):
    """Panneau d'un DAG de la page « Tous les DAGs » : ses derniers runs suivis et son lancement seul."""
    d, stacks = _get(slug), _test_stacks()
    entry = next((e for e in dag_page.entries(d, dag_watch.watches, airflow.last_runs) if e.dag_id == dag_id), None)
    if entry is None:
        raise HTTPException(404, f"{dag_id} n'est pas un DAG de {d.client} dans le catalogue.")
    return templates.TemplateResponse(request, "_dag_detail.html", {
        "d": d, "e": entry, "stack": stack if stack in stacks else stacks[0], "runs_shown": dag_page.RUNS_SHOWN})


@app.post("/deploiements/{slug}/autorisations/oublier", response_class=HTMLResponse)
def kept_grants_forget(slug: str, sorte: str = Form(...)):
    """« Oublier » d'une carte du cockpit : ce que tu avais autorisé aux discussions de cette sorte (rapport des DAGs, création
    d'un DAG) n'est plus permis d'avance ; la prochaine redemande."""
    _get(slug)
    if sorte not in CLIENT_CATEGORIES:
        raise HTTPException(404, f"Sorte de discussion inconnue : {sorte}")
    claude.forget(sorte)
    return HTMLResponse('<p class="muted ck-kept">Oublié : la prochaine discussion redemandera.</p>')


ASKS_DONE_SHOWN = 45  # secondes pendant lesquelles une discussion finie reste annoncée dans le bandeau d'un client


def _progress(run) -> tuple[int, str]:
    """Où en est une discussion qui travaille : (nombre d'actions faites, la dernière), lus dans son journal."""
    steps = thread(run, claude.log(run))[-1].steps
    return len(steps), (steps[-1][1] if steps else "")


def _client_asks(d: Deployment, inline: bool = False, only: int = 0) -> dict:
    """Ce que montre le bandeau des autorisations d'un client (_cockpit_asks.html) : les demandes en attente dans les
    discussions que Jarvis a ouvertes à son sujet (rapport des DAGs, création d'un DAG), et celles qui travaillent encore.
    Une création de DAG n'y montre que ses demandes : son avancement est la barre de son bouton (_dag_build).
    inline : dans une carte plutôt qu'en haut de l'écran. only : celles d'un seul agent, dans sa conversation."""
    about = [r for r in claude.runs if r.about == d.slug and r.chat and only in (0, r.id)]
    chats = [r for r in about if r.running]
    waiting = [(r, asks) for r in chats if (asks := claude.pending(r))]
    asked = {r.id for r, _ in waiting}
    # Celles qui viennent de finir restent annoncées un instant (ASKS_DONE_SHOWN), puis le bandeau s'efface de lui-même.
    just_done = [r for r in about if not r.running and r.category != dag_creation.CATEGORY and r.ended_at and (datetime.now() - r.ended_at).total_seconds() < ASKS_DONE_SHOWN]
    return {"asks_waiting": waiting, "asks_working": [(r, _progress(r)) for r in chats if r.id not in asked and r.category != dag_creation.CATEGORY],
            "asks_done": just_done, "asks_inline": inline, "asks_of": only, "asks_live": bool(chats or just_done)}


def _discussion_opened(response: HTMLResponse, result: ActionResult) -> HTMLResponse:
    """Une discussion vient de s'ouvrir : les bandeaux des autorisations de la page se relisent tout de suite (ck-discussion)."""
    if result.ok:
        response.headers["HX-Trigger"] = "ck-discussion"
    return response


@app.get("/deploiements/{slug}/autorisations", response_class=HTMLResponse)
def client_asks(request: Request, slug: str, carte: bool = False, agent: int = 0):
    """Bandeau des autorisations que Claude attend au sujet de ce client, relu seul par la page tant qu'une discussion travaille."""
    d = _get(slug)
    return templates.TemplateResponse(request, "_cockpit_asks.html", {"d": d, **_client_asks(d, carte, agent)})


@app.post("/deploiements/{slug}/autorisations/{run_id}/{ask_id}", response_class=HTMLResponse)
def client_ask_answer(request: Request, slug: str, run_id: int, ask_id: str, choix: str = Form("non"), carte: bool = False, agent: int = 0):
    """Ta réponse à une autorisation, donnée sur la page du client : « oui » (retenu pour la suite, ces discussions ne
    redemandent pas la même chose) ou « non ». Le bandeau revient à jour ; une demande déjà partie ne change rien."""
    d, run = _get(slug), claude.get(run_id)
    if not run or run.about != d.slug:
        raise HTTPException(404, f"Aucune discussion #{run_id} au sujet de {d.client}.")
    claude.answer(run_id, ask_id, choix)
    return templates.TemplateResponse(request, "_cockpit_asks.html", {"d": d, **_client_asks(d, carte, agent)})


def _own_dag_id(d: Deployment, resource: str) -> str:
    """Le DAG que la fiche nomme pour cette ressource ; vide s'il n'y en a pas, ou si c'est celui d'un groupe."""
    named = next((r.dag_id for r in d.resources if r.name == resource), "") or ""
    return "" if any(c.groupe and c.dag_id == named for c in dag_catalogue.dags_for(d.orchestrator)) else named


def _has_dag(d: Deployment, resource: str) -> bool:
    """Elle a un DAG à elle : celui de son groupe ne compte pas, il injecte aussi les autres."""
    return bool(dag_catalogue.own_dags_for(d.orchestrator, [resource]) or _own_dag_id(d, resource))


BUILD_SETTLES_S = 5  # après la fin de l'agent, le temps que Jarvis en tire les conséquences (_creation_ended)
BUILD_READING_S = 90  # puis celui de relire le clone : au-delà, le DAG n'arrivera plus seul
BUILD_FAILED_SHOWN = timedelta(hours=1)  # une création finie sans DAG reste signalée ce temps-là sur son bouton
_clone_read = SimpleNamespace(lock=threading.Lock(), at=0.0)  # dernier relevé du clone demandé par un bouton qui se remplit


def _dag_created(d: Deployment, name: str) -> bool:
    if name.startswith(dag_creation.GROUP):
        return bool((group := _find_group(d, name.removeprefix(dag_creation.GROUP))) and group["dags"])
    return _has_dag(d, name)


def _dag_build(d: Deployment, names: list[str]) -> "dag_creation.Build | None":
    """Où en est la création des DAGs de ces ressources (ou de ce groupe), pour leur bouton ; None : rien en cours, ou c'est fait."""
    run = claude.get(max((_dag_builds.get((d.slug, n), 0) for n in names), default=0))
    if not run and len(names) == 1:  # Jarvis relancé entre-temps : la discussion qui travaille encore se reconnaît à son nom
        title = dag_creation.title(d, dag_creation.label(names[0]))
        run = next((r for r in claude.runs if r.running and r.about == d.slug and r.category == dag_creation.CATEGORY and r.title == clean_title(title)), None)
    if not run or all(_dag_created(d, n) for n in names):
        return None
    seconds = max(0, int((datetime.now() - (run.passage_started_at or run.started_at)).total_seconds()))
    if run.running:
        return dag_creation.Build("ask" if _agent_need(run) else "run", run.id, seconds)
    since = datetime.now() - (run.ended_at or datetime.now())
    source = dag_source.status(dag_catalogue.CATALOGUE)
    if since > BUILD_FAILED_SHOWN:
        return None
    if _agent_need(run):
        why = "Claude te pose une question avant d'ajouter le DAG."
    elif run.group == KO:
        why = f"Création non terminée ({run.status})."
    elif since.total_seconds() < BUILD_SETTLES_S:
        why = ""
    elif run.id in _creation_starts:
        why = "Claude a fini sans ajouter le DAG."
    elif source.get("error") and not source.get("running"):
        why = f"DAG ajouté, mais Jarvis n'arrive pas à relire ton clone : {source['error']}"
    else:
        why = "" if source.get("running") or since.total_seconds() < BUILD_READING_S else f"Le DAG n'apparaît pas sur la branche {source.get('label', '')} de ton clone."
    return dag_creation.Build("failed" if why else "run", run.id, seconds, why)


def _dag_born(d: Deployment, name: str) -> float | None:
    """La part de la barre déjà remplie, la première fois que « Lancer » prend sa place ; None ensuite, ou sans création.
    Le bouton et la liste se relisent chacun de leur côté : le premier des deux montre la transition."""
    if (d.slug, name) not in _dag_builds or not _dag_created(d, name):
        return None
    run = claude.get(_dag_builds.pop((d.slug, name)))
    return dag_creation.Build("run", run.id, int((datetime.now() - run.started_at).total_seconds())).filled if run else dag_creation.FILL[-1][1]


templates.env.globals |= {"dag_build": _dag_build, "dag_born": _dag_born}


def _read_clone_soon() -> None:
    """Relève le clone sans attendre le relevé de chaque minute ; une fois toutes les deux secondes au plus, quel que soit
    le nombre de boutons qui se remplissent (~300 ms de git). Rien pendant une relecture : elle finit par un relevé."""
    if dag_source.running:
        return
    with _clone_read.lock:
        if time.monotonic() - _clone_read.at < 2:
            return
        _clone_read.at = time.monotonic()
    dag_source.refresh()


def _launchable(d: Deployment, name: str) -> list[str]:
    """Les DAGs que lance le bouton d'une ressource ou d'un groupe : ceux de la sorte la plus complète (l'ETL s'il existe)."""
    if name.startswith(dag_creation.GROUP):
        return [c.dag_id for c in _find_group(d, name.removeprefix(dag_creation.GROUP))["dags"]][:1]
    own = dag_catalogue.own_dags_for(d.orchestrator, [name])
    return [c.dag_id for c in own if c.type == own[0].type] or [_own_dag_id(d, name)]


@app.get("/deploiements/{slug}/creation-dag", response_class=HTMLResponse)
def dag_build_button(request: Request, slug: str, nom: list[str] = Query(), lieu: str = "liste", etat: str = "", jalon: str = ""):
    """Le bouton d'un DAG en création, relu toutes les deux secondes : il se remplit (sans changement : 204, la barre continue
    seule), puis devient « Lancer ». lieu : « liste » (colonne triée), « colonnes » (affichage d'avant) ou « carte », où c'est
    la carte entière qui revient, prête à lancer. etat : celui affiché. jalon : celui de la carte « Créer des DAGs »."""
    d = _get(slug)
    build, created = _dag_build(d, nom), all(_dag_created(d, n) for n in nom)
    if build and build.going:
        _read_clone_soon()
        if build.state == etat:
            return Response(status_code=204)
    kind, ref = ("creer-dags", jalon or "tous") if len(nom) > 1 else ("groupe", nom[0].removeprefix(dag_creation.GROUP)) if nom[0].startswith(dag_creation.GROUP) else ("ressource", nom[0])
    if lieu == "carte" and not (build and build.going) and not (created and len(nom) > 1):
        return _whole_card(_card(request, d, kind, ref, born=created))
    born = _dag_born(d, nom[0])
    return templates.TemplateResponse(request, "_dag_build.html", {
        "d": d, "names": nom, "name": nom[0], "where": lieu, "build": build, "created": created, "card": cockpit.card_url(d.slug, kind, ref), "jalon": jalon,
        "dags": _launchable(d, nom[0]) if created and lieu == "liste" else [], "env": _page_stack(request, d), "label": ref,
        "filled": dag_creation.FILL[-1][1] if born is None else born})


def _missing_dags(d: Deployment) -> list[str]:
    """Ressources du client qu'aucun DAG du catalogue ne traite : celles dont la ligne propose « Créer le DAG »."""
    return [r for r in dag_report.resources(d) if not _has_dag(d, r)] if d.orchestrator else []


def _mappings(d: Deployment, resources: list[str]) -> dict:
    """Les mappings que lisent les transforms de ces ressources, pour le premier client orchestrator de la fiche : ce qui
    est prêt dans la feuille inversée, déjà dans le code ou sans onglet (dag_mappings.plan). problem : ce qui empêche de
    les lire ou de les écrire. Lit le clone tel qu'il est (quelques secondes pour une ressource pas encore relevée)."""
    source, known = dag_source.status(dag_catalogue.CATALOGUE), dag_report.resources(d)
    resources = [r for r in dict.fromkeys(resources) if r in known]
    context = {"customer": (d.orchestrator or [""])[0], "plans": [], "found": None, "report": {}, "source": source, "resources": resources}
    if not d.orchestrator:
        return {**context, "problem": f"{d.client} n'a pas de client orchestrator dans sa configuration : renseigne sa clé pour lire ses mappings."}
    if not source.get("local") or not source.get("label"):
        return {**context, "problem": "Jarvis lit le catalogue figé du dépôt, pas ton clone orchestrator : sans clone, pas de mappings à lire ni à écrire (réglage ORCHESTRATOR_DIR)."}
    repo, checkout = Path(source["repo"]), dag_source.current()
    report, problem = dag_mappings.read(repo, checkout.version if checkout else "", context["customer"], resources)
    problem = problem or dag_mappings.problem(report, context["customer"])
    found = dag_mappings.sheets(repo, context["customer"])
    plans = dag_mappings.plan(repo, report, found, resources) if not problem else []
    first: dict[str, str] = {}  # un mapping lu par plusieurs ressources n'est proposé qu'une fois, sous la première
    for p in plans:
        for line in p.lines:
            first.setdefault(line.name, p.resource)
    return {**context, "repo": repo, "report": report, "found": found, "plans": plans, "problem": problem, "first": first,
            "writable": any(line.state in (dag_mappings.READY, dag_mappings.NO_TAB) for p in plans for line in p.lines)}


def _write_mappings(d: Deployment, resources: list[str], chosen: "list[str] | None") -> tuple[str, str]:
    """Écrit dans le clone les mappings cochés de ces ressources : (ce qui a été écrit, "") ou ("", ce qui l'empêche). chosen
    None : ceux que la carte « Créer des DAGs » coche d'avance ; ("", "") s'il n'y en a aucun."""
    m = _mappings(d, resources)
    if m["problem"]:
        return "", m["problem"]
    if chosen is None:
        chosen = [line.name for p in m["plans"] for line in p.lines if dag_mappings.preselected(line, m["found"])]
        if not chosen:
            return "", ""
    return dag_mappings.write(m["repo"], m["report"], m["found"], m["plans"], set(chosen))


@app.get("/deploiements/{slug}/mappings", response_class=HTMLResponse)
def dag_mappings_view(request: Request, slug: str, ressource: list[str] = Query(default=[]), seule: bool = False,
                      vu: list[str] = Query(default=[]), mapping: list[str] = Query(default=[])):
    """Les mappings des ressources cochées, relus à chaque coche dans la carte « Créer des DAGs » (vu et mapping : les
    cases déjà montrées et celles qui sont cochées, pour qu'une case décochée le reste) ; seule : la partie « Mappings »
    de la carte d'une ressource, avec son propre bouton."""
    d = _get(slug)
    return templates.TemplateResponse(request, "_dag_mappings.html", {"d": d, "fiche": f"/deploiements/{d.slug}", "alone": seule,
                                                                         "states": dag_mappings, "unchecked": set(vu) - set(mapping),
                                                                         **_mappings(d, ressource)})


@app.post("/deploiements/{slug}/mappings", response_class=HTMLResponse)
def dag_mappings_write(request: Request, slug: str, ressource: list[str] = Form(default=[]), mapping: list[str] = Form(default=[])):
    """Écrit les mappings cochés d'une ressource qui a déjà son DAG, là où se trouve le clone (jamais sur une branche
    principale). Rien n'est commité."""
    d = _get(slug)
    checkout = dag_source.current()  # la branche où se trouve le clone maintenant, pas celle du dernier catalogue
    branch = checkout.label if checkout else dag_source.status(dag_catalogue.CATALOGUE).get("label", "")
    if branch in dag_creation.PROTECTED:
        return _result(request, ActionResult(False, f"Ton clone orchestrator est sur {branch} : place-le d'abord sur une branche à toi, les mappings s'écrivent là où il se trouve.", simulated=False))
    done, problem = _write_mappings(d, ressource, mapping) if mapping else ("", "Coche au moins un mapping.")
    return _result(request, ActionResult(not problem, problem or f"Mappings écrits sur la branche {branch} de ton clone orchestrator : {done}. Rien n'est commité.", simulated=False))


@dataclasses.dataclass
class _Creation:
    """Une création de DAG en cours : sa branche, le client, ses ressources, les fichiers tels qu'ils étaient avant que
    Jarvis y touche, et les mappings tels qu'il vient de les écrire (une retouche faite ensuite n'est pas de lui)."""
    branch: str
    d: Deployment
    resources: list[str]
    before: dict[str, "bytes | None"]
    written: dict[str, "bytes | None"]


def _customer(d: Deployment) -> str:
    """Nom du client dans l'orchestrator, pour les titres de commit et de PR."""
    return (d.orchestrator or [d.slug])[0]


def _own_mappings(repo: Path, d: Deployment) -> list[str]:
    """Les fichiers de mappings propres au client dans le clone : là où Jarvis écrit ceux d'un DAG qu'il crée."""
    return [f for f in branch_pr.listed(repo, "src/mappings") if not dag_repair.shared([f], d.orchestrator)]


def _creation_ended(run) -> None:
    """Fin d'une création de DAG : sa déclaration et ses mappings sont commités sur la PR de la branche, sans ce que la
    personne a en cours dans les mêmes fichiers. Un agent arrêté ou en échec n'envoie rien. Tant que la déclaration n'a pas
    changé (Claude a posé une question), le relevé est gardé pour le passage suivant de la discussion."""
    start = _creation_starts.get(run.id)
    if not start or run.group == KO:
        return
    after = {**start.written, **branch_pr.read(claude.orchestrator_dir, [dag_creation.DECLARATIONS])}
    if after[dag_creation.DECLARATIONS] == start.before[dag_creation.DECLARATIONS]:
        return  # pas de DAG ajouté : des mappings seuls ne partent pas
    if not _creation_starts.pop(run.id, None):
        return  # la même fin, vue deux fois
    message = f"[FEAT]({_customer(start.d)}) DAG : {', '.join(start.resources)}"
    others = [s for s in _creation_starts.values() if s.branch == start.branch]

    def commit(repo: Path) -> bool:
        done = branch_pr.commit_part(repo, start.branch, start.before, after, message)
        if dag_creation.DECLARATIONS in done:  # désormais commitée, cette déclaration n'est plus « en cours » pour les créations d'à côté
            for other in others:
                other.before[dag_creation.DECLARATIONS] = after[dag_creation.DECLARATIONS]
        return bool(done)
    branch_prs.update_later(start.branch, start.d.slug, _customer(start.d), commit)


@dataclasses.dataclass
class _Opened:
    """Une création de DAG demandée : ce qu'on en dit, les noms créés (_dag_builds) et ce que Jarvis a changé dans le clone."""
    result: ActionResult
    names: list[str] = dataclasses.field(default_factory=list)
    said: str = ""
    trouble: bool = False  # des mappings n'ont pas pu être écrits


def _open_creation(d: Deployment, names: list[str], branche: str, mappings: bool = False, mapping: "list[str] | None" = None) -> _Opened:
    """Ouvre une seule discussion Claude qui ajoute ces DAGs manquants (names : des ressources, des groupes : dag_creation.GROUP + clé), dans le clone de l'orchestrator, sur
    la branche choisie dans la carte : Jarvis la crée à partir de celle où se trouve le clone, ou s'y place si elle existe ;
    vide, ou le nom de la branche actuelle : le clone reste où il est. Claude ne committe pas : à sa fin, Jarvis envoie le
    DAG sur la PR de la branche (_creation_ended). mappings : Jarvis écrit
    d'abord, sur cette branche, les mappings cochés (mapping ; None : ceux qui sont prêts) des ressources ; un échec est dit, sans
    empêcher les DAGs."""
    source, names = dag_source.status(dag_catalogue.CATALOGUE), list(dict.fromkeys(names))
    problem = next(filter(None, (_creation_problem(d, n) for n in names)), "") if names else "Coche au moins une ressource."
    if problem:
        return _Opened(ActionResult(False, problem, simulated=False))
    if (going := [dag_creation.label(n) for n in names if _being_created(d, n)]):
        return _Opened(ActionResult(False, f"Création déjà en cours : {', '.join(going)}.", simulated=False))
    resources, labels = [n for n in names if not n.startswith(dag_creation.GROUP)], list(map(dag_creation.label, names))
    groups = [_find_group(d, n.removeprefix(dag_creation.GROUP)) for n in names if n.startswith(dag_creation.GROUP)]
    checkout = dag_source.current()  # où est vraiment le clone : le catalogue peut dater d'une autre branche
    here = checkout.label if checkout else source["label"]
    branch = branche.strip() or here
    repo = Path(source.get("repo") or "")
    busy = _clone_edited() or (_branch_busy() if branch != here and branch not in dag_creation.PROTECTED else "")
    where, problem = ("", f"Pas maintenant : {busy}.") if busy else dag_creation.place_on_branch(repo, branch, here)
    if problem:
        return _Opened(ActionResult(False, problem, simulated=False))
    commit = source["commit"] if branch == here == source["label"] else dag_creation.head(repo) or source["commit"]  # une branche rejointe a le sien
    writing = bool(mappings and resources and mapping != [])
    before = branch_pr.read(repo, [dag_creation.DECLARATIONS, *(_own_mappings(repo, d) if writing else [])])
    done, trouble = _write_mappings(d, resources, mapping) if writing else ("", "")
    written = branch_pr.read(repo, _own_mappings(repo, d)) if done else {}
    wrote = f" Mappings : {done}." if done else f" Mappings non écrits : {trouble}" if trouble else ""
    result = claude.launch_about(dag_creation.brief(d, resources, branch, commit, bool(done), groups), dag_creation.title(d, labels), d.slug, dag_creation.CATEGORY)
    if result.ok and result.run_id:
        _creation_starts[int(result.run_id)] = _Creation(branch, d, labels, before, {f: c for f, c in written.items() if c != before.get(f)})
        if (run := claude.get(int(result.run_id))) and not run.running:  # déjà fini : sa fin est passée avant cette ligne
            _creation_ended(run)
    # Ce qui a changé dans le clone est dit, que la discussion ait pu s'ouvrir ou non.
    moved = f" Ton clone orchestrator est maintenant {where}." if branch != here else ""
    if not result.ok:
        return _Opened(ActionResult(False, f"{result.message}{moved}{wrote}", result.simulated))
    _dag_builds.update({(d.slug, n): int(result.run_id or 0) for n in names})
    return _Opened(result, names, f"{moved}{wrote}".strip(), bool(trouble))


def _create_dags(request: Request, d: Deployment, names: list[str], branche: str, mappings: bool = False,
                 mapping: "list[str] | None" = None, jalon: str = "") -> HTMLResponse:
    """Crée ces DAGs depuis leur carte (_open_creation). jalon : celui de la carte, à lancer ensuite."""
    opened = _open_creation(d, names, branche, mappings, mapping)
    if not opened.result.ok:
        return _result(request, opened.result)
    # Le bouton du formulaire se remplit à sa place, et ceux de l'écran, derrière la carte, avec lui (évènement ck-creation).
    return templates.TemplateResponse(request, "_dag_build.html", {
        "d": d, "names": opened.names, "where": "carte", "build": dag_creation.Build("run", int(opened.result.run_id or 0)), "jalon": jalon, "said": opened.said, "trouble": opened.trouble},
        headers={"HX-Retarget": "find button[type=submit]", "HX-Reswap": "outerHTML",
                 "HX-Trigger": _creation_event(opened.names)})


def _creation_event(names: list[str]) -> str:
    """Les évènements d'une création qui part : les boutons « Créer le DAG » de l'écran se remplissent (ck-creation)."""
    return json.dumps({"ck-discussion": "", "ck-creation": {"noms": names}})


CREATION_POLL_S = 3  # un enchaînement regarde où en sont les DAGs qu'il attend
LOADING_S = 10 * 60  # Airflow relit ses fichiers toutes les 30 s environ : au-delà de ce délai, il ne chargera pas ces DAGs seul


def _follow_creation(chain) -> None:
    for name in chain.creating.creates:  # Jarvis relancé : la création se retrouve par son agent
        _dag_builds.setdefault((chain.slug, name), chain.creating.creator)
    threading.Thread(target=_await_creation, args=(chain.id,), name=f"jarvis-creation-{chain.id}", daemon=True).start()


def _await_creation(chain_id: int) -> None:
    """Attend que les DAGs d'un enchaînement soient créés, lus dans le clone et chargés par Airflow, puis lance la suite, remise
    dans l'ordre avec eux. S'il en manque un, rien ne part : l'enchaînement s'arrête en disant pourquoi."""
    loading_since = None
    while (chain := dag_chains.get(chain_id)) and (step := chain.creating):
        try:
            d = fiches.get_deployment(chain.slug)
            if not d:
                return dag_chains.created(chain_id, why="fiche du client introuvable")
            wait, why = _creation_state(d, step)
            there = [x for n in step.creates if _dag_created(d, n) for x in _launchable(d, n)]
            if not wait and not why:
                loading_since = loading_since or time.monotonic()
                wait, why = _loading_state(d, there, time.monotonic() - loading_since)
                why = why or ("" if wait else step.hold)
            if not wait:
                dags = _advised(d, chain.padoa_env, [*(s.dag_id for s in chain.steps if not s.creates), *there])
                return dag_chains.created(chain_id, [Step(x) for x in dags] if why else _with_waits(d, chain.padoa_env, dags), why)
            step.message = wait
        except Exception as e:  # noqa: BLE001 : un enchaînement n'attend jamais pour rien, sans le dire
            log.exception("enchaînement #%s : suivi de la création impossible", chain_id)
            return dag_chains.created(chain_id, why=f"Jarvis n'a pas pu suivre la création ({type(e).__name__})")
        time.sleep(CREATION_POLL_S)


def _creation_state(d: Deployment, step) -> tuple[str, str]:
    """(ce qu'on attend encore, ce qui a échoué) d'une création ; deux vides : tous ses DAGs sont au catalogue."""
    run = claude.get(step.creator)
    if run and run.running:  # même si tous y sont déjà : il modifie encore le clone, que l'Airflow local exécute
        return ("Claude attend ton autorisation" if _agent_need(run) else "Claude les ajoute dans ton clone"), ""
    missing = [n for n in step.creates if not _dag_created(d, n)]
    if not missing:
        return "", ""
    _read_clone_soon()
    build = _dag_build(d, missing)
    if build and build.going:
        return "Jarvis relit ton clone", ""
    if run and _agent_need(run):
        return "Claude te pose une question", ""
    return "", f"{', '.join(map(dag_creation.label, missing))} : {build.why if build else 'la création ne répond plus.'}"


def _loading_state(d: Deployment, dag_ids: list[str], waited: float) -> tuple[str, str]:
    """(ce qu'on attend encore, ce qui bloque) : Airflow a-t-il chargé ces DAGs tout juste créés ? Un Airflow qui ne répond pas
    ne fait pas attendre : le lancement dira pourquoi il est refusé."""
    trouble = airflow.trouble(d.orchestrator, [e.dag_id for e in dag_page.entries(d)])  # la même question que l'écran : une seule lecture d'Airflow, gardée
    missing = [x for x in trouble.missing if x in dag_ids] if trouble else []
    if not missing:
        return "", ""
    if set(trouble.inactive) >= set(d.orchestrator):
        return "", f"DAGs créés, mais {', '.join(trouble.inactive)} n'est pas dans les clients actifs d'Airflow."
    if waited > LOADING_S:
        return "", f"DAGs créés, mais Airflow ne charge pas {', '.join(missing)}."
    return "Airflow charge les nouveaux DAGs", ""


def _advised(d: Deployment, stack: str, dag_ids: list[str]) -> list[str]:
    """Ces DAGs dans l'ordre conseillé (dag_page.launch_order) ; un DAG hors du catalogue reste à la fin."""
    states = next_steps.dag_states(d, dag_watch.watches, airflow.last_runs, stack)
    ordered = [e.dag_id for e in dag_page.launch_order([e for x, e in states.items() if x in dag_ids], dag_catalogue.dependencies())]
    return list(dict.fromkeys([*ordered, *dag_ids]))


@app.post("/deploiements/{slug}/creer-dag/{resource}", response_class=HTMLResponse)
def dag_creation_start(request: Request, slug: str, resource: str, branche: str = Form(""), mappings: bool = Form(False),
                       mapping: list[str] = Form(default=[])):
    """Crée le DAG manquant d'une ressource (bouton de sa carte) : voir _create_dags."""
    return _create_dags(request, _get(slug), [resource], branche, mappings, mapping)


@app.post("/deploiements/{slug}/creer-dag-groupe/{key}", response_class=HTMLResponse)
def group_dag_creation_start(request: Request, slug: str, key: str, branche: str = Form("")):
    """Crée le DAG d'un groupe de ressources (bouton de sa carte) : voir _create_dags."""
    return _create_dags(request, _get(slug), [dag_creation.GROUP + key], branche)


@app.post("/deploiements/{slug}/creer-dags", response_class=HTMLResponse)
def dags_creation_start(request: Request, slug: str, ressource: list[str] = Form(default=[]), branche: str = Form(""),
                        mappings: bool = Form(False), mapping: list[str] = Form(default=[]), jalon: str = Form("")):
    """Crée d'un coup les DAGs manquants des ressources cochées (carte « Créer les DAGs ») : une seule discussion, une seule branche."""
    return _create_dags(request, _get(slug), ressource, branche, mappings, mapping, jalon=jalon)


_report_starting = threading.Lock()  # préparer un rapport prend quelques secondes : un second clic attend, puis voit le premier


@app.post("/deploiements/{slug}/rapport-dags", response_class=HTMLResponse)
def dag_report_start(request: Request, slug: str, padoa_env: str = Form(...)):
    """Lance un agent (une discussion Claude, dans le clone de l'orchestrator) sur les DAGs à regarder du rapport de cet
    environnement : il lit leurs rapports de fin et le code, puis propose une cause et une solution. Il ne modifie rien et
    ne lance rien ; seule la lecture des rapports de fin de Jarvis lui est permise d'avance."""
    d = _get(slug)
    if padoa_env not in _test_stacks():
        return _result(request, ActionResult(False, f"Environnement inconnu : {padoa_env}", simulated=False))
    problems = [l for l in dag_report.lines(d, dag_watch.watches, dag_watch.report, padoa_env) if l.problem]
    if not problems:
        return _result(request, ActionResult(False, f"Rien à analyser sur {padoa_env} : aucun run suivi n'y a d'erreur ni d'incohérence.", simulated=False))
    with _report_starting:
        result = _start_dag_report(d, padoa_env, problems)
    return _discussion_opened(_result(request, result), result)


_solution_starting = threading.Lock()  # préparer les fiches prend jusqu'à quelques minutes : un second clic attend, puis voit le premier


@app.post("/deploiements/{slug}/solution", response_class=HTMLResponse)
def dag_solution_start(request: Request, slug: str, suivis: str = Form(...), origine: str = Form("")):
    """« Proposer une solution » : un agent lit la fiche d'erreur et le rapport de fin masqués de ces runs en échec (un run,
    les DAGs en échec d'un groupe ou d'un enchaînement), puis le code, et propose une cause et une solution. Il ne modifie
    rien et ne lance rien (dag_solution.py)."""
    d = _get(slug)
    ids = [int(x) for x in suivis.split(",") if x.strip().isdecimal()]
    watches = [w for w in (dag_watch.get(i) for i in dict.fromkeys(ids)) if w and w.slug == d.slug and dag_solution.failed(w)]
    if not watches:
        return _result(request, ActionResult(False, "Aucun run fini en erreur à analyser : relance la page, il a peut-être été relancé depuis.", simulated=False))
    watches = watches[:dag_solution.MAX_RUNS]
    title = dag_solution.title(d, watches)
    with _solution_starting:
        if working := next((r for r in claude.runs if r.running and r.about == d.slug and r.category == dag_solution.CATEGORY and r.title == title), None):
            return _result(request, ActionResult(False, f"Un agent cherche déjà une solution pour ces erreurs (#{working.id}) : il est dans « En cours ».", simulated=False))
        repo = claude.orchestrator_dir
        with ThreadPoolExecutor(max_workers=4) as pool:  # une fiche par run : lecture des logs par l'API d'Airflow, puis masquage
            prepared = list(pool.map(lambda w: dag_repair.prepare(w.dag_id, w.run_id, repo, dag_watch.state_dir, dag_watch.airflow_env), watches))
        items = [(w, sheet, report) for w, (sheet, report) in zip(watches, prepared)]
        result = claude.launch_about(dag_solution.brief(d, items, origine.strip()[:80]), title, d.slug, dag_solution.CATEGORY,
                                     dag_report.read_grants(dag_watch.state_dir / dag_errors.MASKED))
    if result.ok:
        missing = sum(1 for _, sheet, _ in items if not sheet)
        result = ActionResult(True, f"Agent lancé sur {len(items)} run(s) en échec : il lit leurs fiches d'erreur masquées et le code, sans rien modifier, "
                                    "puis propose une cause et une solution. Suis-le dans « En cours »."
                                    + (f" {missing} fiche(s) n'ont pas pu être écrites : il le dira." if missing else ""), result.simulated, result.run_id)
    return _discussion_opened(_result(request, result), result)


def _start_dag_report(d: Deployment, padoa_env: str, problems: list) -> ActionResult:
    """Ouvre la discussion du rapport, sauf si une autre travaille déjà pour ce client (double clic, autre onglet)."""
    if working := next((r for r in claude.runs if r.running and r.about == d.slug and r.category == dag_report.CATEGORY), None):
        return ActionResult(False, f"Un agent analyse déjà les DAGs de {d.client} (#{working.id}) : attends sa fin, il est dans « En cours ».", simulated=False)
    # Les rapports de fin recopient des morceaux de log (blocs du cleaner, valeurs de mapping) : l'agent n'en lit que la
    # version masquée (log_mask), écrite à part. Un rapport qui n'a pas pu être masqué ne lui est pas donné.
    vocabulary = log_mask.vocabulary(claude.orchestrator_dir, dag_watch.state_dir / "vocabulaire.json")
    masked = {l.watch.id: path for l in problems
              if dag_errors.mask_report(dag_watch.report_path(l.watch), (path := dag_errors.masked_report_path(dag_watch.state_dir, l.watch.dag_id, l.watch.run_id)), vocabulary)}
    result = claude.launch_about(dag_report.brief(d, padoa_env, problems, lambda w: masked.get(w.id)), dag_report.title(d, padoa_env), d.slug,
                                 dag_report.CATEGORY, dag_report.read_grants(dag_watch.state_dir / dag_errors.MASKED))
    if result.ok:
        result = ActionResult(True, f"Agent lancé sur {len(problems)} DAG(s) de {padoa_env} : il lit leurs rapports de fin masqués et le code, sans rien modifier. "
                                    "Suis-le dans « En cours » : il y est mis en avant s'il attend une autorisation ou une réponse. "
                                    "Son analyse arrive ensuite dans cette carte.", result.simulated, result.run_id)
    return result


def _whole_card(response: HTMLResponse) -> HTMLResponse:
    """La réponse remplace toute la carte d'où vient la demande."""
    response.headers.update({"HX-Retarget": "closest .ck-card", "HX-Reswap": "outerHTML"})
    return response


@app.post("/deploiements/{slug}/agents/{run_id}/message", response_class=HTMLResponse)
def client_agent_message(request: Request, slug: str, run_id: int, message: str = Form(""), tour: int = Form(0)):
    """Ce que tu écris à un agent lancé depuis l'écran de ce client (carte de l'agent) : la réponse à sa question, ou une
    précision. Il repart avec, dans la même session ; ton message et sa réponse en cours s'ajoutent
    à la conversation, après les messages que la page montre déjà (tour), même si l'échange a avancé ailleurs."""
    d = _get(slug)
    run = claude.find(run_id)
    if not run or run.about != d.slug or not run.chat or run.category not in CLIENT_CATEGORIES:
        raise HTTPException(404, f"Agent inconnu pour {d.client} : {run_id}")
    result = claude.say(run_id, message)
    if not result.ok:  # le refus se lit sous le champ, où ton message est resté
        response = _result(request, result)
        response.headers.update({"HX-Retarget": f"#ck-chat-out-{run_id}", "HX-Reswap": "innerHTML"})
        return response
    return _discussion_opened(_agent_news(request, d, run, max(tour, 0), sent=message != sql_proposals.ASK), result)


def _agent_news(request: Request, d: Deployment, run, first: int, sent: bool = False) -> HTMLResponse:
    """Les messages d'un agent à partir de first, et ce qu'ils changent autour. sent : ce que tu avais écrit vient de partir, le champ se vide."""
    return templates.TemplateResponse(request, "_agent_news.html", {"fiche": f"/deploiements/{d.slug}", "d": d, "sent": sent, **_agent_chat(d, run, first),
                                                                    **_client_asks(d, inline=True, only=run.id)})


@app.get("/deploiements/{slug}/agents/{run_id}/direct", response_class=HTMLResponse)
def client_agent_live(request: Request, slug: str, run_id: int, tour: int = 0, besoin: str = ""):
    """Le message d'un agent au travail (tour), relu toutes les deux secondes par sa carte, jusqu'à sa réponse. Tant qu'il attend
    la même autorisation, rien ne bouge : on est peut-être en train de la lire."""
    d, run = _agent_of(slug, run_id)
    if besoin == "autorisation" == _agent_need(run):
        return Response(status_code=204)
    return _agent_news(request, d, run, max(tour, 0))


def _agent_of(slug: str, run_id: int) -> tuple:
    """(client, agent) : un de ses agents, ou une discussion à son sujet, archivé ou non."""
    d, run = _get(slug), claude.find(run_id)
    if not run or d.slug not in (run.slug, run.about):
        raise HTTPException(404, f"Agent inconnu pour {d.client} : {run_id}")
    return d, run


@app.post("/deploiements/{slug}/agents/{run_id}/requete", response_class=HTMLResponse)
def agent_query(request: Request, slug: str, run_id: int, sql: str = Form("")):
    """« Lancer en base » : une requête proposée par un agent, relue et lancée par la personne (_person_query)."""
    if not _from_jarvis(request):
        raise HTTPException(403, "Une requête se lance d'un clic, dans la page de Jarvis.")
    d, _ = _agent_of(slug, run_id)
    return _person_query(request, d, sql)


def _person_query(request: Request, d: Deployment, sql: str) -> HTMLResponse:
    """Une lecture de la base source du client, montrée à la seule personne qui a cliqué : la page de Jarvis est exigée par
    l'appelant, une demande qui vient d'un agent est refusée quoi qu'elle annonce (who_asks), et le résultat n'est ni gardé, ni journalisé, ni mis en cache."""
    if request.client and who_asks.an_agent(request.client.port, request.scope["server"][1], {r.pid for r in claude.runs if r.running and r.pid}):
        raise HTTPException(403, "Un agent ne lance pas de requête en base : elle se lance d'un clic, dans la page de Jarvis.")
    config = client_config.load(d.slug)
    answer = databases.ask(config, lambda: airflow.source_database(_customer(d)), sql) if config else client_db.Answer("Client sans configuration.")
    return templates.TemplateResponse(request, "_repair_check.html", {"answer": answer}, headers={"Cache-Control": "no-store"})


def _watch_card(d: Deployment, ref: str) -> dict | None:
    """Carte d'un suivi de DAG. chain : l'enchaînement dont ce run était une étape ; stopped_here : il s'est arrêté sur lui,
    et la carte propose de le continuer."""
    watch = dag_watch.get(int(ref)) if ref.isdecimal() else None
    if not watch or watch.slug != d.slug:
        return None
    # plusieurs enchaînements peuvent attendre ce run : d'abord celui qui l'a lancé, puis un qui attend une suite
    found = [(c, s) for c in dag_chains.chains for s in c.steps if s.watch_id == watch.id]
    chain, step = min(found, key=lambda x: (x[1].adopted, not x[0].resumable), default=(None, None))
    can_rerun = not watch.running and watch.padoa_env in _test_stacks()
    return {**_follow_context(watch), "item": watch, "can_rerun": can_rerun, "can_relaunch": can_rerun and dag_catalogue.known_dag(d.orchestrator, watch.dag_id),
            "chain": chain,
            "stopped_here": bool(chain and chain.stopped_step is step and (chain.resumable or chain.rerunnable))}


def _repair_tickets(d: Deployment, dag_id: str) -> list:
    """Les cartes d'injection de Notion des ressources de ce DAG, celles qui restent à faire d'abord."""
    resources = _dag_resources(d, dag_id)
    return sorted((a for a in d.injection_cards if a.notion_url and resources & set(a.resources)), key=lambda a: a.group == DONE)


def _raise_text(repair) -> str:
    """Le texte proposé pour la carte Notion ; la personne le relit et le change avant de l'envoyer."""
    return "\n".join([f"Problème relevé par Jarvis sur le DAG {repair.dag_id} ({repair.padoa_env}) : {repair.issue or 'erreur à la fin du run'}.",
                      f"Cause, d'après l'analyse : {repair.note}.", "Aucune modification du code n'est gardée pour l'instant."])


def _repair_report(run) -> str:
    """Le compte rendu qui porte sa dernière conclusion : un passage de simple réponse, ou interrompu, ne le remplace pas."""
    told = (text for text in (run.summary, *(p.get("summary") for p in reversed(run.passages))) if dag_repair.concluded(text))
    return report_of(next(told, run.summary))


def _repair_section(request: Request, d: Deployment, agent: int, result: ActionResult | None = None, base_ask: dict | None = None) -> HTMLResponse:
    """La partie du rapport de cette réparation, seule ; result : ce que vient de donner une action ; base_ask : la base du
    client à ouvrir avant de lancer (_base_first). Tant que son agent
    travaille, elle se relit seule, et le bandeau de ses autorisations avec elle."""
    context = _repairs_card(d, "")
    row, before = next(x for x in context["repaired"] if agent in {r.repair.agent for r in (x[0], *x[1])})
    response = templates.TemplateResponse(request, "_repair.html", {**context, "d": d, "fiche": f"/deploiements/{d.slug}", "row": row, "before": before,
                                                                         "result": result if result and result.message else None, "base_ask": base_ask})
    return _discussion_opened(response, result) if result else response


@app.get("/deploiements/{slug}/reparations/{agent}", response_class=HTMLResponse)
def repair_section(request: Request, slug: str, agent: int):
    """Relue par le rapport ouvert tant que l'agent travaille : rien de neuf (204), puis la réparation à jour."""
    d, _ = _repair_of(slug, agent)
    run = claude.get(agent)
    return Response(status_code=204) if run and run.running else _repair_section(request, d, agent)


def _repairs_card(d: Deployment, ref: str) -> dict | None:
    """Carte « Rapport des réparations » : par DAG, d'où venait l'erreur, ce qui a changé et ce qu'a donné la relance."""
    return {"repaired": repairs.by_dag(_repair_rows(d.slug)), "reports": {r.id: _repair_report(r) for r in [*claude.archived(), *claude.runs] if r.category == dag_repair.CATEGORY},
            "working": {r.id for r in claude.runs if r.running}, "asking": _asking, "repair_tickets": lambda r: _repair_tickets(d, r.dag_id), "raise_text": _raise_text,
            "kept": _kept(dag_repair.CATEGORY), "kept_for": dag_repair.CATEGORY,
            "commits_of": lambda r: dag_repair.titles(claude.orchestrator_dir, r.commits), "patch_of": lambda r: dag_repair.patch(claude.orchestrator_dir, r.commits)}


@app.post("/deploiements/{slug}/reparations/{agent}/relancer", response_class=HTMLResponse)
def repair_verify(request: Request, sent: Sent, slug: str, agent: int, base: str = Form("")):
    """« Lancer le DAG » : celui d'une réparation, une fois sa cause réglée (dans le code ou ailleurs)."""
    d, repair = _repair_of(slug, agent)
    if base and (waiting := _base_answer(request, d, base, sent)):
        return waiting
    if not base and (ask := _base_first(request, d, base, sent)):
        return _repair_section(request, d, agent, base_ask=ask)
    refusal = _runs_already(repair.dag_id, repair.padoa_env)  # dit à qui a cliqué, sans rien noter sur la réparation
    result = ActionResult(*((False, refusal) if refusal else _verify_repair(repair, without_base=base == WITHOUT_BASE)), simulated=False)
    # venu du bloc, le résultat prend sa place seul : la partie, elle, garde la requête ou le commentaire en cours de frappe
    return _result(request, result) if base else _repair_section(request, d, agent, result)


def _repair_of(slug: str, agent: int) -> tuple:
    d, repair = _get(slug), repair_log.get(agent)
    if not repair or repair.slug != d.slug:
        raise HTTPException(404, f"Réparation inconnue pour {d.client} : {agent}")
    return d, repair


def _clicked_repair(request: Request, slug: str, agent: int) -> tuple:
    """La même, pour ce que seule la personne décide : d'un clic dans la page de Jarvis, jamais par un script ou un agent."""
    if not _from_jarvis(request):
        raise HTTPException(403, "Cela se décide d'un clic, dans la page de Jarvis.")
    return _repair_of(slug, agent)


def _said(request: Request, ok: bool, message: str) -> HTMLResponse:
    return _result(request, ActionResult(ok, message, simulated=False))


@app.post("/deploiements/{slug}/reparations/{agent}/verifier", response_class=HTMLResponse)
def repair_check(request: Request, slug: str, agent: int, sql: str = Form("")):
    """Une vérification SQL du rapport des réparations, lancée par la personne (_person_query)."""
    d, _ = _clicked_repair(request, slug, agent)
    return _person_query(request, d, sql)


@app.post("/deploiements/{slug}/reparations/{agent}/requetes", response_class=HTMLResponse)
def repair_ask_checks(request: Request, slug: str, agent: int):
    """Demande à l'agent les requêtes qui prouvent sa cause. Il les écrit, il ne les lance pas."""
    d, repair = _clicked_repair(request, slug, agent)
    result = _ask_checks(repair)
    result = ActionResult(True, "") if result.ok else result  # la partie dit déjà qu'il écrit ses requêtes
    return _repair_section(request, d, agent, result)


@app.post("/deploiements/{slug}/reparations/{agent}/valider", response_class=HTMLResponse)
def repair_accept(request: Request, slug: str, agent: int):
    """La personne valide la correction. Déjà commitée : elle part sur la PR de la branche et le DAG est relancé. Sinon l'agent
    l'applique et la committe, puis la même suite vient seule (_followup_ended)."""
    d, repair = _clicked_repair(request, slug, agent)
    if not repair.committed:
        if busy := _clone_edited(but=agent):
            return _repair_section(request, d, agent, ActionResult(False, f"Pas maintenant : {busy}."))
        result = claude.say(agent, dag_repair.APPLY)
        said = "L'agent applique la correction. Ensuite, Jarvis l'envoie sur la PR de la branche et relance le DAG." if result.ok else result.message
        return _repair_section(request, d, agent, ActionResult(result.ok, said))
    if (why := dag_repair.revert_problem(claude.orchestrator_dir, repair.branch, repair.commits)):
        return _repair_section(request, d, agent, ActionResult(False, f"Correction pas envoyée : {why}."))
    repair_log.validate(repair)
    branch_prs.update_later(repair.branch, d.slug, _customer(d))
    ok, message = _verify_repair(repair)
    return _repair_section(request, d, agent, ActionResult(ok, f"Correction validée, envoyée sur la PR de {repair.branch}. {message}"))


def _drop_problem(repair, commits: list[str]) -> str:
    """Ce qui empêche de retirer ces commits du clone maintenant ("" : rien, ou rien à retirer)."""
    return (_branch_busy() or dag_repair.revert_problem(claude.orchestrator_dir, repair.branch, commits)) if commits else ""


@app.post("/deploiements/{slug}/reparations/{agent}/remonter", response_class=HTMLResponse)
def repair_raise(request: Request, slug: str, agent: int, carte: str = Form(""), texte: str = Form(""), retirer: list[str] = Form([])):
    """La personne remonte le problème : son texte part en commentaire sur la carte Notion, puis les commits qu'elle a laissés
    cochés (retirer) sont annulés dans le clone. Rien n'est retiré tant que Notion n'a pas confirmé."""
    d, repair = _clicked_repair(request, slug, agent)
    ticket, texte, repo = next((a for a in _repair_tickets(d, repair.dag_id) if a.ref == carte), None), texte.strip(), claude.orchestrator_dir
    commits = [c for c in repair.commits if c in retirer]
    if not ticket or not texte:
        return _said(request, False, "Choisis la carte Notion et écris le problème.")
    if why := _drop_problem(repair, commits):
        return _said(request, False, f"Rien n'est fait, la correction ne peut pas être retirée : {why}.")
    if (why := notion_comment.write(sync_routine.claude_bin, ticket.notion_url, texte)):
        return _said(request, False, f"Pas remonté : {why}. Le code n'a pas bougé.")
    why = _drop_problem(repair, commits)  # Notion a pu prendre deux minutes : le clone sert peut-être à un run, maintenant
    reverted = bool(commits) and not why and dag_repair.revert(repo, commits)
    repair_log.raised(repair, notion_link(ticket.notion_url), reverted)
    if reverted and branch_prs.get(repair.branch):  # la correction était peut-être déjà sur la PR
        branch_prs.update_later(repair.branch, d.slug, _customer(d))
    said = "Écrit sur la carte Notion."
    if commits:
        said += " La correction est retirée du clone." if reverted else " Mais la correction n'a pas été retirée du clone" + (f" ({why})" if why else "") + " : retire-la à la main."
    if repair.loose:
        said += f" L'agent a aussi modifié sans committer, à retirer toi-même : {', '.join(repair.loose[:4])}."
    return _said(request, not commits or reverted, said)


# Sortes de carte du cockpit, chacune avec ce qu'elle montre (None : la référence ne désigne rien chez ce client). Un retour
# ou une action ont déjà leur fenêtre : le ticket.
CARDS = {"etape": _stage_card, "jalon": _milestone_card, "jalon-inte": _injection_milestone_card,
         "lancer-jalon": _milestone_launch_card, "ressource": _resource_card, "groupe": _group_card,
         "rapport-dags": _dag_report_card, "reparations": _repairs_card, "creer-dags": _dags_creation_card,
         "regle": _listed_card(lambda d: d.regles),
         "remontee": _listed_card(lambda d: d.remontees), "agent": _agent_card, "suivi": _watch_card,
         "corbeille": _trash_card}


@app.get("/deploiements/{slug}/carte/{kind}/{ref}", response_class=HTMLResponse)
def cockpit_card(request: Request, slug: str, kind: str, ref: str):
    """Carte de détail d'une ligne du cockpit (étape, jalon, ressource, règle, remontée, agent, suivi de DAG) : dans la
    fenêtre de drawer.js quand la page l'appelle (htmx), page entière sinon (lien ouvert dans un nouvel onglet)."""
    return _card(request, _get(slug), kind, ref)


def _card(request: Request, d: Deployment, kind: str, ref: str, born: bool = False) -> HTMLResponse:
    """born : son DAG vient d'être créé, « Lancer » prend la place de la barre."""
    context = CARDS[kind](d, ref) if kind in CARDS else None
    if not context:
        raise HTTPException(404, f"Carte inconnue : {kind} {ref}")
    context |= {"born": born, "d": d, "kind": kind, "ref": ref, "stages": cockpit.STAGES, **_client_asks(d, inline=True, only=int(ref) if kind == "agent" else 0)}
    # La stack choisie la dernière fois (liste déroulante d'une carte, pastilles de « Tous les DAGs ») est reproposée, si
    # cette carte la propose ; sinon celle de l'étape du projet.
    kept_stack = _views(request, "dags", "stack")["stack"]
    if kept_stack and kept_stack in (context.get("padoa_envs") or context.get("stacks") or ()):
        context |= {"stack": kept_stack, "stack_kept": True}
    if (for_stack := context.pop("for_stack", None)):  # ce qui dépend de l'environnement retenu (rapport des DAGs, lancement d'un jalon)
        if context["stack"] not in context["stacks"]:
            context["stack"] = context["stacks"][0]
        context |= for_stack(request, context["stack"])
    if request.headers.get("HX-Request"):
        return templates.TemplateResponse(request, "_cockpit_card.html", context)
    return _render(request, "cockpit_card.html", f"/deploiements/{d.slug}", **context)


ICON_NAME = re.compile(r"icone\.(png|jpg|gif|webp)")


@app.get("/icones/{slug}")
def client_icon(slug: str):
    """Image d'icône du client (dashboard d'intégration Notion), téléchargée par la synchro dans data/notion/<slug>/."""
    d = fiches.get_deployment(slug)
    path = fiches.deployments_dir.parent / "notion" / slug / (d.icone if d else "")
    if not d or not ICON_NAME.fullmatch(d.icone) or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, headers={"Cache-Control": "max-age=300", "X-Content-Type-Options": "nosniff"})


def _from_jarvis(request: Request) -> bool:
    """Requête envoyée par une page de Jarvis, origine annoncée : exigé là où même un script n'a rien à faire (mise à jour,
    réglages, plaquettes). Les autres écritures passent par SameOriginOnly, qui laisse un script sans origine écrire."""
    return _same_origin(request.headers) is True


@app.post("/jarvis/mise-a-jour", response_class=HTMLResponse)
def jarvis_update(request: Request):
    """Bouton du bandeau : met le dossier à jour (avance rapide de la branche suivie, comme pour Flow Digger ; rien à
    tirer après un git pull fait à la main), synchronise les dépendances, puis redémarre Jarvis. Refusé tant qu'un agent,
    une synchro ou la lecture de l'annuaire tourne."""
    global _published
    if not _from_jarvis(request):
        raise HTTPException(403, "Mise à jour refusée : la demande ne vient pas de Jarvis.")

    def answer(error: str = ""):
        return templates.TemplateResponse(request, "_update_result.html", {"error": error, "boot": _boot})

    if blockers := _restart_blockers():
        return answer(f"Pas maintenant : {', '.join(blockers)}, que le redémarrage couperait. Réessaie quand ce sera fini.")
    if not _updating.acquire(blocking=False):
        return answer("Une mise à jour est déjà en cours.")
    try:
        if running_code.restarting():
            return answer()  # déjà demandé (autre onglet, second clic) : on attend le même redémarrage
        if not _restart:  # sinon le code est déjà sur le disque (git pull fait à la main) : le redémarrage suffit
            ok, moved = flow_digger.update(PROJECT_ROOT)  # avance rapide seulement : jamais de fusion ni de mise à jour forcée
            if not ok:
                return answer(f"Mise à jour impossible : {moved}.")
            if moved:
                log.info(f"Jarvis mis à jour depuis l'app : {moved}.")
        if error := running_code.sync_dependencies(_code_started):
            return answer(f"Code mis à jour, mais pas les dépendances ({error}) : Jarvis n'est pas redémarré.")
        reloads = running_code.reloads_itself()  # avec « uvicorn --reload », le surveillant relance déjà le serveur
        if not reloads and (blockers := _restart_blockers()):  # lancé pendant la mise à jour, qui peut durer des minutes
            return answer(f"Code mis à jour, mais Jarvis n'est pas redémarré : {', '.join(blockers)}, que le redémarrage couperait. "
                          "Reclique quand ce sera fini.")
        _published = running_code.Published()
        if not reloads:
            log.warning("Redémarrage de Jarvis demandé depuis l'app.")
            running_code.restart()
        return answer()
    finally:
        _updating.release()


@app.get("/jarvis/bandeau", response_class=HTMLResponse)
def update_note(request: Request, vu: str = ""):
    """Le bandeau de mise à jour, relu par toutes les pages ouvertes. vu : ce qu'il annonce déjà (update_for) ; rien de
    changé : 204, la page n'y touche pas."""
    if vu == update_for().get("key", ""):
        return Response(status_code=204)
    return templates.TemplateResponse(request, "_update_note.html", {})


@app.get("/jarvis/demarrage")
def jarvis_boot():
    """Identifiant de ce démarrage : la page qui attend le redémarrage recharge dès qu'il change."""
    return {"boot": _boot}


@app.get("/jarvis/ports", response_class=PlainTextResponse)
def jarvis_ports():
    """Ports des bases des clients et de l'Airflow local, un par ligne. Jarvis.app les relit toutes les 5 s et les ajoute à
    son tunnel (deploy/mac/jarvis-tunnel.sh) : une base ouverte ou un Airflow lancé sur la machine de Jarvis répondent
    alors aussi sur le poste."""
    return "\n".join(map(str, sorted({*client_config.db_ports(), *filter(None, [airflow_local.port(airflow.base_url)])})))


local_airflow = airflow_local.LocalAirflow()


def _airflow_local(state: airflow_local.State | None = None) -> dict:
    """Ce que montre le bouton « Airflow » (_airflow_local.html)."""
    repo, url = claude.orchestrator_dir, airflow.base_url
    return {"af": state or local_airflow.state(url), "af_problem": local_airflow.problem(repo, url), "af_url": url,
            "af_port": airflow_local.port(url), "now": datetime.now}


def _agent_in_clone() -> bool:
    return any(r.running and r.chat for r in claude.runs)


def _clone_edited(but: int = 0) -> str:
    """Un agent de réparation (autre que `but`) modifie le clone en ce moment ("" : non). Un seul à la fois : ce qu'il change
    se lit dans les commits et les fichiers du clone, à deux chacun prendrait le travail de l'autre pour le sien."""
    return next((f"un agent de réparation travaille dans le clone (#{r.id})" for r in claude.runs
                 if r.running and r.category == dag_repair.CATEGORY and r.id != but and r.id not in _asking), "")


def _branch_busy() -> str:
    """Ce qui empêche de changer la branche du clone maintenant ("" : rien). L'Airflow local et les agents travaillent dans
    ce clone tel qu'il est : on ne le déplace pas sous leurs pieds."""
    if any(c.running for c in dag_chains.chains):
        return "un enchaînement est en cours"
    if _departures or any(w.running for w in dag_watch.watches):
        return "un DAG suivi tourne encore"
    if _agent_in_clone():
        return "un agent travaille dans le clone"
    return "le catalogue des DAGs est en cours de lecture" if dag_source.running else ""


def _branch_pick(request: Request, retour: str, result: ActionResult | None = None) -> HTMLResponse:
    """Bouton « Branche » (_branch_pick.html) : la branche où se trouve le clone de l'orchestrator, et de quoi en changer."""
    checkout = dag_source.current()
    current = checkout.label if checkout else ""
    mine, repo = not dag_repair.blocked(current), claude.orchestrator_dir
    known, new = branch_pr.dirty(repo) if mine else ([], [])
    return templates.TemplateResponse(request, "_branch_pick.html", {
        "current": current, "protected": current in dag_creation.PROTECTED, "missing": checkout is None, "busy": _branch_busy(),
        "branches": dag_creation.branches(claude.orchestrator_dir, current), "result": result,
        "can_send": mine, "pr": _branch_pr(current), "changed": known, "new_files": new, "unpushed": branch_pr.unpushed(repo, current) if mine else 0,
        "agent_busy": _agent_in_clone(),
        "retour": retour if retour.startswith("/") and not retour.startswith("//") else "/"})


@app.get("/dags/branche", response_class=HTMLResponse)
def branch_pick(request: Request, retour: str = "/", attente: str = ""):
    """Bouton « Branche » de l'écran d'un client et de « Tous les DAGs », chargé à part : il interroge git. attente : la raison
    pour laquelle le volet affiché est bloqué ; tant qu'elle n'a pas changé, rien de neuf (204), git n'est pas interrogé."""
    if attente and _branch_busy() == attente:
        return Response(status_code=204)
    return _branch_pick(request, retour)


@app.post("/dags/branche", response_class=HTMLResponse)
def branch_change(request: Request, branche: str = Form(""), retour: str = Form("/")):
    """Place le clone de l'orchestrator sur une branche (existante ou nouvelle, créée à partir de l'actuelle) : c'est là que
    les DAGs sont créés, que la réparation automatique committe, et c'est ce clone que l'Airflow local exécute. Refusé
    pendant qu'un DAG, un enchaînement ou un agent s'en sert, et pour une branche principale. Rien n'est commité ni poussé."""
    name = branche.strip()
    checkout = dag_source.current()
    problem = ("Clone de l'orchestrator introuvable." if checkout is None
               else "Donne un nom de branche." if not name
               else f"Jarvis ne place pas le clone sur {name} : on n'y travaille pas directement." if name in dag_creation.PROTECTED
               else f"Pas maintenant : {busy}." if (busy := _branch_busy()) else "")
    if problem:
        return _branch_pick(request, retour, ActionResult(False, problem, simulated=False))
    done, problem = dag_creation.place_on_branch(claude.orchestrator_dir, name, checkout.label)
    if problem:
        return _branch_pick(request, retour, ActionResult(False, problem, simulated=False))
    dag_source.refresh()  # les DAGs de la page sont ceux de la branche : le catalogue est relu
    response = _branch_pick(request, retour, ActionResult(True, f"Clone {done}.", simulated=False))
    response.headers["HX-Refresh"] = "true"  # tout l'écran dépend de la branche (DAGs, boutons « Créer le DAG »)
    return response


@app.post("/dags/branche/pr", response_class=HTMLResponse)
def branch_send(request: Request, fichier: list[str] = Form(default=[]), message: str = Form(""), retour: str = Form("/")):
    """« Mettre à jour la PR » : committe les fichiers cochés, tels qu'ils sont dans le clone, pousse la branche et ouvre sa
    PR en brouillon si elle n'en a pas. Sans fichier coché : pousse ce qui est déjà commité."""
    branch, message = dag_repair.branch(claude.orchestrator_dir), message.strip()
    problem = (f"Rien n'est poussé : {blocked}." if (blocked := dag_repair.blocked(branch))
               else "Pas maintenant : un agent travaille dans le clone." if _agent_in_clone()
               else "Écris le message du commit." if fichier and not message else "")
    if problem:
        return _branch_pick(request, retour, ActionResult(False, problem, simulated=False))
    page = re.match(r"/deploiements/([^/?#]+)", retour)
    d = fiches.get_deployment(page[1]) if page else None
    commit = (lambda repo: branch_pr.commit_files(repo, branch, fichier, message)) if fichier else None
    _, problem = branch_prs.update(branch, *((d.slug, _customer(d)) if d else ("", "")), commit)
    dag_source.refresh()  # la version du clone a changé avec le commit
    return _branch_pick(request, retour, ActionResult(not problem, f"Pas à jour : {problem}." if problem else "PR à jour.", simulated=False))


@app.get("/airflow/local", response_class=HTMLResponse)
def airflow_local_state(request: Request):
    """Bouton « Airflow » : où en est l'Airflow local (relu seul pendant un démarrage)."""
    return templates.TemplateResponse(request, "_airflow_local.html", _airflow_local())


@app.post("/airflow/local", response_class=HTMLResponse)
def airflow_local_start(request: Request):
    """Démarre l'Airflow local de l'orchestrator avec la commande de l'équipe, dans son clone. Sans effet s'il répond déjà."""
    return templates.TemplateResponse(request, "_airflow_local.html", _airflow_local(local_airflow.start(claude.orchestrator_dir, airflow.base_url)))


@app.get("/outils/flow-digger")
def flow_digger_reloaded():
    """Onglet rechargé : rien n'est lancé par un GET, retour à l'accueil."""
    return RedirectResponse("/", status_code=303)


@app.post("/outils/flow-digger")
def open_flow_digger(request: Request, forcer: str = Form(""), relancer: str = Form(""), actuelle: str = Form("")):
    """Démarre Flow Digger sur la VM s'il ne tourne pas (mis à jour s'il y a du nouveau), puis y emmène ; déjà lancé
    mais en retard sur sa branche : propose de le mettre à jour et le relancer, ou d'ouvrir la version en service.
    forcer=1 (page d'échec) : lance la version actuelle sans mise à jour ; relancer=1 : arrête, met à jour et relance ;
    actuelle=1 : ouvre la version en service sans rien vérifier."""
    if not _from_jarvis(request):
        raise HTTPException(403, "Lancement refusé : la demande ne vient pas de Jarvis.")
    launch = flow_digger.start(force=forcer == "1", restart=relancer == "1", current=actuelle == "1")
    if launch.url and not launch.behind:
        return RedirectResponse(launch.url, status_code=303)
    return _render(request, "outil.html", "", tool="Flow Digger", launch=launch, action="/outils/flow-digger")


@app.get("/outils/intecg")
def intecg_reloaded():
    """Onglet rechargé : rien n'est lancé par un GET, retour à l'accueil."""
    return RedirectResponse("/", status_code=303)


@app.post("/outils/intecg")
def open_intecg(request: Request, forcer: str = Form("")):
    """Ouvre InteCG (le jeu de cartes de l'équipe) avec les boosters gagnés ici, qu'il encaisse. Si son dépôt est sur la
    machine de Jarvis, le démarre d'abord s'il ne tourne pas, dépôt mis à jour ; forcer=1 (page d'échec) : lance la
    version déjà présente, sans mise à jour. Sans dépôt ici, le jeu tourne sur le poste du joueur : on y va tel quel."""
    if not _from_jarvis(request):
        raise HTTPException(403, "Lancement refusé : la demande ne vient pas de Jarvis.")
    if not intecg.url():
        raise HTTPException(404, "InteCG est coupé, ou son adresse est illisible (INTECG_URL dans Réglages).")
    launch = intecg.start(force=forcer == "1") if intecg.folder() else intecg.Launch(url=intecg.url())
    if launch.url:
        return RedirectResponse(boosters.claim_url(), status_code=303)
    return _render(request, "outil.html", "", tool="InteCG", launch=launch, action="/outils/intecg")


# ---- Réglages : .env et connexions depuis l'app ----------------------------------------------------------------------

def _reload_connections() -> None:
    """Après un changement de réglages : Airflow reconstruit (historique gardé), réglages des agents Claude appliqués aux
    prochains lancements."""
    global airflow
    claude.reconfigure()
    fresh = AirflowSource.from_env()
    fresh.runs = airflow.runs
    airflow = fresh
    dag_watch.airflow_env = fresh.air_env()


def _guard_settings(request: Request, what: str = "Réglages") -> None:
    """Réglages, et tout ce qui reçoit un secret ou un chemin de la machine : seulement en local, et depuis une page de Jarvis."""
    if not request.client or request.client.host not in shell.LOCAL_HOSTS:
        raise HTTPException(403, f"{what} : connexions locales seulement (transfert de port).")
    if not _from_jarvis(request):
        raise HTTPException(403, f"{what} : la demande ne vient pas de Jarvis.")


def _settings_page(request: Request, message: str = "", error: str = "", typed: dict | None = None, clear: set[str] = frozenset()) -> HTMLResponse:
    """typed et clear : la saisie refusée, réaffichée telle quelle, sans ses secrets."""
    return _render(request, "reglages.html", "/reglages", fields=env_file.view(typed=typed, clear=clear), sections=env_file.SECTIONS, env_path=env_file.path(),
                   message=message, error=error)


@app.get("/reglages", response_class=HTMLResponse)
def settings_page(request: Request):
    return _settings_page(request)


@app.post("/reglages", response_class=HTMLResponse)
async def settings_save(request: Request):
    _guard_settings(request)
    form = await request.form()
    values = {f.key: str(form.get(f.key, "")) for f in env_file.FIELDS if f.key in form}
    clear = {f.key for f in env_file.FIELDS if form.get(f"effacer_{f.key}")}
    process_keys_before = set(PROCESS_KEYS)
    try:
        changed = env_file.update(values, clear)
    except env_file.EnvError as e:
        secrets_typed = [env_file.BY_KEY[k].label for k, v in values.items() if env_file.BY_KEY[k].kind == "secret" and v.strip()]
        again = f". Secrets à retaper : {', '.join(secrets_typed)}" if secrets_typed else ""
        return _settings_page(request, error=f"{e}{again}", typed=values, clear=clear)
    if not changed:
        return _settings_page(request, message="Rien n'a changé.")
    await asyncio.to_thread(_reload_connections)
    overridden = [k for k in changed if k in process_keys_before]
    later = [env_file.BY_KEY[k].label for k in changed if not env_file.BY_KEY[k].live]
    note = f" Au prochain démarrage de Jarvis : {', '.join(later)}." if later else ""
    if overridden:
        note += f" Attention : {', '.join(overridden)} est aussi défini hors .env (vm.conf…), cette valeur-là reviendra au redémarrage."
    return _settings_page(request, message=f"Enregistré dans .env : {', '.join(changed)}.{note} Lance « Tester » pour vérifier.")


@app.post("/reglages/tester", response_class=HTMLResponse)
async def settings_test(request: Request):
    _guard_settings(request)
    checks = await asyncio.gather(
        asyncio.to_thread(connections.airflow_status, airflow),
        asyncio.to_thread(connections.notion_status, notion_api.load_token()))
    return templates.TemplateResponse(request, "_reglages_tests.html", {"checks": zip(("Airflow", "Notion"), checks)})


# Pages globales qui restent ouvertes quand on change de client dans le menu : leur client par défaut est celui du menu.
CLIENT_FILTERED_PAGES = ("/", "/accueil", "/brief", "/deadlines", "/actions", "/recette", "/injections", "/agents", "/notifications")


@app.get("/client/{slug}")
def switch_client(request: Request, slug: str, vers: str = "/"):
    """Change de client en cours en restant sur la même page : même onglet de fiche, ou même page globale."""
    _get(slug)
    path, _, query = vers.partition("?")
    if m := re.match(r"^/deploiements/[^/]+(/[a-z]+)?$", path):
        target = f"/deploiements/{slug}{m[1]}" if m[1] else _fiche_url(request, slug)
    elif path in CLIENT_FILTERED_PAGES:  # pages globales : leurs filtres suivent le client en cours
        dropped = ("client", "tous") if path == "/deadlines" else ("client",)  # tous=true : tous les clients sur Deadlines seulement
        kept = urlencode([(k, v) for k, v in parse_qsl(query) if k not in dropped])
        target = path + (f"?{kept}" if kept else "")
    else:
        target = _fiche_url(request, slug)
    return _remember(RedirectResponse(target, status_code=303), slug)


@app.post("/fiche/vue")
def fiche_view(request: Request, vue: str = Form("complete"), onglets: list[str] = Form([]), vers: str = Form("/")):
    """Vue complète ou simplifiée des fiches, et les onglets que garde la vue simplifiée : un choix par navigateur (cookie),
    le même pour tous les clients. Sans onglet coché, la vue simplifiée garde ceux d'avant."""
    simple, kept = vue == "simple", _known_tabs(onglets) or _tab_view(request)[1]
    target = _local_path(vers, "/")
    if simple and (m := re.match(r"^(/deploiements/[^/]+)/([a-z]+)$", target.partition("?")[0])) and m[2] not in kept:
        target = f"{m[1]}/{kept[0]}"  # l'onglet ouvert sort de la vue : on passe au premier gardé
    return _keep(RedirectResponse(target, status_code=303), TABS_COOKIE, f"{'simple' if simple else 'complete'}:{'.'.join(kept)}")


def _softwares(d) -> set[str]:
    """Logiciels du client, pour rattacher les PR de son logiciel : ceux de sa fiche et ceux du catalogue des DAGs."""
    return names(d.software) | dag_catalogue.softwares_of(d.orchestrator)


def _agent_pr_urls(slug: str) -> set[str]:
    return {r.pr_url for r in claude.runs if r.slug == slug and r.pr_url}


@app.get("/deploiements/{slug}/pr/liste", response_class=HTMLResponse)
def deployment_pulls(request: Request, slug: str, frais: bool = False):
    """PR ouvertes de l'orchestrator qui concernent ce client ; chargé par l'onglet PR (GitHub peut mettre quelques secondes)."""
    d = _get(slug)
    prs, error = pulls.for_client(d.slug, d.orchestrator, _softwares(d), _agent_pr_urls(slug), frais)
    return templates.TemplateResponse(request, "_pr_list.html", {"d": d, "prs": prs, "error": error, "today": date.today(), "read_at": pulls.read_at})


@app.get("/deploiements/{slug}/pr/historique", response_class=HTMLResponse)
def deployment_pull_history(request: Request, slug: str, logiciel: bool = False, tous: bool = False, frais: bool = False):
    """PR fusionnées ou fermées du client ; options d'affichage, depuis la réception de ses données : PR de son logiciel
    (logiciel) et PR communes à tous les clients (tous)."""
    d = _get(slug)
    since, softwares = d.milestones.get("reception_donnees"), _softwares(d)
    prs, error, updating = pulls.history(d.slug, d.orchestrator, _agent_pr_urls(slug), since, softwares if logiciel else set(), tous,
                                         frais)
    return templates.TemplateResponse(request, "_pr_history.html", {"d": d, "prs": prs, "error": error, "since": since,
                                                                    "softwares": sorted(softwares), "logiciel": logiciel, "tous": tous,
                                                                    "updating": updating})


# ---- Plaquettes de prévention : dépôt des fichiers et injection depuis la fiche du client (sources/brochures.py) ------

CLIENT_KEY = re.compile(r"[a-z0-9][a-z0-9-]*")  # nom du client dans l'adresse de sa stack : une étiquette de nom d'hôte, rien d'autre


def _brochures_panel(request: Request, d: Deployment, message: str = "", error: str = "") -> HTMLResponse:
    try:
        api, api_problem = brochures.portal_api(settings.orchestrator_dir), ""
    except brochures.BrochureError as e:
        api, api_problem = None, str(e)
    return templates.TemplateResponse(request, "_plaquettes.html", {
        "api": api, "api_problem": api_problem,
        "d": d, "found": brochures.source(d.slug), "envs": brochures.envs(), "prod": brochures.PROD, "prod_setting": brochures.PROD_SETTING,
        "message": message, "error": error, "last": (last := brochures.last_report(d.slug)),
        # Valeurs par défaut : celles de la dernière injection de ce client, sinon ce que Jarvis sait de lui et du script
        "client_key": (last and last.client) or (d.orchestrator or [d.slug])[0], "cookie": (last and last.cookie) or (api.cookie_name if api else ""),
        "env": last.env if last and last.env in brochures.envs() else brochures.envs()[0]})


@app.get("/deploiements/{slug}/plaquettes", response_class=HTMLResponse)
def brochures_panel(request: Request, slug: str):
    """Bloc « Plaquettes de prévention », ouvert en fenêtre depuis l'onglet Injections : ce qui est déposé pour ce client,
    et l'injection. Ouvert seul (nouvel onglet), on arrive sur l'onglet Injections."""
    d = _get(slug)
    if "hx-request" not in request.headers:
        return RedirectResponse(f"/deploiements/{d.slug}/injections", status_code=303)
    return _brochures_panel(request, d)


@app.post("/deploiements/{slug}/plaquettes/fichiers", response_class=HTMLResponse)
async def brochures_store(request: Request, slug: str):
    """Fichiers glissés sur la fiche (CSV et fichiers, ou un zip), ou dossier de la machine à retenir. Le formulaire n'est
    lu qu'après la garde et le contrôle de taille : un envoi refusé ne remplit pas le disque."""
    _guard_settings(request, "Plaquettes")
    d = _get(slug)
    declared = request.headers.get("content-length", "")
    if not declared.isdigit() or int(declared) > brochures.MAX_BYTES:
        return _brochures_panel(request, d, error=f"Envoi trop gros : {brochures.MAX_BYTES // 1024 ** 2} Mo au plus.")
    form = await request.form(max_files=brochures.MAX_FILES + 1)
    dropped = [f for f in form.getlist("fichiers") if getattr(f, "filename", "")]
    try:
        if dropped:  # lus depuis le disque temporaire, jamais chargés d'un bloc en mémoire
            await asyncio.to_thread(brochures.save_files, d.slug, [(f.filename, f.size or 0, f.file) for f in dropped])
        else:
            await asyncio.to_thread(brochures.use_folder, d.slug, str(form.get("dossier", "")))
    except brochures.BrochureError as e:
        return _brochures_panel(request, d, error=str(e))
    return _brochures_panel(request, d, message="Fichiers pris en compte.")


@app.post("/deploiements/{slug}/plaquettes/supprimer", response_class=HTMLResponse)
def brochures_forget(request: Request, slug: str):
    _guard_settings(request, "Plaquettes")
    d = _get(slug)
    brochures.forget(d.slug)
    return _brochures_panel(request, d, message="Plaquettes oubliées.")


@app.post("/deploiements/{slug}/plaquettes/injecter", response_class=HTMLResponse)
def brochures_inject(request: Request, slug: str, env: str = Form(""), client: str = Form(""), token: str = Form(""),
                     cookie: str = Form(""), partiel: str = Form(""), confirmation: str = Form("")):
    """Envoie au Portal de l'environnement choisi les plaquettes du client qui n'y sont pas encore. Le token n'est gardé
    nulle part ; la prod n'est possible que si le réglage l'autorise, et en retapant le nom du client."""
    _guard_settings(request, "Plaquettes")
    d = _get(slug)
    found, client = brochures.source(d.slug), client.strip().lower()
    problem = ("Rien à injecter : dépose d'abord le CSV et ses fichiers." if not found or not found.ready
               else f"Environnement inconnu ou non autorisé : {env or '(vide)'}." if env not in brochures.envs()
               else "Nom du client dans l'adresse : lettres minuscules, chiffres et tirets seulement." if not CLIENT_KEY.fullmatch(client)
               else f"Il manque {len(found.missing)} fichier(s) du CSV : dépose-les, ou coche la case pour injecter sans eux." if found.missing and not partiel
               else "Colle le token du Portal." if not token.strip()
               else f"Injection en prod annulée : retape « {client} » pour confirmer." if env == brochures.PROD and confirmation.strip() != client
               else "")
    if problem:
        return _result(request, ActionResult(False, problem))
    try:
        api = brochures.portal_api(settings.orchestrator_dir).with_cookie(cookie)
        with brochures.injecting(d.slug):
            report = brochures.inject(found, api, client, env, token)
            brochures.keep_report(d.slug, report)  # relisible dans le bloc si cette réponse se perd (requête coupée)
    except brochures.BrochureError as e:
        return _result(request, ActionResult(False, str(e)))
    return templates.TemplateResponse(request, "_plaquettes_result.html", {"report": report})


# ---- État des lieux et bilan final d'un déploiement : deux pages à part, faites pour être imprimées (report.py) ------------

@app.get("/deploiements/{slug}/rapport/{kind}", response_class=HTMLResponse)
def deployment_report(request: Request, slug: str, kind: str):
    """État des lieux (à tout moment) ou bilan final (mis en avant sur la fiche une fois le déploiement terminé) : la fiche
    déjà synchronisée et les runs de DAG suivis, rien n'est relu dans Notion. Ouvrir la page ne change pas le client en cours."""
    if kind not in report.KINDS:
        raise HTTPException(404, f"Rapport inconnu : {kind}")
    d = _get(slug)
    built = report.build(d, [w for w in dag_watch.watches if w.slug == d.slug], kind,
                         points=history.load(history.path(settings.deployments_dir, d.slug)))
    return templates.TemplateResponse(request, "rapport.html", {"r": built, "kinds": report.KINDS, "blocking": d.blocking_points,
                                                                "soon": report.SOON, "top": report.TOP, "lanes": report.LANES})


@app.get("/deploiements/{slug}/{tab}", response_class=HTMLResponse)
def deployment_tab(request: Request, slug: str, tab: str):
    if tab not in dict(DEPLOYMENT_TABS):
        raise HTTPException(404, f"Onglet inconnu : {tab}")
    d = _get(slug)
    request.state.current = d  # la fiche ouverte devient le client en cours
    simple_view, kept_tabs = _tab_view(request)
    page = _render(
        request,
        "deployment.html",
        f"/deploiements/{slug}",
        d=d,
        deployments=[d],
        tabs=DEPLOYMENT_TABS,
        tab=tab,
        simple_view=simple_view,
        kept_tabs=kept_tabs,
        **_list_view(request, tab),  # mêmes choix gardés que la page tous clients de l'onglet
        milestones=[(MILESTONE_LABELS.get(k, k), v) for k, v in sorted(d.milestones.items(), key=lambda kv: kv[1])],
    )
    return page if d.archived else _remember(page, slug)  # une fiche archivée se consulte sans devenir le client en cours


def _launch(dag_id: str, padoa_env: str, d: Deployment | None = None, card: str = "", prod_authorized: bool = False) -> ActionResult:
    return _launch_watched(dag_id, padoa_env, d, card, prod_authorized)[0]


def _launch_watched(dag_id: str, padoa_env: str, d: Deployment | None = None, card: str = "", prod_authorized: bool = False):
    """Lance le DAG ; si le lancement est réel, air.py suit le run (relances, notifications, rapport).
    prod_authorized : seulement quand la personne a tapé PROD. Renvoie le résultat et le suivi (None si rien n'est suivi).
    Tout lancement passe ici, étape d'enchaînement et relance d'une réparation comprises : c'est ici que se refuse un DAG qui
    tourne, part déjà, ou partage une ressource avec un DAG en cours."""
    with _departure(dag_id, padoa_env, d) as refusal:
        if refusal := refusal or _runs_already(dag_id, padoa_env):
            return ActionResult(False, refusal, simulated=False), None
        return _launch_now(dag_id, padoa_env, d, card, prod_authorized)


def _launch_now(dag_id: str, padoa_env: str, d: Deployment | None, card: str, prod_authorized: bool):
    """Le lancement lui-même, une fois son départ noté (_launch_watched)."""
    result = airflow.trigger_dag(dag_id, padoa_env, d.client if d else "", card, prod_authorized)
    w = None
    if result.ok and result.run_id:
        customers = d.orchestrator if d else []
        customer = next((c.customer for c in dag_catalogue.dags_for(customers) if c.dag_id == dag_id), "") or \
            next((c["customer"] for c in dag_catalogue.ced_for(customers) if c["dag_id"] == dag_id), "")  # client du catalogue
        w = dag_watch.start(d.slug if d else "", d.client if d else "", customer, dag_id, result.run_id, padoa_env, card)
        result.message += f" · suivi #{w.id} lancé (relances automatiques, rapport à la fin) : Agents → DAG"
        boosters.earned("dag", w.id, w.started_at, "DAG lancé", w.client)
    return result, w


@dataclass(frozen=True)
class _Departure:
    """Un DAG en train de partir : demandé, mais son run n'a pas encore de suivi."""
    slug: str
    dag_id: str
    padoa_env: str


_departures: list[_Departure] = []
_chain_departures: list[tuple[frozenset[str], str]] = []  # (DAGs, environnement) des enchaînements en train de partir
# Tenu le temps de lire et de noter un départ, jamais pendant un appel à Airflow ni en attendant un autre verrou : un
# enchaînement lance ses étapes en tenant le sien (ChainRunner), et aucune page n'attend un lancement lent.
_departures_lock = threading.Lock()


def _overlap(dag_id: str, padoa_env: str, d: Deployment | None) -> str:
    """Pourquoi ce DAG ne peut pas partir à côté de ce que Jarvis lance ou suit ("" : rien). Deux DAGs ne chargent pas la même
    ressource en même temps sur le même environnement : un DAG de groupe et l'ETL d'une de ses ressources, ou deux groupes
    qui se recouvrent."""
    if any(x.dag_id == dag_id for x in _departures):
        return f"{dag_id} est déjà en train de partir."
    if not d or not (treated := _dag_resources(d, dag_id)):
        return ""
    going = [(x, "attends sa fin") for x in _departures] + [(w, f"attends sa fin (suivi #{w.id})") for w in dag_watch.watches if w.running]
    for x, wait in going:
        if x.slug != d.slug or x.padoa_env != padoa_env or x.dag_id == dag_id:
            continue
        if shared := sorted(treated & _dag_resources(d, x.dag_id)):
            return f"{x.dag_id} tourne déjà sur {padoa_env} et traite aussi {', '.join(shared)} : {wait} avant de lancer celui-ci."
    return ""


@contextmanager
def _departure(dag_id: str, padoa_env: str, d: Deployment | None):
    """Note que ce DAG part, le temps que son run ait un suivi : une seconde demande faite entre-temps est refusée. Donne ce
    qui l'interdit ("" : rien)."""
    mine = _Departure(d.slug if d else "", dag_id, padoa_env)
    with _departures_lock:
        if not (refusal := _overlap(dag_id, padoa_env, d)):
            _departures.append(mine)
    try:
        yield refusal
    finally:
        if not refusal:
            with _departures_lock:
                _departures.remove(mine)


def _runs_already(dag_id: str, padoa_env: str) -> str:
    """Ce qui interdit de lancer un DAG dont un run est en cours dans Airflow : air.py en lancerait un second ("" : rien).
    La prod, elle, l'a vu dans l'aperçu."""
    if padoa_env == "prod" or airflow.preview(dag_id, padoa_env).kind != ALREADY_RUNNING:
        return ""
    return f"{dag_id} tourne déjà : attends la fin de son run avant de le relancer."


@contextmanager
def _chain_departure(dag_ids: list[str], padoa_env: str, d: Deployment | None, first: str = ""):
    """Le départ ou la reprise d'un enchaînement qui lance ces DAGs ; donne ce qui l'interdit ("" : rien). Deux enchaînements ne
    lancent pas le même DAG sur le même environnement. first : le DAG qui part tout de suite ; s'il est refusé, autant le
    dire sans toucher à l'enchaînement."""
    mine = (frozenset(dag_ids), padoa_env)
    coming = (dag_chain.WAITING, dag_chain.RUNNING, REPAIRING)
    with _departures_lock:
        taken = {s.dag_id: f"l'enchaînement #{c.id}, en cours" for c in list(dag_chains.chains) if c.running and c.padoa_env == padoa_env
                 for s in c.steps if not s.adopted and s.status in coming}
        taken |= {x: "un enchaînement en train de partir" for dags, env in _chain_departures if env == padoa_env for x in dags}
        clash = next((x for x in dag_ids if x in taken), "")
        if not clash:
            _chain_departures.append(mine)
    try:
        yield (f"{clash} est déjà dans {taken[clash]} sur {padoa_env} : attends sa fin, ou arrête-le." if clash
               else first and (_overlap(first, padoa_env, d) or _runs_already(first, padoa_env)))
    finally:
        if not clash:
            with _departures_lock:
                _chain_departures.remove(mine)


def _launched(request: Request, result: ActionResult, padoa_env: str, on_button: bool = False) -> HTMLResponse:
    """Réponse à « Lancer ». Dans le cockpit, un DAG parti se dit « En cours », sans son run ni son suivi : ils sont sur sa carte.
    on_button : le bouton le dit déjà (cockpit.js), rien à ajouter. Un refus, une simulation ou un avertissement gardent leur texte."""
    if _in_cockpit(request) and result.ok and result.run_id and "⚠️" not in result.message:
        if on_button:
            return HTMLResponse("")
        result.message = f"En cours sur {padoa_env}"
    return _result(request, result)


@app.post("/actions/dag/{dag_id}", response_class=HTMLResponse)
def trigger_dag(request: Request, sent: Sent, dag_id: str, padoa_env: str = Form(...), slug: str = Form(""), base: str = Form("")):
    """DAG d'une ressource de la fiche (slug : son client), sur la stack choisie : jamais de stack par défaut (Airflow prendrait la sienne)."""
    d = fiches.get_deployment(slug) if slug else None
    if waiting := _base_answer(request, d, base, sent, prod=padoa_env == "prod"):
        return waiting
    return _launched(request, _launch(dag_id, padoa_env, d), padoa_env)


@app.get("/dags/source", response_class=HTMLResponse)
def dag_source_banner(request: Request):
    """Bandeau de la source des DAGs, relu toutes les 3 s pendant une génération (comme _sync_status) ; dès que rien ne
    tourne, la page se recharge : les listes de DAGs suivent la branche."""
    response = templates.TemplateResponse(request, "_dag_source.html", {"s": dag_source.status(dag_catalogue.CATALOGUE)})
    if not dag_source.running:
        response.headers["HX-Refresh"] = "true"
    return response


@app.post("/dags/regenerer", response_class=HTMLResponse)
def dag_source_regenerate(request: Request):
    """« Régénérer » : catalogue des DAGs refait depuis le clone local, même si sa version est déjà générée ou en échec."""
    if not _from_jarvis(request):
        raise HTTPException(403, "Source des DAGs : la demande ne vient pas de Jarvis.")
    dag_source.refresh(force=True)
    return dag_source_banner(request)


@app.post("/actions/apercu")
def dag_preview(dag_id: str = Form(...), padoa_env: str = Form(...)):
    """Aperçu d'air.py (DAG, stack, ressources, avertissements) montré par dag.js dans la confirmation : ne lance rien."""
    result = airflow.preview(dag_id, padoa_env)
    return {"ok": result.ok, "text": result.message}


def _dag_resources(d: Deployment, dag_id: str) -> set[str]:
    """Les ressources que traite ce DAG d'après le catalogue (toutes celles de son groupe pour un DAG de groupe)."""
    return next((set(c.resources) for c in dag_catalogue.dags_for(d.orchestrator) if c.dag_id == dag_id), set())


@app.post("/actions/injection/{slug}", response_class=HTMLResponse)
def trigger_injection(request: Request, sent: Sent, slug: str, dag_id: str = Form(...), padoa_env: str = Form(...), card: str = Form(""),
                      sur_le_bouton: bool = Form(False), base: str = Form("")):
    """Lance le DAG choisi pour une carte d'injection, sur la stack choisie (padoa_env). sur_le_bouton : voir _launched ;
    base : ce que la personne a choisi quand la base du client n'était pas prête (_base_first)."""
    d = _get(slug)
    if not dag_catalogue.known_dag(d.orchestrator, dag_id) and dag_id not in {r.dag_id for r in d.resources}:
        return _result(request, ActionResult(False, f"{dag_id} n'est pas un DAG de {d.client} dans le catalogue.", simulated=False))
    typed_prod = request.headers.get("HX-Prompt", "").strip() == CONFIRM_PROD
    if padoa_env == "prod" and "prod" in PADOA_ENVS and not typed_prod:
        return _result(request, ActionResult(False, f"Lancement en prod annulé : tape {CONFIRM_PROD} pour confirmer.", simulated=False))
    if refusal := _overlap(dag_id, padoa_env, d):  # avant de proposer d'ouvrir la base ; revu au lancement
        return _result(request, ActionResult(False, refusal, simulated=False))
    if waiting := _base_answer(request, d, base, sent, prod=padoa_env == "prod"):
        return waiting
    result = _launch(dag_id, padoa_env, d, card, prod_authorized=padoa_env == "prod" and typed_prod)
    return _launched(request, result, padoa_env, sur_le_bouton)


@app.post("/actions/chaine/{slug}", response_class=HTMLResponse)
def chain_start(request: Request, sent: Sent, slug: str, padoa_env: str = Form(...), dag_id: list[str] = Form([]), ordre: str = Form(""), reparer: bool = Form(False),
                jalon: str = Form(""), sur_le_bouton: bool = Form(False), base: str = Form(""),
                manquant: list[str] = Form([]), branche: str = Form(""), creer: bool = Form(False)):
    """Enchaînement : les DAG cochés, dans l'ordre des clics (« ordre »), sinon dans celui de la liste. Jamais en prod.
    jalon : demandé par la carte « Lancer le jalon » de ce numéro : il peut ne rester qu'un DAG à lancer, et les runs
    en cours qui gênent sont attendus d'abord (relus maintenant : un DAG a pu démarrer depuis l'ouverture de la carte).
    creer (« Créer les DAGs manquants ») : ceux de manquant (_open_creation, names) sont créés d'abord, sur cette branche,
    puis tout part dans l'ordre (_await_creation).
    sur_le_bouton : le bouton dit déjà « En cours » (cockpit.js), rien à ajouter.
    reparer (« Réparer seul ») : un DAG en échec est confié à un agent de réparation avant d'arrêter la chaîne (dag_repair)."""
    d = _get(slug)
    wanted = [x for x in ordre.split(",") if x]
    dag_ids = wanted if sorted(wanted) == sorted(set(dag_id)) else list(dict.fromkeys(dag_id))
    new = manquant if jalon and creer else []
    problem = ("Coche au moins un DAG à lancer." if jalon and not dag_ids and not new
               else "Coche au moins deux DAG à enchaîner." if len(dag_ids) < 2 and not jalon
               else f"Pas plus de {MAX_STEPS} DAG par enchaînement." if len(dag_ids) + len(new) > MAX_STEPS
               else "Un enchaînement ne part jamais en prod." if padoa_env == "prod"
               else f"Stack inconnue : {padoa_env}" if padoa_env not in PADOA_ENVS
               else next((f"{x} n'est pas un DAG de {d.client} dans le catalogue." for x in dag_ids if not dag_catalogue.known_dag(d.orchestrator, x)), ""))
    if problem:
        return _result(request, ActionResult(False, problem, simulated=False))
    if waiting := _base_answer(request, d, base, sent):
        return waiting
    if new:
        return _create_then_launch(request, d, padoa_env, dag_ids, new, branche, reparer, base == WITHOUT_BASE)
    steps = _with_waits(d, padoa_env, dag_ids) if jalon else [Step(x) for x in dag_ids]
    if len(steps) > MAX_STEPS:
        return _result(request, ActionResult(False, f"Pas plus de {MAX_STEPS} DAG par enchaînement, avec ceux dont il attend la fin.", simulated=False))
    with _chain_departure([s.dag_id for s in steps if not s.adopted], padoa_env, d, "" if steps[0].adopted else steps[0].dag_id) as refusal:
        if refusal:
            return _result(request, ActionResult(False, refusal, simulated=False))
        chain = dag_chains.start(d.slug, d.client, padoa_env, steps, repair=reparer, without_base=base == WITHOUT_BASE)
    first = chain.steps[0]
    if chain.group == "ko":
        return _result(request, ActionResult(False, f"Enchaînement #{chain.id} {chain.status} · {first.dag_id} : {first.message}", simulated=False))
    if sur_le_bouton and not chain.simulated:
        return HTMLResponse("")
    repair = (f" · réparation automatique : un DAG en échec est confié à un agent ({dag_repair.MAX_REPAIRS} tentatives au plus), puis relancé" if reparer else "")
    said = _result(request, ActionResult(True, f"Enchaînement #{chain.id} lancé sur {padoa_env} : chaque DAG part quand le précédent finit vert"
                                               f" · {' → '.join(f'fin de {s.dag_id}' if s.adopted else s.dag_id for s in steps)}{repair} · à suivre dans « En cours » et dans Agents → DAG", simulated=False))
    return _gone(said) if jalon else said


def _gone(response: HTMLResponse) -> HTMLResponse:
    """Le jalon est parti : sa carte se ferme (ck-lance, drawer.js). Un refus ne passe pas par ici, la carte le montre."""
    response.headers["HX-Trigger"] = json.dumps({**json.loads(response.headers.get("HX-Trigger", "{}")), "ck-lance": ""})
    return response


def _create_then_launch(request: Request, d: Deployment, stack: str, dag_ids: list[str], new: list[str], branch: str,
                        repair: bool, without_base: bool) -> HTMLResponse:
    """« Lancer le jalon » avec des DAGs à créer : la création part, l'enchaînement attend qu'ils existent (_await_creation)."""
    with _chain_departure(dag_ids, stack, d) as refusal:
        if refusal:
            return _result(request, ActionResult(False, refusal, simulated=False))
        opened = _open_creation(d, new, branch, mappings=True)
        if not opened.result.ok or not opened.result.run_id:
            return _result(request, ActionResult(False, f"Rien n'est lancé : {opened.result.message}", simulated=False))
        n = len(opened.names)
        first = Step(f"Création de {n} DAG{'s' if n > 1 else ''}", dag_chain.CREATING, creates=opened.names, creator=int(opened.result.run_id),
                     hold=f"DAGs créés, mais rien n'est lancé. {opened.said}" if opened.trouble else "")
        chain = dag_chains.start(d.slug, d.client, stack, [first, *(Step(x) for x in dag_ids)], repair=repair, without_base=without_base)
    _follow_creation(chain)
    made = ", ".join(map(dag_creation.label, opened.names))
    after = "mais rien ne partira tout seul" if opened.trouble else f"puis tout part dans l'ordre sur {stack}"
    response = _result(request, ActionResult(not opened.trouble, f"Enchaînement #{chain.id} : je crée d'abord {made}, {after}. À suivre dans « En cours ».{' ' + opened.said if opened.said else ''}", simulated=False))
    response.headers["HX-Trigger"] = _creation_event(opened.names)
    return response if opened.trouble else _gone(response)


@app.post("/agents/chaines/{chain_id}/continuer", response_class=HTMLResponse)
def chain_resume(request: Request, sent: Sent, chain_id: int, base: str = Form("")):
    """Continue un enchaînement arrêté : ses DAGs non lancés repartent, sans relancer celui qui l'a arrêté (on passe outre)."""
    if not (chain := dag_chains.get(chain_id)):
        raise HTTPException(404, f"Enchaînement #{chain_id} inconnu")
    if waiting := _chain_base_answer(request, chain, base, sent):
        return waiting
    d, left = fiches.get_deployment(chain.slug), chain.left if chain.resumable else []
    with _chain_departure(left, chain.padoa_env, d, next(iter(left), "")) as refusal:
        ok, message = (False, refusal) if refusal else dag_chains.resume(chain_id, without_base=base == WITHOUT_BASE)
    return _result(request, ActionResult(ok, message, simulated=False))


RESUME = "reprendre"  # mode d'une relance : seulement les tâches en échec ; sinon, tout le DAG


def _rerun(watch, mode: str = "", ready=None, checked: bool = False) -> ActionResult:
    """Refait le run fini de ce suivi, sans en créer un autre (DagWatcher.rerun) : tout le DAG, ou les seules tâches en échec
    (RESUME). Mêmes refus qu'un lancement ; checked : on vient de demander à Airflow si ce DAG tourne (_chain_departure). kind
    MISSING : Airflow n'a plus ce run."""
    if watch.padoa_env not in _test_stacks():
        return ActionResult(False, f"Un run sur {watch.padoa_env} se relance dans Airflow, pas d'ici.", simulated=False)
    if mode == RESUME and not watch.resumable:
        return ActionResult(False, f"{watch.dag_id} ne peut pas reprendre là où il en était : relance-le en entier.", simulated=False)
    with _departure(watch.dag_id, watch.padoa_env, fiches.get_deployment(watch.slug)) as refusal:
        if refusal := refusal or not checked and _runs_already(watch.dag_id, watch.padoa_env):
            return ActionResult(False, refusal, simulated=False)
        return dag_watch.rerun(watch.id, lambda dag_id, run_id: airflow.rerun(dag_id, run_id, mode == RESUME), ready)


def _rerun_chain(chain, without_base: bool, mode: str = "") -> tuple[bool, str]:
    """Relance le DAG sur lequel un enchaînement s'est arrêté, puis sa suite. Le même run repart ; un DAG qui n'était pas parti, ou
    dont Airflow n'a plus le run, en prend un nouveau. Refusé, l'enchaînement reste comme il est."""
    step = chain.stopped_step if chain.rerunnable else None
    again, after = step.dag_id if step else "", ", la suite après lui" if chain.left else ""
    with _chain_departure([again, *chain.left] if again else [], chain.padoa_env, fiches.get_deployment(chain.slug), again) as refusal:
        if refusal:
            return False, refusal
        if step and step.watch_id and (watch := dag_watch.get(step.watch_id)) and not watch.running:
            result = _rerun(watch, mode, lambda w: dag_chains.rerunning(chain.id, w, without_base), checked=True)
            if result.ok:
                return True, f"Enchaînement #{chain.id} reparti sur {chain.padoa_env} : {again} {'reprend ses tâches en échec' if mode == RESUME else 'relancé'}{after}."
            if result.kind != MISSING:
                return False, result.message
        return dag_chains.rerun(chain.id, without_base=without_base)


@app.post("/agents/suivis/{watch_id}/relancer", response_class=HTMLResponse)
def dag_rerun(request: Request, sent: Sent, watch_id: int, mode: str = Form(""), base: str = Form("")):
    """Relance un DAG fini : le même run et le même suivi repartent. Airflow n'a plus ce run : un nouveau part à sa place."""
    watch = _watch_or_404(watch_id)
    d = fiches.get_deployment(watch.slug)
    if waiting := _base_answer(request, d, base, sent):
        return waiting
    result = _rerun(watch, mode)
    if result.kind == MISSING:
        result = _launch(watch.dag_id, watch.padoa_env, d, watch.card)
    return _launched(request, result, watch.padoa_env)


@app.post("/agents/chaines/{chain_id}/relancer", response_class=HTMLResponse)
def chain_rerun(request: Request, sent: Sent, chain_id: int, mode: str = Form(""), base: str = Form("")):
    """Relance le DAG sur lequel l'enchaînement s'est arrêté, puis continue, sans nouvel enchaînement : après un échec, une
    réparation validée ou un correctif fait à la main. mode : RESUME, seulement ses tâches en échec."""
    if not (chain := dag_chains.get(chain_id)):
        raise HTTPException(404, f"Enchaînement #{chain_id} inconnu")
    if waiting := _chain_base_answer(request, chain, base, sent):
        return waiting
    ok, message = _rerun_chain(chain, base == WITHOUT_BASE, mode)
    return _result(request, ActionResult(ok, message, simulated=False))


def _soft_issues(watch) -> str:
    """Ce que le compte rendu d'un run vert relève de réparable (ChainRunner.reviewer) : ses lignes non liées par un lien
    obligatoire, d'après le tableau du compare de son rapport de fin. "" : rien, l'enchaînement continue sans agent. Des
    mappings manquants seuls ne lancent pas d'agent : choisir une valeur est un choix métier, ils restent dans le rapport
    des DAGs."""
    n = dag_report.unlinked_mandatory(dag_watch.report(watch))
    return f"{n} ligne{'s' if n > 1 else ''} non liée{'s' if n > 1 else ''} par un lien obligatoire" if n else ""


def _start_repair(chain, step, watch) -> tuple[int | None, str, str]:
    """Réparation automatique d'un DAG d'un enchaînement (ChainRunner.repairer) : en échec, ou vert avec des erreurs non
    bloquantes dans son compte rendu (step.soft). Fait écrire les fichiers masqués du run (fiche d'erreur, rapport de fin),
    puis lance l'agent dans le clone. Renvoie (numéro de l'agent, commit du clone au départ, "") ou (None, "", ce qui
    empêche de réparer). Appelé hors de toute requête, par le fil du suivi qui vient de finir."""
    d = fiches.get_deployment(chain.slug)
    if not d:
        return None, "", "fiche du client introuvable"
    soft = bool(getattr(step, "soft", False))
    if watch.status != ("vert" if soft else "en échec ou incomplet"):
        return None, "", f"le suivi a fini « {watch.status} », pas sur un échec du DAG"
    if (problem := claude.problem()):
        return None, "", problem
    checkout = dag_source.current()
    branch = checkout.label if checkout else ""
    if (why := dag_repair.blocked(branch)):
        return None, "", why
    repo = claude.orchestrator_dir
    sheet, report = dag_repair.prepare(watch.dag_id, watch.run_id, repo, dag_watch.state_dir, dag_watch.airflow_env)
    if soft and not report:
        return None, "", "pas de rapport de fin masqué pour ce run"
    if not soft and not sheet:
        return None, "", "pas de fiche d'erreur (aucune tâche en échec lisible, ou Airflow n'a pas répondu)"
    if not getattr(chain, "running", True) or getattr(step, "status", REPAIRING) != REPAIRING:
        return None, "", "l'enchaînement a été arrêté pendant la préparation"  # écrire la fiche prend du temps : pas d'agent pour une chaîne arrêtée
    with _repair_gate:
        creating = next((r for r in claude.runs if r.running and r.category == dag_creation.CATEGORY), None)
        if busy := _clone_edited() or ("une création de DAG est en cours dans le clone" if creating else ""):
            return None, "", busy
        base, before = dag_repair.head(repo), dag_repair.dirty_state(repo)
        brief = dag_repair.brief(d, watch.dag_id, chain.padoa_env, branch, step.repairs, sheet, report, chain.id, issues=step.message if soft else "")
        result = claude.launch_about(brief, dag_repair.title(d, watch.dag_id), d.slug, dag_repair.CATEGORY, dag_repair.grants(dag_watch.state_dir), edits=True,
                                     denied=dag_repair.DENIED, forbid=dag_repair.NOT_KEPT)
    if not result.ok or not result.run_id:
        return None, "", result.message
    _repair_starts[int(result.run_id)] = (branch, before)
    repair_log.add(repairs.Repair(int(result.run_id), d.slug, watch.dag_id, chain.padoa_env, datetime.now(), step.message or watch.summary))
    return int(result.run_id), base, ""


def _repair_verdict(run, step, customers: list[str]) -> tuple[bool, str]:
    """Ce que Jarvis fait de la fin d'un agent de réparation : (relancer le DAG ?, ce qu'il en dit). Il ne croit pas l'agent
    sur parole : « corrigé » ne vaut que s'il y a un commit, et seulement dans des fichiers propres au client."""
    if run.group == KO:
        return False, f"l'agent s'est arrêté ({run.status}) : relis sa carte"
    kind, note = dag_repair.outcome(run.summary)
    repo = claude.orchestrator_dir
    branch, before = _repair_starts.get(run.id, ("", None))
    some = lambda files: ", ".join(files[:4]) + (f" et {len(files) - 4} autre(s)" if len(files) > 4 else "")
    if before is None:  # Jarvis a été relancé entre-temps : il ne sait plus ce qui était déjà modifié dans le clone
        return False, f"{kind}, mais Jarvis a été relancé pendant la réparation et ne peut plus vérifier ce qu'elle a touché : {note}"
    if (now := dag_repair.branch(repo)) != branch:
        return False, f"le clone a changé de branche pendant la réparation ({branch} → {now or 'aucune'}) : {note}"
    # L'Airflow local exécute le clone tel qu'il est : ce qui est modifié sans être commité compte autant qu'un commit.
    committed, loose = dag_repair.committed_files(repo, step.repair_base), dag_repair.uncommitted_changes(repo, before)
    if kind == dag_repair.TRANSIENT:
        if committed or loose:
            return False, f"« passager » annoncé, mais des fichiers ont changé ({some(committed + loose)}) : {note}"
        return True, f"échec passager, relancé sans rien changer : {note}"
    if kind != dag_repair.FIXED:
        return False, f"{kind} : {note}"
    if loose:
        return False, f"des modifications ne sont pas commitées ({some(loose)}) : {note}"
    if not committed:
        return False, f"correctif annoncé, mais rien n'est commité : {note}"
    if (outside := dag_repair.shared(committed, customers)):
        return False, f"code partagé touché, à valider avant de relancer : {some(outside)}"
    return True, f"corrigé dans {len(committed)} fichier(s) du client : {note}"


def _agent_ended(run) -> None:
    """Fin d'un passage d'agent (ClaudeRunner.on_end). Pour un agent de réparation dont l'enchaînement attend : le DAG
    repart si le correctif est sûr, et celui-ci part sur la PR de la branche ; sinon l'enchaînement s'arrête sur
    « réparation à valider ». Pour une création de DAG : voir _creation_ended."""
    if run.category == dag_creation.CATEGORY:
        return _creation_ended(run)
    if run.category != dag_repair.CATEGORY:
        return
    if run.id in _asking:  # il n'écrivait que ses requêtes : sa conclusion d'avant reste, quoi qu'il se passe dans le clone
        _asking.discard(run.id)
        _keep_checks(run)
        if (repair := repair_log.get(run.id)) and repair.checks:
            notifications.add(f"requetes:{run.id}:{run.ended_at.isoformat()}", "dag", "info", f"Requêtes prêtes · {repair.dag_id}", "Lance-les depuis le rapport, puis tranche.",
                              cockpit.card_url(repair.slug, "reparations", "toutes"), run.client)
        return
    found = next(((c, s) for c, s in dag_chains.repairing() if s.repair_run == run.id), None)
    if not found:
        return _followup_ended(run) if run.id in _repair_followups else _stopped_repair_ended(run)
    chain, step = found
    d = fiches.get_deployment(chain.slug)
    relaunch, note = _repair_verdict(run, step, d.orchestrator if d else [])
    # Un DAG qui était vert (erreur non bloquante) et que l'agent n'a pas su réparer sans rien toucher : la chaîne continue.
    proceed = bool(getattr(step, "soft", False)) and not relaunch and _repair_untouched(run, step)
    kind, cause = dag_repair.outcome(run.summary)
    if run.group == KO:
        kind, cause = repairs.STOPPED, run.status
    elif not relaunch and kind in (dag_repair.FIXED, dag_repair.TRANSIENT):  # annoncé, mais Jarvis n'a pas pu s'y fier
        kind, cause = dag_repair.TO_VALIDATE, note
    _first_pass_concluded(run, step, kind, cause, told=relaunch)  # noté avant la relance : le run de vérification est le premier qui part après
    if dag_chains.repair_ended(run.id, relaunch, f"non réparé, l'enchaînement continue · {note}" if proceed else note, proceed):
        branch, _ = _repair_starts.pop(run.id, ("", None))
        if relaunch and branch and d and dag_repair.outcome(run.summary)[0] == dag_repair.FIXED:  # le correctif est déjà commité par l'agent
            branch_prs.update_later(branch, d.slug, _customer(d))


def _first_pass_concluded(run, step, kind: str, cause: str, told: bool = False) -> None:
    """Note la fin du premier passage d'un agent de réparation, d'après l'état du clone relevé à son départ."""
    repo, (began, before) = claude.orchestrator_dir, _repair_starts.get(run.id, ("", None))
    base = step.repair_base if not began or dag_repair.branch(repo) == began else ""  # les commits d'une autre branche ne sont pas les siens
    _repair_concluded(run, kind, cause, base, dag_repair.uncommitted_changes(repo, before) if before is not None else [], told=told)
    if before is not None:
        _keep_left(run.id, before)


def _keep_left(agent: int, before: dict[str, str]) -> None:
    """Retient ce que l'agent laisse sans commit : les fichiers propres à son départ (before), ou déjà laissés par lui et intacts
    depuis. Un fichier que la personne modifiait aussi n'en est pas."""
    mine = _repair_left.get(agent, {})
    _repair_left[agent] = {f: h for f, h in dag_repair.dirty_state(claude.orchestrator_dir).items()
                           if f not in before or f in mine and mine[f] == before[f]}


def _stopped_repair_ended(run) -> None:
    """Fin d'un agent de réparation dont l'enchaînement a été arrêté à la main : son travail entre dans le rapport des
    réparations, à valider. Rien n'est envoyé ni relancé : la personne a demandé l'arrêt."""
    repair = repair_log.get(run.id)
    step = next((s for c in dag_chains.chains for s in c.steps if s.repair_run == run.id), None)
    if not repair or repair.ended_at or not step:  # sans étape : son numéro n'est pas encore noté, _repair_recheck repassera
        return
    d = fiches.get_deployment(repair.slug)
    sure, note = _repair_verdict(run, step, d.orchestrator if d else [])
    kind, cause = dag_repair.outcome(run.summary)
    if run.group == KO:
        kind, cause = repairs.STOPPED, run.status
    elif kind == dag_repair.FIXED:
        kind, cause = dag_repair.TO_VALIDATE, f"enchaînement arrêté, rien n'est envoyé ni relancé : {note}"
    elif kind == dag_repair.TRANSIENT and not sure:
        kind, cause = dag_repair.TO_VALIDATE, note
    _first_pass_concluded(run, step, kind, cause)
    _repair_starts.pop(run.id, None)


def _keep_checks(run) -> None:
    repair_log.keep_checks(run.id, dag_repair.checks(run.summary), dag_repair.no_check(run.summary))


def _ask_checks(repair) -> ActionResult:
    """Demande à l'agent les requêtes qui prouvent sa cause. Il les écrit, il ne les lance pas."""
    if (run := claude.get(repair.agent)) and run.running:  # rien à marquer : le passage en cours a déjà son rôle
        return ActionResult(False, f"L'agent #{run.id} travaille déjà : attends sa fin.", simulated=False)
    _asking.add(repair.agent)
    repair_log.checks_asked(repair)
    result = claude.say(repair.agent, dag_repair.ASK_CHECKS)
    if not result.ok:
        _asking.discard(repair.agent)
        repair_log.checks_asked(repair, False)
    return result


def _prepare_checks(agent: int) -> None:
    """Une cause à vérifier arrive sans requête : Jarvis la demande aussitôt à l'agent, une seule fois, pour qu'elle soit prête
    quand la personne ouvre le rapport."""
    run, repair = claude.get(agent), repair_log.get(agent)
    if run and not run.running and repair and repair.lacks_checks and not repair.asked:
        _ask_checks(repair)


def _prepare_missing_checks() -> None:
    """Au démarrage : pareil pour les réparations des derniers jours qui attendent encore une décision."""
    for slug in {r.slug for r in repair_log.items if r.lacks_checks and not r.asked}:
        for row in _repair_rows(slug, days=7):
            if row.undecided:
                _prepare_checks(row.repair.agent)


def _repair_concluded(run, kind: str, cause: str, base: str, loose: list[str], told: bool = False):
    """Note la conclusion d'une réparation dans son rapport, avec ses commits depuis base et ce qu'elle laisse sans commit (loose) ; told : le DAG repart, c'est la fin de ce run qui sera annoncée."""
    repo = claude.orchestrator_dir
    repair = repair_log.conclude(run.id, kind, cause, dag_repair.committed_files(repo, base), dag_repair.branch(repo), dag_repair.commits(repo, base), loose)
    _keep_checks(run)
    if repair and not told:
        notifications.add(f"reparation:{run.id}:{repair.ended_at.isoformat()}", "dag", "warning", f"{repairs.CONCLUSIONS[kind][1]} · {repair.dag_id}",
                          cause[:400], cockpit.card_url(repair.slug, "reparations", "toutes"), run.client)
    return repair


def _agent_resumed(run) -> None:
    """La personne écrit à un agent de réparation qui avait fini : l'état du clone est relevé avant qu'il reparte."""
    if run.category == dag_repair.CATEGORY and run.id not in _asking:  # ses requêtes ne changent rien au clone
        repo = claude.orchestrator_dir
        _repair_followups[run.id] = (dag_repair.branch(repo), dag_repair.head(repo), dag_repair.dirty_state(repo))


def _followup_ended(run) -> None:
    """Fin d'un agent de réparation repris par un message (« applique ta proposition »). S'il a commité, code partagé compris
    puisque la personne l'a demandé : le commit part sur la PR de la branche et le DAG est relancé pour vérifier."""
    start, repair = _repair_followups.pop(run.id, None), repair_log.get(run.id)
    if not start or not repair:
        return
    branch, base, before = start
    repo, d = claude.orchestrator_dir, fiches.get_deployment(repair.slug)
    kind, cause = dag_repair.outcome(run.summary)
    files, loose = dag_repair.committed_files(repo, base), dag_repair.uncommitted_changes(repo, before)
    # Ce qu'il avait laissé sans commit et vient de committer n'est plus en attente, si personne n'y a touché entre-temps.
    left, now = _repair_left.get(run.id, {}), dag_repair.dirty_state(repo) if loose else {}
    loose = [f for f in loose if not (f in files and f not in now and f in left and left[f] == before.get(f))]
    _keep_left(run.id, before)
    if run.group != KO and not (files or loose or dag_repair.concluded(run.summary)):
        return _keep_checks(run)  # il a seulement répondu à une question : sa conclusion, et le run qui l'a vérifiée, restent
    if run.group == KO:
        kind, cause = repairs.STOPPED, run.status
    elif dag_repair.branch(repo) != branch or dag_repair.blocked(branch):
        kind, cause, base = dag_repair.TO_VALIDATE, f"le clone n'est plus sur la branche de départ ({branch or 'aucune'}) : {cause}", ""
    elif loose:
        kind, cause = dag_repair.TO_VALIDATE, f"des fichiers modifiés ne sont pas commités ({', '.join(loose[:4])}) : {cause}"
    elif files:
        repair = _repair_concluded(run, dag_repair.FIXED, cause, base, loose, told=True)
        if d:
            branch_prs.update_later(branch, d.slug, _customer(d))
        _verify_repair(repair)
        return
    elif kind == dag_repair.FIXED and not repair.files:
        kind, cause = dag_repair.TO_VALIDATE, f"correctif annoncé, mais rien n'est commité : {cause}"
    _repair_concluded(run, kind, cause, base, loose)


def _verify_repair(repair, without_base: bool = False) -> tuple[bool, str]:
    """Relance le DAG d'une réparation, sur le même environnement de test : l'enchaînement arrêté dessus repart, sinon le DAG
    seul. Renvoie (relancé, ce qu'on en dit)."""
    chain = next((c for c in dag_chains.chains if c.to_validate and c.stopped_step.repair_run == repair.agent), None)
    without_base = without_base or bool(chain and chain.without_base)
    if repair.padoa_env not in _test_stacks():
        ok, message = False, f"pas de relance automatique sur {repair.padoa_env}"
    elif not without_base and (closed := _base_check(fiches.get_deployment(repair.slug))[0]):
        ok, message = False, closed  # personne à qui demander ici : « Lancer le DAG » le proposera
    elif chain:
        ok, message = _rerun_chain(chain, without_base)
    else:
        result, _ = _launch_watched(repair.dag_id, repair.padoa_env, fiches.get_deployment(repair.slug), f"Vérification de la réparation #{repair.agent}")
        ok, message = result.ok, result.message
    repair_log.not_relaunched(repair, "" if ok else message)
    return ok, message


def _still_wrong(watch) -> str:
    """L'erreur que montre un run fini : son échec, ou ce que son compte rendu relève s'il est vert ; "" : aucune."""
    return _soft_issues(watch) if watch.group == DONE else (watch.summary or watch.status)


def _repair_rows(slug: str, days: int | None = None) -> list:
    return repair_log.rows(slug, dag_watch.watches, _still_wrong, days)


def _watch_ended(watch) -> None:
    """Fin d'un run suivi : l'enchaînement avance, et si ce run vérifiait une réparation, le résultat est annoncé."""
    dag_chains.watch_ended(watch)
    if row := next((r for r in _repair_rows(watch.slug) if r.after and r.after.id == watch.id), None):
        notifications.add(f"verification:{row.repair.agent}:{watch.id}", "dag", "urgent" if row.still else "info", f"{row.label} · {watch.dag_id}",
                          (row.still or row.repair.note)[:400], cockpit.card_url(watch.slug, "reparations", "toutes"), watch.client)


def _repair_untouched(run, step) -> bool:
    """L'agent de réparation n'a rien changé dans le clone : ni commit, ni modification, ni branche. Faux dans le doute
    (Jarvis relancé entre-temps)."""
    branch, before = _repair_starts.get(run.id, ("", None))
    repo = claude.orchestrator_dir
    return (before is not None and dag_repair.branch(repo) == branch
            and not dag_repair.committed_files(repo, step.repair_base) and not dag_repair.uncommitted_changes(repo, before))


def _repair_recheck(run_id: int) -> None:
    """Une réparation vient d'être notée dans son enchaînement (ChainRunner.repair_started) : si son agent a déjà fini
    (échec immédiat), sa fin est passée avant que la chaîne connaisse son numéro ; on la rejoue."""
    run = claude.get(run_id)
    if run and not run.running:
        _agent_ended(run)


def _reconcile_repairs() -> None:
    """Au démarrage de Jarvis : une réparation dont l'agent a fini (ou disparu) pendant l'arrêt est rattrapée."""
    for chain, step in dag_chains.repairing():
        run = claude.get(step.repair_run) if step.repair_run else None
        if not run and dag_chains.is_preparing(step):
            continue  # un suivi repris au démarrage vient de finir : sa fiche d'erreur s'écrit en ce moment
        if not run:
            dag_chains.interrupt_repair(chain, step, "Jarvis a été relancé pendant la réparation : relance le DAG ou passe outre")
        elif not run.running:
            _agent_ended(run)
    # Celles que plus aucun enchaînement n'attend (arrêté à la main) : sans ça, elles « travaillent » pour toujours.
    waiting = {s.repair_run for _, s in dag_chains.repairing()}
    for repair in [r for r in repair_log.items if not r.ended_at and r.agent not in waiting]:
        run = claude.get(repair.agent)
        if run and run.running:
            continue
        if run:
            _stopped_repair_ended(run)
        if not repair.ended_at:
            repair_log.conclude(repair.agent, repairs.STOPPED, "Jarvis a été relancé pendant la réparation", [], "", [], [])


@app.post("/agents/chaines/{chain_id}/abandonner", response_class=HTMLResponse)
def chain_abandon(request: Request, chain_id: int):
    """« Ne pas continuer » un enchaînement arrêté : sa suite n'est pas lancée, il passe dans l'historique."""
    if not dag_chains.get(chain_id):
        raise HTTPException(404, f"Enchaînement #{chain_id} inconnu")
    ok, message = dag_chains.abandon(chain_id)
    return _result(request, ActionResult(ok, message, simulated=False))


@app.post("/agents/chaines/{chain_id}/arreter")
def chain_stop(chain_id: int):
    if not dag_chains.get(chain_id):
        raise HTTPException(404, f"Enchaînement #{chain_id} inconnu")
    dag_chains.stop(chain_id)
    return RedirectResponse(f"/agents#chaine-{chain_id}", status_code=303)


@app.post("/actions/claude/{slug}/{resource}", response_class=HTMLResponse)
def launch_claude(request: Request, slug: str, resource: str):
    return _result(request, claude.launch(_get(slug), resource))


def _retour(slug: str, retour_id: str):
    d = _get(slug)
    retour = next((r for r in d.retours if r.id == retour_id), None)
    if retour is None:
        raise HTTPException(404, f"Retour inconnu : {retour_id}")
    return d, retour


TICKET_KINDS = ("retour", "action")


def ticket_url(slug: str, kind: str, ref: str) -> str:
    return f"/bau/demande/{ref}" if slug == bau.KEY else f"/deploiements/{slug}/ticket/{kind}/{ref}"


def run_origin(run) -> str:
    """D'où vient un agent : la demande BAU qu'il traite, la recette de son client, ou sa session de la page Claude."""
    if run.slug == FREE_KEY:
        return f"/claude/{run.id}"
    if run.slug == bau.KEY:
        return f"/bau/demande/{run.subject.removeprefix('demande ')}" if run.subject.startswith("demande ") else "/bau"
    return f"/deploiements/{run.slug}/recette"


templates.env.globals["run_origin"] = run_origin
templates.env.globals["passage_label"] = lambda kind: PASSAGES.get(kind, ("", ""))[1]  # « ta réponse », « ton message » ; relance : vide


templates.env.globals["ticket_url"] = ticket_url
templates.env.globals["perso"] = personal
templates.env.globals["note_mark"] = note_mark


def _find_ticket(d: Deployment, kind: str, ref: str):
    items = d.retours if kind == "retour" else d.actions
    return next((i for i in items if (i.id if kind == "retour" else i.ref) == ref.upper()), None)


def _ticket_item(slug: str, kind: str, ref: str):
    """(fiche, retour ou carte) ; 404 si le type, le client ou le ticket est inconnu. Une demande BAU (slug bau.KEY) : (bau.SPACE, demande)."""
    if slug == bau.KEY:
        return bau.SPACE, _demande(ref)
    if kind not in TICKET_KINDS:
        raise HTTPException(404, f"Type inconnu : {kind}")
    d = _get(slug)
    item = _find_ticket(d, kind, ref)
    if item is None:
        raise HTTPException(404, f"{'Retour' if kind == 'retour' else 'Carte'} {ref} introuvable chez {d.client}")
    return d, item


def _ticket_label(kind: str, item) -> str:
    return item.label if kind == "retour" else item.title


@app.get("/deploiements/{slug}/ticket/{kind}/{ref}", response_class=HTMLResponse)
def ticket(request: Request, slug: str, kind: str, ref: str, agent: bool = False):
    """Tout ce qu'on sait d'un retour ou d'une carte d'action : fiche, contenu, agents, historique.
    Panneau latéral quand la page l'appelle (htmx), page entière sinon (lien ouvert dans un nouvel onglet).
    agent=1 (commande « >agent » de la palette) : le bloc « Lancer un agent » arrive déplié, brief chargé, et prend le focus."""
    if slug == bau.KEY:  # une demande BAU a sa propre page
        return RedirectResponse(ticket_url(slug, kind, ref))
    d, item = _ticket_item(slug, kind, ref)
    history = [c for c in changes_since(d, settings.deployments_dir, datetime.min) if c.notion_url == notion_link(item.notion_url)]
    runs = [r for r in claude.runs if r.slug == slug and r.subject == f"retour {ref.upper()}"] if kind == "retour" else []
    context = {"d": d, "kind": kind, "item": item, "history": history, "runs": runs, "today": date.today(), "open_agent": agent}
    if request.headers.get("HX-Request"):
        return templates.TemplateResponse(request, "_ticket.html", context)
    return _render(request, "ticket.html", f"/deploiements/{slug}", **context)


@app.get("/deploiements/{slug}/recette/{retour_id}/brief", response_class=HTMLResponse)
def agent_brief(request: Request, slug: str, retour_id: str):
    """Formulaire de l'agent, brief pré-rempli : chargé à l'ouverture du bloc pour ne pas alourdir la page."""
    d, r = _retour(slug, retour_id)
    branch = claude.retour_branch(d, r)
    return _agent_form(request, retour_prompt(d, r, branch=branch), branch, f"agent-{d.slug}-{r.id}",
                       f"/actions/agent-retour/{d.slug}/{r.id}", f"le retour {r.id}", "ce retour")


def _agent_form(request: Request, brief_text: str, branch: str, out: str, post_url: str, what: str, this: str) -> HTMLResponse:
    """Formulaire de lancement d'un agent (retour de recette ou demande BAU). Ce qui empêcherait le lancement, et l'agent
    déjà lancé sur la branche, sont dits avant le clic, pas après. out : id du bloc de résultat ; what : « le retour R-02 »."""
    previous, problem = claude.latest_on(branch), claude.problem()
    blocker = problem or (f"Un agent travaille déjà sur la branche {branch} : attends sa fin ou arrête-le." if previous and previous.running else "")
    return templates.TemplateResponse(request, "_agent_form.html", {
        "brief": brief_text, "to_fill": TO_FILL, "branch": branch, "problem": problem, "blocker": blocker, "out": out, "post_url": post_url,
        "what": what, "this": this, "previous": previous, "waiting": bool(previous) and previous.status == WAITING})


@app.post("/actions/agent-retour/{slug}/{retour_id}", response_class=HTMLResponse)
def launch_agent_on_retour(request: Request, slug: str, retour_id: str, description: str = Form(""), prompt: str = Form("")):
    d, retour = _retour(slug, retour_id)
    if not retour.is_open:
        return _result(request, ActionResult(False, f"Retour {retour_id} déjà clos ({retour.status})", simulated=False))
    if TO_FILL in prompt:
        return _result(request, ActionResult(False, f"Le brief contient encore « {TO_FILL} » : complète-le avant de lancer.", simulated=False))
    if not prompt.strip() and not description.strip() and not retour.content:
        return _result(request, ActionResult(False, "Ce retour n'a pas de contenu dans Notion : écris le descriptif du bug.", simulated=False))
    return _result(request, claude.launch_retour(d, retour, description, prompt))


def _refresh(slugs: list[str], auto: bool = False) -> tuple[bool, str]:
    """auto : synchro lancée par l'app elle-même (toutes les heures) ; l'échec d'un client n'est signalé qu'une fois par jour."""
    token = notion_api.load_token()
    if not token:  # sans jeton : routine Claude Code, voir refresh_by_routine
        return False, "Jeton Notion absent : renseigne NOTION_TOKEN dans Réglages."
    if not _refresh_lock.acquire(blocking=False):
        return False, "Un rafraîchissement est déjà en cours."
    try:
        _guarded("Clés orchestrator des clients rafraîchis", lambda: _complete_orchestrator_keys(slugs))
        notion = notion_api.NotionClient(token)
        done, errors = [], []
        for slug in slugs:
            try:
                r = notion_api.refresh(slug, notion)
                done.append(f"{r['client']} : {r['cartes']} cartes, {r['retours']} retours ({r['secondes']} s)")
            except Exception as e:  # le message est affiché ; la fiche existante reste en place
                errors.append(f"{slug} : {e}")
                when = f"auto:{datetime.now():%Y-%m-%d}" if auto else datetime.now().isoformat(timespec="minutes")
                notifications.add(f"refresh-fail:{slug}:{when}", "sync", "urgent",
                                  f"{slug} · rafraîchissement Notion en échec", str(e)[:300], f"/deploiements/{slug}", slug)
        return not errors, " · ".join(done + [f"ÉCHEC {e}" for e in errors])
    finally:
        _refresh_lock.release()


def _sync_status(request: Request, running: bool, ok: bool, message: str, simulated: bool = False, reload: bool = False) -> HTMLResponse:
    """État de la routine sous le bouton : un cercle d'avancement qui se met à jour seul tant qu'elle tourne. À la fin, le
    message reste affiché ; après une vraie réussite (reload), la page se recharge 3 s plus tard pour montrer les données."""
    return templates.TemplateResponse(request, "_sync_status.html", {"running": running, "ok": ok, "message": message,
                                                                     "simulated": simulated, "reload": reload,
                                                                     "progress": sync_routine.progress() if running else None})


def refresh_by_routine(request: Request, d: Deployment | None = None) -> HTMLResponse | None:
    """Sans jeton Notion : la routine, pour ce client seulement ou pour tous ceux de l'app ; None si un jeton permet l'API."""
    if notion_api.load_token():
        return None
    r = _start_routine(d.slug, d.client) if d else _start_routine()
    return _sync_status(request, r.ok and not r.simulated, r.ok, r.message, r.simulated)


@app.get("/actions/rafraichir/etat", response_class=HTMLResponse)
def refresh_status(request: Request):
    if sync_routine.running:
        return _sync_status(request, True, True, "Synchro Notion en cours…")
    state = sync_routine.state()
    if state.get("running"):  # lancée avant un redémarrage de Jarvis : plus suivie par ce processus
        return _sync_status(request, False, False, "Synchro interrompue : Jarvis a redémarré pendant qu'elle tournait. Relance-la.")
    ok = bool(state.get("ok"))
    if ok:
        return _sync_status(request, False, True, "Synchro terminée : la page se recharge…", reload=True)
    return _sync_status(request, False, False, "Synchro en échec · " + (state.get("summary") or "voir data/notion/routine.log"))


@app.post("/actions/rafraichir", response_class=HTMLResponse)
def refresh_all(request: Request):
    if (routine := refresh_by_routine(request)) is not None:
        return routine
    ok, message = _refresh(notion_api.clients())
    response = _result(request, ActionResult(ok, message, simulated=False))
    if ok:
        response.headers["HX-Refresh"] = "true"
    return response


@app.post("/actions/rafraichir/{slug}", response_class=HTMLResponse)
def refresh_one(request: Request, slug: str):
    d = _get(slug)
    if d.archived:  # la routine ne le lirait pas ; par l'API, il serait resynchronisé alors qu'on ne le suit plus
        return _result(request, ActionResult(False, f"{d.client} est archivé : désarchive-le pour le rafraîchir.", simulated=False))
    if (routine := refresh_by_routine(request, d)) is not None:  # la fiche d'un client ne relit que lui
        return routine
    ok, message = _refresh([slug])
    response = _result(request, ActionResult(ok, message, simulated=False))
    if ok:
        response.headers["HX-Refresh"] = "true"
    return response


# ============================================================ BAU : demandes de l'équipe (bau.py)
def _bau_fiches(request: Request, board: bau.Board) -> dict[str, str]:
    """Client lié à une demande (son nom de domaine Padoa) → identifiant de sa fiche, quand ce client est suivi ici."""
    slugs = {d.slug for d in _deployments(request)}
    names = {name for x in board.demandes for name in x.clients}
    return {name: slug for name in names if (slug := client_config.slugify(name.split(".")[0])) in slugs}


@app.get("/bau", response_class=HTMLResponse)
def bau_page(request: Request):
    """Demandes de la page BAU suivie (base Notion « Equipes OPS - Actions internes »), en liste ou en kanban."""
    board = bau.load()
    view = _list_view(request, "bau")
    # Squad choisie (vue Notion de la squad, lue par la synchro) ; gardée comme Liste / Kanban, à part : « ?squad= » = toute l'équipe.
    squad = board.squad(_views(request, "bau", "squad")["squad"])
    demandes = squad[1] if squad else board.demandes
    columns = kanban_columns([(None, x) for x in demandes], bau.STATUSES) if view["vue"] == "kanban" else []
    return _render(request, "bau.html", "/bau", board=board, demandes=demandes, space=_bau_space(),
                   descriptions_progress=descriptions.progress(board.demandes), squad=squad[0] if squad else "",
                   squads=[(bau.squad_slug(name), name) for name in board.squads], columns=columns,
                   fiche_of=_bau_fiches(request, board), bau_ready=sync_routine.problem() is None, setting=bau.SETTING,
                   pins=_bau_pins(), **view)


def _demande(ref: str) -> bau.Demande:
    x = bau.load().get(ref)
    if x is None:
        raise HTTPException(404, f"Demande {ref} introuvable")
    return x


def _bau_pins() -> list[dict]:
    """Demandes épinglées ; « item » vaut None quand la demande n'est plus dans la page BAU (reste à désépingler)."""
    board = bau.load()
    return [{**p, "item": (x := board.get(p["ref"])), "label": x.title if x else p["ref"]} for p in personal.pins(bau.KEY)]


@app.get("/bau/demande/{ref}", response_class=HTMLResponse)
def bau_demande(request: Request, ref: str):
    """Ce qu'on sait d'une demande : panneau latéral quand la page l'appelle (htmx), page entière sinon."""
    x = _demande(ref)
    runs = [r for r in claude.runs if r.slug == bau.KEY and r.subject == f"demande {x.ref}"]
    context = {"x": x, "fiche_of": _bau_fiches(request, bau.load()), "today": date.today(),
               "d": bau.SPACE, "kind": "demande", "ref": x.ref, "runs": runs}  # d, kind, ref : épingle et rappels
    if request.headers.get("HX-Request"):
        return templates.TemplateResponse(request, "_demande.html", context)
    return _render(request, "demande.html", "/bau", **context)


def _bau_links_page(request: Request, links: bau.Links, vers: str, error: str = "", rows: dict | None = None) -> HTMLResponse:
    return _render(request, "bau_links.html", "/bau", vers=vers, error=error,
                   rows=rows or {"drive": links.drive, "notion": links.notion, "other": links.other})


@app.get("/bau/liens", response_class=HTMLResponse)
def bau_links(request: Request, vers: str = ""):
    """Liens de l'équipe BAU (Drive, pages Notion, autres) : ce que porte la fiche d'un client, pour une équipe sans client."""
    return _bau_links_page(request, bau.load_links(), _local_path(vers, "/bau"))


@app.post("/bau/liens", response_class=HTMLResponse)
async def bau_links_save(request: Request):
    form = await request.form()
    vers = _local_path(str(form.get("vers") or ""), "/bau")
    rows = {group: _form_rows(form, group) for group in ("drive", "notion", "other")}
    try:
        bau.save_links(bau.links_from_rows(rows))
    except client_config.ConfigError as e:
        return _bau_links_page(request, bau.load_links(), vers, str(e), rows)
    return RedirectResponse(vers, status_code=303)


@app.get("/bau/demande/{ref}/description", response_class=HTMLResponse)
def bau_description(request: Request, ref: str, relire: bool = False):
    """Description de la demande (corps de sa page Notion) : celle gardée si elle est à jour, sinon Jarvis la fait lire
    et la page redemande toutes les 3 secondes jusqu'à ce qu'elle arrive. relire : relit même si elle est à jour."""
    x = _demande(ref)
    if not _from_another_site(request.headers):  # une image posée sur un autre site ne fait pas travailler Claude
        descriptions.ensure(x, again=relire)
    return templates.TemplateResponse(request, "_demande_description.html", {
        "x": x, "saved": descriptions.saved(x.ref), "fresh": descriptions.is_fresh(x), "reading": descriptions.reading(x.ref),
        "problem": descriptions.problem()})


@app.get("/bau/demande/{ref}/brief", response_class=HTMLResponse)
def bau_agent_brief(request: Request, ref: str):
    """Formulaire de l'agent sur une demande, brief pré-rempli (avec sa description si Jarvis l'a lue) : chargé à
    l'ouverture du bloc, comme pour un retour."""
    x = _demande(ref)
    branch = claude.demande_branch(x)
    return _agent_form(request, demande_prompt(x, descriptions.text(x), branch=branch), branch, f"agent-bau-{x.ref}", f"/bau/demande/{x.ref}/agent",
                       f"la demande {x.ref}", "cette demande")


@app.post("/bau/demande/{ref}/agent", response_class=HTMLResponse)
def launch_agent_on_demande(request: Request, ref: str, description: str = Form(""), prompt: str = Form("")):
    x = _demande(ref)
    if not x.is_open:
        return _result(request, ActionResult(False, f"Demande {x.ref} déjà close ({x.status})", simulated=False))
    description = description.strip() or descriptions.text(x)
    if TO_FILL in (prompt.strip() or demande_prompt(x, description)):
        return _result(request, ActionResult(False, f"Le brief contient encore « {TO_FILL} » : colle le détail de la demande avant de lancer.", simulated=False))
    return _result(request, claude.launch_demande(x, description, prompt))


@app.post("/bau/synchro-auto", response_class=HTMLResponse)
def bau_auto_sync(request: Request, actif: str = Form("")):
    """Bouton « Synchro auto » de la page BAU : Jarvis relit les demandes tout seul, ou non (non par défaut)."""
    try:
        bau.set_auto_sync(actif == "1")
    except client_config.ConfigError as e:
        raise HTTPException(409, str(e)) from None
    return templates.TemplateResponse(request, "_auto_sync.html", {"d": _bau_space()})


def _bau_space():
    """Ce que le bouton « Synchro auto » attend d'un client (_auto_sync.html), pour les demandes BAU."""
    return SimpleNamespace(slug=bau.KEY, client="les demandes BAU", auto_sync=bau.auto_sync())


@app.post("/bau/rafraichir", response_class=HTMLResponse)
def bau_refresh(request: Request):
    """Relit les demandes dans Notion, elles seules. Toujours par la routine Claude Code : un jeton Notion ne lit que les
    bases du déploiement (notion_api)."""
    r = sync_routine.start(bau.KEY, "les demandes BAU")
    return _sync_status(request, r.ok and not r.simulated, r.ok, r.message, r.simulated)


# ============================================================ Perso : brief, épingles, notes, rappels
def _pinned(d: Deployment) -> list[dict]:
    """Tickets épinglés du client ; « item » vaut None quand le ticket a disparu de la fiche (reste à désépingler)."""
    return [{**p, "item": (item := _find_ticket(d, p["kind"], p["ref"])), "label": _ticket_label(p["kind"], item) if item else p["ref"]}
            for p in personal.pins(d.slug)]


templates.env.globals["pins_of"] = _pinned  # encart « Épinglés » de la synthèse d'une fiche


PADOA_STACKS = ("snap", "snap-recette", "integration")
PADOA_ENV_URL = "https://[stack]-[client].aodap-staging.fr/support"  # modèle par défaut ; réglage PADOA_ENV_URL pour le changer


def _env_links(d) -> list[tuple[str, str]]:
    """(environnement, adresse) des environnements Padoa d'un client, pour le bouton Environnements du dock.
    Modèle : réglage PADOA_ENV_URL, où [stack] est l'environnement et [client] le nom du client dans Jarvis (son slug). Vide : modèle par défaut ; pas en http(s) : aucun lien."""
    template = os.environ.get("PADOA_ENV_URL", "").strip() or PADOA_ENV_URL
    if not template.startswith(("https://", "http://")):
        return []
    key = quote(d.slug, safe="")
    return [(stack, template.replace("[stack]", stack).replace("[client]", key)) for stack in PADOA_STACKS]


templates.env.globals["env_links"] = _env_links


def _reminders_context(slug: str, error: str = "") -> dict:
    return {"reminders": personal.reminders(slug or None), "remind_slug": slug, "remind_error": error, "today": date.today()}


@app.get("/brief", response_class=HTMLResponse)
def brief_page(request: Request, tous: bool = False):
    """Brief du matin : le résumé de l'accueil en texte à copier (client en cours, ou tous les clients)."""
    current = _current(request)
    deployments = [current] if current and not tous else sorted(_deployments(request), key=_closest_go_live)
    today = date.today()
    return _render(request, "brief.html", "/accueil", all_clients=tous or not current,
                   text=brief.build(deployments, _deadlines(deployments), personal.due(today), today, _in_period))


@app.post("/perso/epingle/{slug}/{kind}/{ref}", response_class=HTMLResponse)
def pin_toggle(request: Request, slug: str, kind: str, ref: str):
    d, _item = _ticket_item(slug, kind, ref)
    pinned = personal.toggle_pin(slug, kind, ref.upper())
    return templates.TemplateResponse(request, "_pin_button.html", {"d": d, "kind": kind, "ref": ref.upper(), "pinned": pinned})


@app.get("/perso/notes", response_class=HTMLResponse)
def notes_panel(request: Request):
    """Contenu du bloc-notes flottant (bouton « Notes ») : notes du client en cours et notes générales."""
    return templates.TemplateResponse(request, "_notes_panel.html", {"current": _current(request)})


NOTE_MARK = "X-Note-Empreinte"  # empreinte de la note enregistrée : notes.js la renvoie avec l'enregistrement suivant


def _save_note(slug: str, text: str, seen: str | None) -> Response:
    """Réponse vide : l'état « Enregistré » est écrit par la page (notes.js), commun aux notes et aux to-do lists. Note
    changée ailleurs depuis que la page l'a lue : {avant}, ce que la page met devant son texte pour montrer les deux."""
    try:
        before, mark = personal.set_note(slug, text, seen)
    except ValueError as e:
        raise HTTPException(413, str(e)) from None
    return JSONResponse({"avant": before}, headers={NOTE_MARK: mark}) if before else Response(status_code=204, headers={NOTE_MARK: mark})


def _read_note(slug: str) -> Response:
    """La note telle qu'enregistrée : une page qui revient au premier plan se met à jour (notes.js)."""
    text = personal.note(slug)
    return JSONResponse({"texte": text}, headers={NOTE_MARK: note_mark(text)})


@app.get("/perso/note")
def general_note() -> Response:
    return _read_note("")


@app.get("/perso/note/{slug}")
def client_note(slug: str) -> Response:
    _get(slug)
    return _read_note(slug)


@app.post("/perso/note", status_code=204)
def general_note_save(texte: str = Form(""), empreinte: str | None = Form(None)) -> Response:
    """Notes générales (sans client) : rangées sous la clé vide de data/perso.json."""
    return _save_note("", texte, empreinte)


@app.post("/perso/note/{slug}", status_code=204)
def note_save(slug: str, texte: str = Form(""), empreinte: str | None = Form(None)) -> Response:
    _get(slug)
    return _save_note(slug, texte, empreinte)


def _todo_list(request: Request, slug: str | None, added: bool = False) -> HTMLResponse:
    """La to-do list de ce client ("" : générale), qui remplace celle où l'on vient de cliquer ; tâche inconnue : 404.
    added : le champ garde le curseur, pour enchaîner les tâches."""
    if slug is None:
        raise HTTPException(404, "Tâche introuvable")
    return templates.TemplateResponse(request, "_todo.html", {"todo_slug": slug, "todo_added": added})


@app.post("/perso/todo", response_class=HTMLResponse)
def todo_add(request: Request, slug: str = Form(""), label: str = Form("")):
    """Ajoute une tâche à la to-do list d'un client (slug), ou à la générale (slug vide)."""
    if slug:
        _get(slug)
    personal.add_todo(slug, label)
    return _todo_list(request, slug, added=True)


@app.post("/perso/todo/{todo_id}/cocher", response_class=HTMLResponse)
def todo_toggle(request: Request, todo_id: int):
    return _todo_list(request, personal.toggle_todo(todo_id))


@app.post("/perso/todo/{todo_id}/supprimer", response_class=HTMLResponse)
def todo_remove(request: Request, todo_id: int):
    return _todo_list(request, personal.remove_todo(todo_id))


@app.post("/perso/rappel", response_class=HTMLResponse)
def reminder_add(request: Request, quand: str = Form(""), jour: str = Form(""), slug: str = Form(""), kind: str = Form(""),
                 ref: str = Form(""), label: str = Form("")):
    """Rappel sur un ticket (kind et ref : le libellé est celui du ticket) ou rappel libre de l'accueil (label)."""
    d = item = None
    if kind:
        d, item = _ticket_item(slug, kind, ref)
        ref, label = ref.upper(), _ticket_label(kind, item)
    elif slug:
        _get(slug)
    due = remind_date(quand, jour)
    error = "Choisis une date à venir." if due is None else "" if label.strip() else "Écris ce qu'il faut te rappeler."
    if not error:
        personal.add_reminder(due, label, slug, kind, ref)
    if kind:
        return templates.TemplateResponse(request, "_ticket_remind.html", {"d": d, "kind": kind, "ref": ref, "today": date.today(), "remind_error": error})
    return templates.TemplateResponse(request, "_reminders.html", _reminders_context(slug, error))


@app.post("/perso/rappel/{reminder_id}/fait", response_class=HTMLResponse)
def reminder_done(request: Request, reminder_id: int, fiche: bool = False):
    """fiche : le retrait vient du menu de la cloche d'un ticket, qui se redessine (la cloche ne garde pas la date retirée)."""
    removed = next((r for r in personal.reminders() if r.id == reminder_id), None)
    personal.remove_reminder(reminder_id)
    if fiche and removed and removed.kind:
        d, _ = _ticket_item(removed.slug, removed.kind, removed.ref)
        return templates.TemplateResponse(request, "_ticket_remind.html", {"d": d, "kind": removed.kind, "ref": removed.ref, "today": date.today()})
    return HTMLResponse("")


def _reminder_notes(deployments: list[Deployment], today: date) -> list[dict]:
    """Rappels arrivés à échéance : une notification chacun, qui mène au ticket (ou à l'accueil pour un rappel libre)."""
    names = {d.slug: d.client for d in deployments} | ({bau.KEY: bau.LABEL} if bau.enabled() else {})
    return [{"key": f"rappel:{r.id}:{r.due.isoformat()}", "kind": "rappel", "level": "info", "title": f"Rappel : {r.label}",
             "detail": names.get(r.slug, ""), "link": ticket_url(r.slug, r.kind, r.ref) if r.kind else "/accueil", "client": names.get(r.slug, "")}
            for r in personal.due(today) if not r.slug or r.slug in names]  # rappel libre, ou d'un client suivi (pas archivé)


# ============================================================ Notifications
def _set_aside_notes() -> list[dict]:
    """Un fichier de Jarvis illisible, mis de côté (safe_write.aside) : le dire, sinon les notes ou l'historique semblent effacés."""
    histories = {"Historique des agents": claude.state_file, "Enchaînements passés": dag_chains.state_file,
                 "Rapport des réparations": repair_log.state_file, "PR des branches": branch_prs.state_file}
    return [{"key": f"perso:{p.name}", "kind": "rappel", "level": "urgent", "title": "Notes et rappels illisibles, mis de côté",
             "detail": f"Jarvis repart de notes vides. L'ancien fichier est intact : {p.name}, dans {p.parent}. Une fois réparé, "
                       "renomme-le perso.json.", "link": "/notifications", "client": ""}
            for p in sorted(personal.path.parent.glob("perso.illisible-*"))] + [
            {"key": f"illisible:{p.name}", "kind": "agent", "level": "warning", "title": f"{what} : fichier illisible, mis de côté",
             "detail": f"Ce qui n'a pas pu être relu n'est plus affiché. L'original est intact : {p.name}, dans {p.parent}.",
             "link": "/notifications", "client": ""}
            for what, file in histories.items() for p in sorted(file.parent.glob(f"{file.stem}.illisible-*"))]


def _deadline_notes() -> None:
    """Veilles (sources/watchers.py) : échéance du jour, synchro en retard, santé qui se dégrade, jalon proche."""
    now = datetime.now()
    deployments = fiches.list_deployments()
    state = notifications.load_state()
    health, seen = watchers.health_notes(deployments, state.get("sante", {}), now)
    notifications.add_many(
        watchers.deadline_notes(_deadlines(deployments), now.date())
        + watchers.sync_late_notes(deployments, now)
        + health
        + watchers.milestone_notes(deployments, now.date())
        + _reminder_notes(deployments, now.date())
        + _set_aside_notes()
    )
    if seen != state.get("sante"):
        notifications.save_state({**state, "sante": seen})


def _notes_context() -> dict:
    _deadline_notes()
    items = notifications.all()
    unread = [n for n in items if not n.read]
    return {"notes": items, "unread": unread, "urgent": [n for n in unread if n.level == "urgent"]}


@app.get("/notifications/compte", response_class=HTMLResponse)
def notifications_count(request: Request):
    return templates.TemplateResponse(request, "_notif_count.html", _notes_context())


@app.get("/notifications/panneau", response_class=HTMLResponse)
def notifications_panel(request: Request):
    ctx = _notes_context()
    return templates.TemplateResponse(request, "_notif_panel.html", {**ctx, "notes": ctx["notes"][:15]})


@app.websocket("/notifications/direct")
async def notifications_live(websocket: WebSocket):
    """Une page ouverte : reçoit les notifications dès qu'elles arrivent, et dit si elle est à l'écran (live_notes.py)."""
    await live.follow(websocket, notifications)


@app.get("/sw.js")
def service_worker():
    """Service worker des notifications du Mac, servi à la racine pour couvrir tout le site."""
    return FileResponse(HERE / "static" / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/notifications/push/cle")
def push_key():
    return JSONResponse({"key": web_push.public_key()})


@app.post("/notifications/push/abonnement")
async def push_subscribe(request: Request):
    """Abonne un navigateur. Même origine exigée : sinon un autre site pourrait abonner sa propre adresse et recevoir les notifications."""
    if not _from_jarvis(request):
        return JSONResponse({"error": "requête d'une autre origine"}, status_code=403)
    try:
        web_push.subscribe(await request.json())
    except (ValueError, AttributeError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"ok": True, "abonnes": len(web_push.subscriptions())})


@app.post("/notifications/push/desabonnement")
async def push_unsubscribe(request: Request):
    if not _from_jarvis(request):
        return JSONResponse({"error": "requête d'une autre origine"}, status_code=403)
    web_push.unsubscribe(str((await request.json()).get("endpoint", "")))
    return JSONResponse({"ok": True})


@app.post("/notifications/push/test")
def push_test(request: Request):
    """Envoie une notification d'essai à chaque navigateur abonné, sans l'enregistrer."""
    if not _from_jarvis(request):
        return JSONResponse({"error": "requête d'une autre origine"}, status_code=403)
    note = Notification(id=0, key="push-test", kind="rappel", level="info", title="Jarvis",
                        detail="Les notifications du Mac fonctionnent, même onglet fermé.", link="/notifications")
    return JSONResponse({"envoyees": web_push.send(note), "abonnes": len(web_push.subscriptions())})


@app.post("/notifications/lu", response_class=HTMLResponse)
def notifications_read(request: Request, id: int | None = Form(None)):
    notifications.mark_read([id] if id else None)
    ctx = _notes_context()
    response = templates.TemplateResponse(request, "_notif_panel.html", {**ctx, "notes": ctx["notes"][:15]})
    response.headers["HX-Trigger"] = "notifs-changed"
    return response


@app.get("/notifications", response_class=HTMLResponse)
def notifications_page(request: Request):
    return _render(request, "notifications.html", "/notifications", **_notes_context())
