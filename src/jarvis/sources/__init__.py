"""Sources de données et d'actions (Notion, Airflow, agents Claude, GitHub…)."""

from dataclasses import dataclass


MISSING, ALREADY_RUNNING = "missing", "running"  # ActionResult.kind d'un aperçu de DAG : absent d'Airflow ; un de ses runs est en cours


@dataclass
class ActionResult:
    ok: bool
    message: str
    simulated: bool = False  # vrai seulement pour l'historique d'avant (plus de mode démo)
    run_id: str = ""  # run Airflow créé par un lancement réel : le suivi (dag_watch) s'y accroche
    kind: str = ""  # ce que l'aperçu d'un DAG a appris de lui (AirflowSource.preview), pour ne pas relire le message
