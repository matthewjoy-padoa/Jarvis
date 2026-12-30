"""Enchaînement de DAG : plusieurs DAG lancés dans l'ordre, le suivant seulement si le précédent finit vert.

Une chaîne arrêtée peut être continuée (ChainRunner.resume) : ses DAGs non lancés repartent, celui qui l'a arrêtée n'est
pas relancé. C'est la réponse au DAG qu'Airflow dit vert mais dont une tâche a échoué (« vert mais incomplet »,
DagChain.paused) : la chaîne s'arrête dessus, et l'écran du client propose de passer outre, ou de ne pas continuer
(ChainRunner.abandon : la suite n'est pas lancée, la chaîne quitte la tête de « En cours » pour l'historique).

Lancée avec « Réparer seul » (DagChain.repair), une chaîne ne s'arrête pas tout de suite sur un DAG en échec : Jarvis lance
un agent de réparation (dag_repair.py, par ChainRunner.repairer), l'étape passe « en réparation », et à la fin de l'agent
(repair_ended) le DAG est relancé si le correctif est sûr, sinon la chaîne s'arrête en disant quoi valider. Une chaîne
arrêtée peut aussi repartir en relançant le DAG qui l'a arrêtée (rerun), au lieu de passer outre (resume).

Un jalon dont des DAGs manquent commence par les créer (Step.creates, DagChain.creating) : cette étape-là ne lance rien, elle
attend que Jarvis (main._await_creation) dise les DAGs créés et chargés (created), puis la suite part. Création non
terminée : la chaîne s'arrête avant d'avoir lancé quoi que ce soit, et le reste peut partir sans eux (resume).

Chaque étape passe par le lancement habituel (main._launch_watched) : c'est le suivi du run (sources/dag_watch.py) qui dit
quand il est fini et s'il est vert. Sans Airflow configuré, rien ne part : la chaîne s'arrête à la première étape.
Jamais en prod. État : data/airflow/chaines.json (noms de DAG et de client seulement).
"""

import logging
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from jarvis.safe_write import read_items, write_json
from jarvis.models import DONE, IN_PROGRESS, KO, TODO
from jarvis.sources.dag_watch import RUN_STOPPED

log = logging.getLogger(__name__)

WAITING, RUNNING, GREEN, SIMULATED, SKIPPED = "en attente", "en cours", "vert", "simulé", "non lancé"
CREATING, CREATED = "en création", "créé"  # première étape d'un jalon dont des DAGs manquent : rien ne part avant qu'ils existent
NOT_CREATED = "création non terminée"  # Step.message dit pourquoi ; les autres DAGs de la chaîne peuvent partir sans eux
REPAIRING = "en réparation"  # en échec, un agent de réparation travaille : la chaîne attend sa fin
TO_VALIDATE = "réparation à valider"  # l'agent a fini sans que Jarvis puisse relancer seul : à toi de voir
BASE_CLOSED = "base fermée"  # pas lancé : la base du client ne répondait plus (ChainRunner.refuse) ; on l'ouvre et on relance
REFUSED, BROKEN = "non lancé : refusé", "non lancé : erreur"  # le lancement a dit non, ou a planté : on règle la cause et on relance
UNSURE = "lancement incertain"  # Jarvis s'est arrêté pendant le lancement : le run est peut-être parti, jamais relancé seul
ENDED = "fini, non vert"  # run attendu seulement pour ne pas se chevaucher : son échec n'empêche pas la suite
INCOMPLETE = "vert mais incomplet"  # ce qu'écrit le suivi (air.py) dans son résumé pour un run vert dont des tâches ont échoué
STEP_STATUSES = {WAITING: TODO, RUNNING: IN_PROGRESS, REPAIRING: IN_PROGRESS, CREATING: IN_PROGRESS, CREATED: DONE, GREEN: DONE, SIMULATED: DONE, ENDED: TODO}  # tout autre état (échec, arrêté…) : KO
CHAIN_STATUSES = {"en cours": IN_PROGRESS, "terminée": DONE}  # « arrêtée… » : KO
STOPPED_BY_HAND = "arrêtée à la main"
MAX_STEPS = 30  # le plus grand groupe de l'orchestrator tient en un enchaînement (26 ressources)
MAX_REPAIRS = 2  # réparations automatiques tentées par DAG ; au-delà, la chaîne s'arrête
STEP_CARD = "Enchaînement #"  # début de la « carte » d'un lancement fait par une chaîne (sources/dag_board.py le reconnaît)


@dataclass
class Step:
    dag_id: str
    status: str = WAITING
    watch_id: int | None = None  # suivi du run (Agents → DAG) ; None en simulation
    message: str = ""  # pourquoi l'étape n'est pas verte
    repairs: int = 0  # réparations automatiques tentées sur ce DAG
    repair_run: int | None = None  # agent de la réparation en cours ou de la dernière (None : fiche d'erreur en préparation)
    repair_base: str = ""  # commit où était le clone au début de cette réparation : ce que l'agent a changé se compte depuis
    repair_note: str = ""  # où en est la réparation, ou ce qu'elle a conclu
    adopted: bool = False  # run déjà parti quand la chaîne a été lancée (watch_id) : elle attend sa fin, sans le relancer ni le réparer
    needed: bool = True  # pour un run attendu : il doit finir vert ; sinon (chevauchement seulement) la chaîne continue quoi qu'il arrive
    soft: bool = False  # réparation d'un DAG fini vert (erreurs non bloquantes de son compte rendu) : sans correctif, la chaîne continue
    creates: list[str] = field(default_factory=list)  # DAGs à créer avant la suite (noms de main._dag_builds) ; dag_id est alors le titre de l'étape
    creator: int | None = None  # l'agent qui les crée
    hold: str = ""  # ce qui empêche de lancer la suite toute seule, même une fois les DAGs créés (mappings non écrits)

    @property
    def group(self) -> str:
        return STEP_STATUSES.get(self.status, KO)


@dataclass
class DagChain:
    id: int
    slug: str
    client: str
    padoa_env: str
    steps: list[Step]
    started_at: datetime
    status: str = "en cours"
    ended_at: datetime | None = None
    simulated: bool = False
    resumed: int = 0  # nombre de reprises après un arrêt (resume)
    abandoned: bool = False  # « Ne pas continuer » : on renonce à la suite, la chaîne n'attend plus de décision (abandon)
    without_base: bool = False  # « Lancer quand même » : ses DAGs partent même si la base du client est fermée
    repair: bool = False  # « Réparer seul » : un DAG en échec est confié à un agent avant d'arrêter la chaîne

    @property
    def group(self) -> str:
        return CHAIN_STATUSES.get(self.status, KO)

    @property
    def left(self) -> list[str]:
        """Les DAGs qu'un arrêt a laissés de côté, dans l'ordre : ceux qu'une reprise lancerait."""
        return [s.dag_id for s in self.steps if s.status == SKIPPED]

    @property
    def resumable(self) -> bool:
        return not self.running and bool(self.left) and not self.in_progress

    @property
    def in_progress(self) -> "Step | None":
        """L'étape dont le run tourne encore (arrêter la chaîne ne l'arrête pas) : tant qu'il n'est pas fini, rien d'autre ne part."""
        return next((s for s in self.steps if s.status == RUNNING), None)

    @property
    def stopped_step(self) -> "Step | None":
        """L'étape sur laquelle la chaîne s'est arrêtée : la dernière qui n'est ni verte ni laissée de côté."""
        return next((s for s in reversed(self.steps) if s.status != SKIPPED and s.group == KO), None) if not self.running else None

    @property
    def paused(self) -> bool:
        """Arrêtée sur un DAG vert dont des tâches ont échoué, avec des DAGs encore à lancer : on peut passer outre."""
        step = self.stopped_step
        return self.resumable and not self.abandoned and bool(step) and INCOMPLETE in (step.message or "")

    @property
    def running(self) -> bool:
        return self.status == "en cours"

    @property
    def repairing(self) -> "Step | None":
        """L'étape en cours de réparation, s'il y en a une."""
        return next((s for s in self.steps if s.status == REPAIRING), None) if self.running else None

    @property
    def creating(self) -> "Step | None":
        """L'étape qui crée les DAGs manquants, tant qu'elle n'est pas finie."""
        return next((s for s in self.steps if s.status == CREATING), None) if self.running else None

    @property
    def to_validate(self) -> bool:
        """Arrêtée sur une réparation que Jarvis n'a pas pu conclure seul, ou sur un DAG qui n'a pas pu partir (base du client
        fermée, lancement refusé, en erreur ou incertain) : on peut relancer le DAG et continuer. Ou sur des DAGs qui n'ont pas
        pu être créés : on peut lancer les autres."""
        step = self.stopped_step
        return bool(step) and step.status in (TO_VALIDATE, BASE_CLOSED, REFUSED, BROKEN, UNSURE, NOT_CREATED) and not self.abandoned and self._last_reached(step)

    @property
    def base_closed(self) -> bool:
        """Arrêtée parce que la base du client ne répondait plus : le DAG n'est pas parti, il n'y a rien à passer outre."""
        return bool(self.stopped_step) and self.stopped_step.status == BASE_CLOSED

    @property
    def rerunnable(self) -> bool:
        """On peut relancer le DAG sur lequel la chaîne s'est arrêtée : elle ne tourne plus, et rien n'est parti après lui
        (une chaîne continuée en passant outre, puis finie ou arrêtée plus loin, ne revient pas en arrière)."""
        step = self.stopped_step
        return bool(step) and not step.creates and self._last_reached(step)

    def _last_reached(self, step: Step) -> bool:
        """Rien n'est parti après cette étape."""
        return all(s.status == SKIPPED for s in self.steps[self.steps.index(step) + 1:])


class ChainRunner:
    def __init__(self, state_file: Path, launch, notifications=None, repairer=None):
        """launch(dag_id, padoa_env, slug, card) → (ActionResult, suivi ou None) : le lancement habituel de Jarvis.
        repairer(chaîne, étape, suivi) → (numéro de l'agent lancé ou None, commit du clone, pourquoi pas) : lance la
        réparation d'un DAG en échec (main._start_repair) ; absent : aucune réparation automatique."""
        self.state_file = state_file
        self.launch = launch
        self.repairer = repairer
        self.repair_started = None  # appelé avec le numéro de l'agent une fois la réparation notée (main : un agent déjà fini)
        # reviewer(suivi) → ce que le compte rendu d'un run vert relève de réparable ("" : rien) : main._soft_issues
        self.reviewer = None
        self.get_watch = None  # get_watch(numéro) → suivi : où en est un run déjà parti qu'une étape attend (Step.adopted)
        self.refuse = None  # refuse(chaîne, étape) → ce qui interdit de lancer cette étape maintenant ("" : rien) : main._base_check
        self._preparing: set[int] = set()  # id() des étapes dont la fiche d'erreur est en préparation, dans ce processus
        self.notifications = notifications
        self._lock = threading.RLock()
        self.chains: list[DagChain] = self._load()

    def _load(self) -> list[DagChain]:
        return read_items(self.state_file, lambda i: DagChain(**{
            **i, "steps": [Step(**s) for s in i["steps"]], "started_at": datetime.fromisoformat(i["started_at"]),
            "ended_at": datetime.fromisoformat(i["ended_at"]) if i.get("ended_at") else None}))

    def _save(self) -> None:
        write_json(self.state_file, [asdict(c) for c in self.chains], default=datetime.isoformat)

    def get(self, chain_id: int) -> DagChain | None:
        return next((c for c in self.chains if c.id == chain_id), None)

    def start(self, slug: str, client: str, padoa_env: str, steps: "list[str | Step]", repair: bool = False,
              without_base: bool = False) -> DagChain:
        """steps : les DAGs à lancer, ou des étapes déjà préparées (Step.adopted : un run en cours à attendre)."""
        with self._lock:
            chain = DagChain(max((c.id for c in self.chains), default=0) + 1, slug, client, padoa_env,
                             [s if isinstance(s, Step) else Step(s) for s in steps], datetime.now(), repair=repair, without_base=without_base)
            self.chains.insert(0, chain)
            self._advance(chain)
        return chain

    def _advance(self, chain: DagChain) -> None:
        """Lance l'étape suivante ; en simulation (pas de suivi), enchaîne jusqu'au bout. Rien tant que des DAGs se créent (created)."""
        with self._lock:
            while chain.running and not chain.creating:
                n, step = next(((n, s) for n, s in enumerate(chain.steps, 1) if s.status == WAITING), (0, None))
                if not step:
                    self._finish(chain, "terminée", "info", f"Les {sum(not s.creates for s in chain.steps)} DAG sont passés, dans l'ordre.")
                    break
                if step.adopted:
                    seen = self.get_watch(step.watch_id) if self.get_watch else None
                    if seen and seen.running:
                        step.status = RUNNING
                        break  # la suite viendra de watch_ended, comme pour un run lancé par la chaîne
                    self._waited(chain, n, step, seen)
                    continue
                try:
                    if self.refuse and (why := self.refuse(chain, step)):
                        self._stop_at(chain, n, step, BASE_CLOSED, why)
                        break
                    step.status, step.watch_id = RUNNING, None
                    self._save()  # avant de lancer : si Jarvis s'arrête ici, il saura au redémarrage que le run est peut-être parti
                    result, watch = self.launch(step.dag_id, chain.padoa_env, chain.slug, f"{STEP_CARD}{chain.id}, étape {n}")
                except Exception as e:  # noqa: BLE001 : une erreur au lancement arrête la chaîne et se dit, elle ne la laisse pas en suspens
                    log.exception("lancement de %s impossible", step.dag_id)
                    said = (str(e).splitlines() or [""])[0][:160]
                    sent = " Avant de relancer, regarde dans Airflow qu'aucun run n'est parti." if step.status == RUNNING else ""
                    self._stop_at(chain, n, step, BROKEN, f"{type(e).__name__}{' : ' if said else ''}{said}.{sent}")
                    break
                if not result.ok:
                    self._stop_at(chain, n, step, REFUSED, result.message)
                elif watch:
                    step.status, step.watch_id = RUNNING, watch.id
                    break  # la suite viendra de watch_ended, à la fin du suivi
                else:
                    step.status, chain.simulated = SIMULATED, True
            self._save()

    def created(self, chain_id: int, steps: "list[Step] | None" = None, why: str = "") -> None:
        """Fin de l'étape de création : la suite part. steps : ce qu'elle est maintenant, DAGs créés compris, dans l'ordre (None :
        inchangée). why : ce qui a manqué ; la chaîne s'arrête alors avant de rien lancer, et la suite peut être reprise."""
        with self._lock:
            chain = self.get(chain_id)
            step = chain.creating if chain else None
            if not step:  # arrêtée entre-temps
                return
            n = chain.steps.index(step) + 1
            if steps is not None:
                chain.steps[n:] = steps
            if why:
                self._stop_at(chain, n, step, NOT_CREATED, why)
                self._save()
            else:
                step.status, step.message = CREATED, ""
                self._advance(chain)

    def _waited(self, chain: DagChain, n: int, step: Step, watch) -> None:
        """Le run attendu par cette étape est fini (watch None : son suivi a disparu) : la chaîne peut continuer, ou s'arrête si elle en avait besoin."""
        status, summary = (watch.status, watch.summary) if watch else ("suivi introuvable", "")
        if status == GREEN:
            step.status = GREEN
        elif step.needed:
            self._stop_at(chain, n, step, status, summary)
        else:
            step.status, step.message = ENDED, summary or status

    def watch_ended(self, watch) -> None:
        """Appelé par le suivi d'un run à sa fin : vert → étape suivante ; sinon la chaîne s'arrête là, ou, lancée avec
        « Réparer seul », confie le DAG à un agent de réparation (MAX_REPAIRS fois au plus par DAG)."""
        to_repair = None
        with self._lock:
            for chain in self.chains:
                n, step = next(((n, s) for n, s in enumerate(chain.steps, 1) if s.status == RUNNING and s.watch_id == watch.id), (0, None))
                if not step:
                    continue
                if not chain.running:  # arrêtée à la main pendant ce run : on note comment il a fini, rien ne part
                    step.status, step.message = watch.status, "" if watch.status == GREEN else watch.summary
                    self._save()
                    continue
                if step.adopted:
                    self._waited(chain, n, step, watch)
                    self._advance(chain) if chain.running else self._save()
                    continue
                if watch.status == RUN_STOPPED:  # arrêté par toi : ni réparation, ni suite, ni notification
                    step.status, step.message = watch.status, watch.summary
                    self._skip_waiting(chain)
                    chain.status, chain.ended_at = STOPPED_BY_HAND, datetime.now()
                    self._save()
                    continue
                can_repair = chain.repair and self.repairer and step.repairs < MAX_REPAIRS
                issues = self._review(watch) if can_repair and watch.status == GREEN else ""
                if watch.status == GREEN and not issues:
                    step.status = GREEN
                    self._advance(chain)
                elif can_repair:
                    # en échec, ou vert avec des erreurs non bloquantes dans son compte rendu (soft) : un agent avant la suite
                    step.status, step.soft, step.repairs = REPAIRING, watch.status == GREEN, step.repairs + 1
                    step.message = issues or watch.summary or watch.status
                    step.repair_run, step.repair_base, step.repair_note = None, "", "fiche d'erreur en préparation"
                    to_repair = (chain, n, step)
                    self._save()
                else:
                    self._stop_at(chain, n, step, watch.status, watch.summary)
                    self._save()
                # pas de sortie de boucle : un autre enchaînement peut attendre ce même run (Step.adopted)
        if to_repair:  # hors du verrou : lire les logs et lancer l'agent prend du temps
            self._start_repair(*to_repair, watch)

    def _start_repair(self, chain: DagChain, n: int, step: Step, watch) -> None:
        self._preparing.add(id(step))
        try:
            run_id, base, why = self.repairer(chain, step, watch)
        except Exception as e:  # noqa: BLE001 : une réparation impossible ne doit pas laisser la chaîne en suspens
            log.exception("réparation de %s impossible", step.dag_id)
            run_id, base, why = None, "", f"{type(e).__name__}"
        finally:
            self._preparing.discard(id(step))
        with self._lock:
            if step.status != REPAIRING or not chain.running:
                if run_id:  # arrêtée entre-temps, mais l'agent est parti : sa fin doit encore se lire dans le rapport des réparations
                    step.repair_run, step.repair_base = run_id, base
                    self._save()
            elif run_id:
                step.repair_run, step.repair_base, step.repair_note = run_id, base, "un agent cherche la cause"
                self._save()
            else:
                step.repairs -= 1  # aucun agent n'est parti : ce n'est pas une tentative
                if step.soft:  # le DAG était vert : la chaîne continue, l'erreur non bloquante reste notée
                    self._keep_green(chain, step, f"pas de réparation automatique : {why}")
                else:
                    self._stop_at(chain, n, step, watch.status, f"{watch.summary} Pas de réparation automatique : {why}.".strip())
                self._save()
        if run_id and self.repair_started:  # hors du verrou : l'agent a pu finir avant que son numéro soit noté
            self.repair_started(run_id)

    def is_preparing(self, step: Step) -> bool:
        """La fiche d'erreur de cette étape est en cours de préparation, ici et maintenant (pas un reste d'avant un redémarrage)."""
        return id(step) in self._preparing

    def _review(self, watch) -> str:
        try:
            return self.reviewer(watch) if self.reviewer else ""
        except Exception:  # noqa: BLE001 : un compte rendu illisible ne doit pas arrêter une chaîne dont le DAG est vert
            log.exception("compte rendu du suivi #%s illisible", getattr(watch, "id", "?"))
            return ""

    def _keep_green(self, chain: DagChain, step: Step, note: str) -> None:
        """Une étape verte dont l'erreur non bloquante n'a pas été réparée : elle reste verte, la suite part."""
        step.status, step.repair_note = GREEN, note
        self._advance(chain)

    def repair_ended(self, run_id: int, relaunch: bool, note: str, proceed: bool = False) -> bool:
        """Fin de l'agent de réparation run_id. relaunch : le correctif est sûr (ou relancer suffit), le DAG repart et la
        chaîne continue ; sinon elle s'arrête sur « réparation à valider », avec ce qu'il faut regarder (note). proceed :
        pour un DAG qui était vert (soft) et dont l'agent n'a rien touché, la chaîne continue sans relance, l'erreur notée."""
        with self._lock:
            for chain in self.chains:
                n, step = next(((n, s) for n, s in enumerate(chain.steps, 1) if s.status == REPAIRING and s.repair_run == run_id), (0, None))
                if not step or not chain.running:
                    continue
                step.repair_note = note
                if relaunch:
                    step.status, step.watch_id = WAITING, None
                    self._advance(chain)
                elif step.soft and proceed:
                    self._keep_green(chain, step, note)
                else:
                    self._stop_at(chain, n, step, TO_VALIDATE, note)
                    self._save()
                return True
        return False

    def repairing(self) -> list[tuple[DagChain, Step]]:
        """Les étapes en réparation des chaînes en cours (au démarrage de Jarvis : celles dont l'agent a fini sans qu'on le voie)."""
        return [(c, c.repairing) for c in self.chains if c.repairing]

    def interrupt_repair(self, chain: DagChain, step: Step, why: str) -> None:
        """Une réparation qui ne peut plus aboutir (Jarvis relancé pendant sa préparation, agent disparu) arrête la chaîne."""
        with self._lock:
            if step.status == REPAIRING and chain.running:
                self._stop_at(chain, chain.steps.index(step) + 1, step, TO_VALIDATE, why)
                self._save()

    def rerun(self, chain_id: int, without_base: bool = False) -> tuple[bool, str]:
        """Relance le DAG sur lequel la chaîne s'est arrêtée, puis continue : après une réparation validée, ou un correctif
        fait à la main. Renvoie (fait, ce qu'on en dit)."""
        with self._lock:
            chain = self.get(chain_id)
            if not chain:
                return False, f"Enchaînement #{chain_id} inconnu."
            step = chain.stopped_step
            if chain.running or not step:
                return False, f"Enchaînement #{chain.id} : " + ("il tourne déjà." if chain.running else "aucun DAG à relancer.")
            if not chain.rerunnable:
                return False, f"Enchaînement #{chain.id} : d'autres DAGs sont partis après {step.dag_id}, il ne se relance plus d'ici."
            step.status, step.watch_id, step.message, step.adopted = WAITING, None, "", False
            self._restart(chain, without_base)
            self._advance(chain)
            if chain.group == KO:
                return False, f"Enchaînement #{chain.id} {chain.status}."
            return True, f"Enchaînement #{chain.id} reparti sur {chain.padoa_env} : {step.dag_id} relancé, la suite après lui."

    def rerunning(self, chain_id: int, watch, without_base: bool = False) -> None:
        """Le run du DAG qui l'a arrêtée repart (DagWatcher.rerun) : la chaîne aussi. Elle attend sa fin, puis lance la suite."""
        with self._lock:
            chain = self.get(chain_id)
            if not chain or chain.running or not chain.rerunnable:
                return
            step = chain.stopped_step
            step.status, step.watch_id, step.message, step.adopted = RUNNING, watch.id, "", False
            self._restart(chain, without_base)
            self._save()

    @staticmethod
    def _restart(chain: DagChain, without_base: bool) -> None:
        for s in chain.steps:
            if s.status == SKIPPED:
                s.status = WAITING
        chain.status, chain.ended_at, chain.resumed, chain.abandoned = "en cours", None, chain.resumed + 1, False
        chain.without_base |= without_base

    @staticmethod
    def _still(chain: DagChain) -> str:
        return f"Enchaînement #{chain.id} : {chain.in_progress.dag_id} tourne encore, attends sa fin pour continuer."

    def reconcile(self, get_watch) -> None:
        """Au démarrage de Jarvis : une étape « en cours » dont le suivi est déjà fini (fin passée inaperçue) est rattrapée.
        Une étape dont le lancement a été coupé n'est jamais relancée d'ici : son run est peut-être parti."""
        for chain in list(self.chains):
            step = chain.in_progress
            if not step and chain.running and not chain.repairing and not chain.creating:
                step = next((s for s in chain.steps if s.status == WAITING), None)  # rien ne tourne et rien ne viendra la faire avancer
            if not step:
                continue
            if step.watch_id is None or step.status == WAITING:
                self._unsure(chain, step)
                continue
            watch = get_watch(step.watch_id)
            if watch and not watch.running:
                self.watch_ended(watch)
            elif not watch:
                with self._lock:
                    if not chain.running:
                        step.status = "suivi introuvable"
                        self._save()
                        continue
                    self._waited(chain, chain.steps.index(step) + 1, step, None)
                    self._advance(chain) if chain.running else self._save()

    def _unsure(self, chain: DagChain, step: Step) -> None:
        why = "Jarvis s'est arrêté pendant le lancement : le run est peut-être parti, regarde dans Airflow avant de relancer."
        with self._lock:
            if chain.running:
                self._stop_at(chain, chain.steps.index(step) + 1, step, UNSURE, why)
            else:
                step.status, step.message = UNSURE, why
            self._save()

    def resume(self, chain_id: int, without_base: bool = False) -> tuple[bool, str]:
        """Continue une chaîne arrêtée : ses DAGs non lancés repartent, dans l'ordre ; le DAG qui l'a arrêtée n'est pas
        relancé (on passe outre). Renvoie (fait, ce qu'on en dit)."""
        with self._lock:
            chain = self.get(chain_id)
            if not chain:
                return False, f"Enchaînement #{chain_id} inconnu."
            if not chain.running and chain.in_progress:
                return False, self._still(chain)
            if not chain.resumable:
                return False, f"Enchaînement #{chain.id} : " + ("il tourne déjà." if chain.running else "plus aucun DAG à lancer.")
            left = chain.left
            self._restart(chain, without_base)
            self._advance(chain)
            if chain.group == KO:  # la reprise n'a pas pu lancer le DAG suivant
                return False, f"Enchaînement #{chain.id} {chain.status}."
            return True, f"Enchaînement #{chain.id} repris sur {chain.padoa_env} : {' → '.join(left)}."

    def abandon(self, chain_id: int) -> tuple[bool, str]:
        """« Ne pas continuer » une chaîne arrêtée sur un DAG vert incomplet : sa suite n'est pas lancée, elle n'est plus
        proposée à la reprise dans « En cours » et passe dans l'historique. La carte du suivi permet encore de la continuer."""
        with self._lock:
            chain = self.get(chain_id)
            if not chain:
                return False, f"Enchaînement #{chain_id} inconnu."
            if not chain.paused:
                return False, f"Enchaînement #{chain.id} : il n'attend pas de décision."
            chain.abandoned = True
            self._save()
            left = chain.left
            return True, f"Enchaînement #{chain.id} non continué : {', '.join(left)} " + ("n'est pas lancé." if len(left) == 1 else "ne sont pas lancés.")

    def stop(self, chain_id: int) -> bool:
        """Arrête la chaîne : le run en cours continue (et son suivi aussi), les étapes suivantes ne partent pas."""
        with self._lock:
            chain = self.get(chain_id)
            if not chain or not chain.running:
                return False
            self._skip_waiting(chain)
            for s in chain.steps:
                if s.status == REPAIRING:  # son agent peut finir : la chaîne, elle, ne repartira pas seule
                    s.status, s.repair_note = "réparation abandonnée", "enchaînement arrêté à la main"
                elif s.status == CREATING:
                    s.status, s.message = "création laissée à part", "les DAGs se créent quand même, mais ne partiront pas"
            chain.status, chain.ended_at = STOPPED_BY_HAND, datetime.now()
            self._save()
            return True

    @staticmethod
    def _skip_waiting(chain: DagChain) -> None:
        for s in chain.steps:
            if s.status == WAITING:
                s.status = SKIPPED

    def _stop_at(self, chain: DagChain, n: int, step: Step, status: str, message: str) -> None:
        step.status, step.message = status, message
        self._skip_waiting(chain)
        left = sum(1 for s in chain.steps if s.status == SKIPPED)
        self._finish(chain, f"arrêtée à l'étape {n}", "urgent",
                     f"{step.dag_id} : {status}. {left} DAG suivant(s) non lancé(s)." + (f" {message}" if message else ""))

    def _finish(self, chain: DagChain, status: str, level: str, detail: str) -> None:
        chain.status, chain.ended_at = status, datetime.now()
        if self.notifications:
            # une reprise finit à son tour : sa fin se notifie aussi (clé distincte par reprise)
            self.notifications.add(f"chaine:{chain.id}:{chain.started_at.isoformat()}" + (f":{chain.resumed}" if chain.resumed else ""), "dag", level,
                                   f"Enchaînement #{chain.id} {status} · {chain.padoa_env}", detail[:400], f"/agents#chaine-{chain.id}", chain.client)
