"""Masquage des logs avant lecture par un agent (log_mask.py) : seuls les mots du code passent. Les logs de ces tests
sont inventés ; chaque donnée piégée (nom, identifiant, date, téléphone, e-mail, texte libre) doit disparaître."""

import re
import subprocess

import pytest

from jarvis import log_mask
from jarvis.log_mask import Vocabulary, mask, unknown_words

CODE = '''
from src.shared.constants.resources import RESOURCE_TYPE

MAPPING_VISIT_TYPE = {"Visite périodique": "PERIODIC"}


def transform_firm_status(df, employeeSourceId="employeeSourceId"):
    logger.info(f"Les valeurs {missing} ne sont pas présentes dans le mapping {name}.")
    return df[employeeSourceId]


def log_record(message):
    return {"client_name": "acme", "message": message, "step": "transform", "type_of_log": "task", "status": "WARNING",
            "type_value": "mapping_warning", "value": {}, "resource": None}
'''
MAPPINGS = 'MAPPING_DOCTOR = {"Docteur Lenoir Camille": 12}\n'
ENUM = 'class Pathology:\n    PREGNANCY = "Grossesse"\n    BACK = "dorsalgie aiguë"\n    COLUMN = "birthDate"\n'
TESTS = 'def test_employee():\n    assert build("Jean Dupont", "jean.dupont@exemple.fr") == "Jean Dupont"\n'


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "src" / "lib" / "steps").mkdir(parents=True)
    (tmp_path / "src" / "mappings" / "acme").mkdir(parents=True)
    (tmp_path / "src" / "lib" / "steps" / "firm_status.py").write_text(CODE, encoding="utf-8")
    (tmp_path / "src" / "mappings" / "acme" / "mappings_doctor.py").write_text(MAPPINGS, encoding="utf-8")
    (tmp_path / "src" / "shared").mkdir()
    (tmp_path / "src" / "shared" / "pathology.py").write_text(ENUM, encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_employee.py").write_text(TESTS, encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)
    return tmp_path


@pytest.fixture
def vocabulary(repo):
    return log_mask.build_vocabulary(repo)


SECRETS = ["Marchand", "Élodie", "1840375123456", "06 12 34 56 78", "1984-03-12", "12/03/1984", "elodie", "exemple", "lombalgie", "chronique",
           "A1B2C3", "75011", "MAT00417", "Lenoir", "s3cr3t", "svc_reprise", "db-prod-17"]
# Formes relevées dans d'anciens extraits (préfixe de l'interface d'Airflow, enregistrement JSON aux accents échappés, bloc
# d'erreur HTTP sur plusieurs lignes, fin de pile d'appels) ; toutes les données sont inventées.
LOG = r"""[2026-12-18, 10:42:01 UTC] {base.py:84} INFO - Created new connection <connection object at 0x7f3a2c1d9e40; dsn: 'user=svc_reprise password=s3cr3t dbname=reprise host=db-prod-17 port=5432', closed: 0>
[2026-12-18, 10:42:03 UTC] {map_and_log.py:41} WARNING - Les valeurs "Visite périodique" (12), "lombalgie chronique" (3) ne sont pas présentes dans le mapping MAPPING_VISIT_TYPE.
[2026-12-18, 10:42:03 UTC] {map_and_log.py:44} INFO - {"client_name": "acme", "message": "Les valeurs \"Visite p\u00e9riodique\" (12), \"lombalgie chronique\" (3) ne sont pas pr\u00e9sentes dans le mapping MAPPING_VISIT_TYPE.", "step": "transform", "type_of_log": "task", "status": "WARNING", "type_value": "mapping_warning", "value": {"MAPPING_VISIT_TYPE": {"lombalgie chronique": 3}}, "resource": "firm_status"}
[2026-12-18, 10:42:04 UTC] {errors.py:27} ERROR - HTTP REQUEST ERROR
-------------------:
[response] status  : 400
[response] reason  : Bad Request
[response] content : "Firm status overlapping with other status of firm MAT00417"
--------------------------:
[original request] url    : https://snap-acme.exemple.fr/api/integration/firm_status/bulk?dryRun=False
[original request] method : POST
[original request] body   : b'{"dataToCreate": [{"lastName": "Marchand", "firstName": "\\u00c9lodie", "nir": "1840375123456", "birthDate": "1984-03-12", "phone": "06 12 34 56 78", "email": "elodie.marchand@exemple.fr", "postalCode": "75011", "ref": "A1B2C3", "sourceId": "MAT00417"}]}'
--------------------------:
2026-12-18, 10:42:05 UTC] {python.py:201} ERROR - doublon sur MAT00417, née le 12/03/1984, suivie par Lenoir
Traceback (most recent call last):
  File "/opt/airflow/dags/repo/integration-orchestrator/src/lib/steps/firm_status.py", line 9, in transform_firm_status
    return df[employeeSourceId]
           ~~^^^^^^^^^^^^^^^^^^
KeyError: 'employeeSourceId'"""


def test_only_the_words_of_the_code_pass(vocabulary):
    masked = mask(LOG, vocabulary)
    for secret in SECRETS:
        assert secret not in masked, secret
    # ce qui sert à corriger reste lisible : horodatage, fichiers, pile d'appels, exception, texte fixe du message, clés
    for kept in ("[2026-12-18, 10:42:03 UTC] {map_and_log.py:41} WARNING - Les valeurs \"Visite périodique\" (12)", "ne sont pas présentes dans le mapping MAPPING_VISIT_TYPE.",
                 "[2026-12-18, 10:42:04 UTC] {errors.py:27} ERROR - HTTP REQUEST ERROR", "[response] status  : 400", "[response] reason  : Bad Request",
                 "[original request] method : POST", "Traceback (most recent call last):",
                 'File "/opt/airflow/dags/repo/integration-orchestrator/src/lib/steps/firm_status.py", line 9, in transform_firm_status',
                 "return df[employeeSourceId]", "KeyError: 'employeeSourceId'", '"step": "transform"', '"resource": "firm_status"',
                 "pas présentes dans le mapping MAPPING_VISIT_TYPE.\"", "password=⟨secret⟩", "2026-12-18, 10:42:05 UTC] {python.py:201} ERROR"):
        assert kept in masked, kept
    assert masked.count("\n") == LOG.count("\n")  # mêmes lignes : on s'y retrouve
    assert unknown_words(masked, vocabulary) == []  # rien d'autre que du vocabulaire, des chaînes du code et des étiquettes


def test_the_same_value_always_gets_the_same_label_and_keeps_its_shape(vocabulary):
    masked = mask(LOG, vocabulary)
    labels = re.findall(r"⟨(texte|nombre|code)#(\d+)·(\d+)⟩", masked)
    by_number = {n: (kind, size) for kind, n, size in labels}
    assert len(by_number) == len({(kind, n, size) for kind, n, size in labels})  # un numéro, une seule forme
    matricule = next(n for kind, n, size in labels if (kind, size) == ("code", "8"))  # MAT00417 : lettres et chiffres, 8 caractères
    assert sum(1 for _, n, _ in labels if n == matricule) == 3  # vu trois fois (réponse, corps, erreur), sans être lu : une collision se voit
    assert ("nombre", "13") in {(kind, size) for kind, _, size in labels}  # le numéro à 13 chiffres : sa longueur reste
    assert '": "⟨nombre#' in masked and '", "⟨' in masked  # guillemets, deux-points et virgules restent : la structure se lit


def test_a_key_the_code_does_not_know_is_masked_too(vocabulary):
    assert "lastName" not in vocabulary.words
    masked = mask("{'lastName': 'Marchand'}", vocabulary)
    assert "Marchand" not in masked and "lastName" not in masked


def test_a_mapping_label_passes_whole_between_quotes_only(vocabulary):
    assert '"Docteur Lenoir Camille"' in mask('valeur "Docteur Lenoir Camille" attendue', vocabulary)  # telle qu'elle est dans le dépôt
    loose = mask("suivie par Lenoir Camille", vocabulary)  # ses mots, hors de la chaîne entière : des données comme les autres
    assert "Lenoir" not in loose and "Camille" not in loose
    assert "lenoir" not in vocabulary.words and "docteur" not in vocabulary.words


def test_numbers_short_ones_pass_long_ones_and_dates_do_not(vocabulary):
    masked = mask("line 83, code 409, 1204 rows, 12.5 s, id 987654, le 03/04/2025 à 10:42:03, tel 01.23.45.67.89", vocabulary)
    assert "line 83, code 409, 1204 rows, 12.5" in masked
    for secret in ("987654", "03/04/2025", "10:42:03", "01.23.45.67.89"):
        assert secret not in masked, secret


def test_free_text_is_masked_word_by_word(vocabulary):
    note = "Salariée vue ce jour, lombalgie chronique depuis 2019, arrêt prolongé, contacter le docteur Lenoir au 0612345678"
    masked = mask(note, vocabulary)
    for secret in ("Salariée", "lombalgie", "chronique", "arrêt", "prolongé", "Lenoir", "0612345678", "docteur"):
        assert secret not in masked, secret
    assert unknown_words(masked, vocabulary) == []


def test_the_vocabulary_comes_from_the_repo_and_is_kept_until_the_code_changes(repo, tmp_path_factory):
    cache = tmp_path_factory.mktemp("etat") / "vocabulaire.json"
    first = log_mask.vocabulary(repo, cache)
    assert {"transform_firm_status", "employeesourceid", "valeurs", "présentes", "mapping_visit_type", "firm_status", "steps"} <= first.words
    assert "Visite périodique" in first.literals and "Docteur Lenoir Camille" in first.literals
    stamp = cache.stat().st_mtime_ns
    assert log_mask.vocabulary(repo, cache) == first and cache.stat().st_mtime_ns == stamp  # relu du cache
    # non commité : compte aussi ; une chaîne à demi-caractère (vue dans le vrai dépôt) ne casse pas le cache
    (repo / "src" / "lib" / "steps" / "nouveau.py").write_text('def nouvelle_etape():\n    return "\\ud83d"\n', encoding="utf-8")
    assert "nouvelle_etape" in log_mask.vocabulary(repo, cache).words
    assert "nouvelle_etape" in log_mask.vocabulary(repo, cache).words and "\ud83d" in log_mask.vocabulary(repo, cache).literals  # relu du cache, intact


def test_without_a_vocabulary_everything_but_the_technical_words_is_masked():
    masked = mask("KeyError: 'employeeSourceId' in transform_firm_status", Vocabulary())
    assert masked.startswith("KeyError: '⟨texte#1·16⟩' in ⟨texte#2·")


def test_secrets_never_pass_even_when_they_look_like_code(vocabulary):
    assert "employeesourceid" in vocabulary.words
    masked = mask("dsn: 'user=x password=employeeSourceId host=y' postgresql://firm:employeeSourceId@firm:5432/db Authorization: Bearer employeeSourceId token=employeeSourceId", vocabulary)
    assert "employeeSourceId" not in masked and masked.count("⟨secret⟩") >= 4
    assert unknown_words(masked, vocabulary) == []


def test_a_label_of_the_code_is_not_a_word_and_a_test_fixture_is_nothing(vocabulary):
    """Mesuré sur le vrai dépôt : sans cette règle, les prénoms des jeux d'essai et les termes médicaux des énumérations
    entraient dans la liste blanche. Un libellé du code ne passe qu'entier ; une chaîne d'un jeu d'essai ne passe pas."""
    assert "birthDate" in vocabulary.exact and vocabulary.knows("birthDate") and not vocabulary.knows("Birthdate")  # une clé : à la casse près
    assert not vocabulary.knows("Grossesse") and not vocabulary.knows("dorsalgie") and "Grossesse" in vocabulary.literals
    masked = mask('note : Grossesse en cours, dorsalgie ; valeur "Grossesse" ; vu par "Jean Dupont" (jean.dupont@exemple.fr)', vocabulary)
    assert masked.count("Grossesse") == 1 and '"Grossesse"' in masked  # entière et entre guillemets seulement
    for secret in ("dorsalgie", "Jean", "Dupont", "jean", "dupont", "exemple"):
        assert secret not in masked, secret
    assert "Jean Dupont" not in vocabulary.literals and "test_employee" in vocabulary.words  # du jeu d'essai : ses identifiants, pas ses chaînes


# ------------------------------------------------------------ Fuites trouvées par une relecture adverse (données inventées)
@pytest.mark.parametrize("line, secrets", [
    # une date-heure n'est un horodatage qu'en tête de ligne et avec son crochet fermant, jamais dans une chaîne
    ("Timestamp('1984-03-12 00:00:00') {\"birthDate\": \"1984-03-12 00:00:00\"}", ["1984-03-12", "1984"]),
    ("1984-03-12 00:00:00;DUPONT;Jean", ["1984-03-12", "DUPONT", "Jean"]),
    ("2026-12-18 10:42:03,1840375123456,DUPONT", ["1840375123456", "DUPONT"]),
    ('{"startDate": "1984-03-12T00:00:00.000Z"}', ["1984-03-12"]),
    # séparateurs qui découpent un numéro : espaces insécables, tabulations, doubles espaces, tirets demi-cadratin
    ("nir 1\u00a084\u00a003\u00a075\u00a0123\u00a0456 tel 06\t12\t34\t56\t78 ou 06. 12. 34. 56. 78 ou 06–12–34–56–78 née le 12 / 03 / 1984",
     ["84\u00a003", "06\t12", "06. 12", "06–12", "12 / 03"]),
    ("le 12/3/84, cp 75 011, ip 10.0.0.1", ["12/3/84", "75 011", "10.0.0.1"]),
    # un numéro caché dans un identifiant composé, ou collé à un mot
    ("id_1_84_03_75_123_456 date_1984_03_12 key_06_12_34_56_78", ["1_84_03", "1984_03_12", "06_12_34"]),
    ("1_DUPONT 2_Marchand_Elodie", ["DUPONT", "Marchand", "Elodie"]),
    # un chemin n'est pas du code parce qu'il finit par .py
    ('File "/data/DUPONT_Jean/x.py", /home/jean.dupont/Dev/run.py export_DUPONT_1840375123456.py nom=Marchand.py', ["DUPONT", "Jean", "jean", "dupont", "1840375123456", "Marchand"]),
    # un secret reste masqué même si c'est un mot du vocabulaire, sous toutes ses clés
    ('{"password": "airflow", "token": "python", \'secret\': \'employeeSourceId\'}', ["airflow", "python", "employeeSourceId"]),
    ("client_secret=python access_token=python mdp=airflow PGPASSWORD=airflow x-api-key: user redis://:airflow@redis:6379", ["=python", "=airflow", ": user", ":airflow@"]),
    # une date ou un numéro écrit en morceaux : objet Python, paramètres SQL, dictionnaire, JSON échappé, colonnes d'un CSV
    ("[parameters: {'birth_date': datetime.date(1984, 3, 12), 'at': datetime.datetime(1984, 3, 12, 0, 0)}]", ["1984", "3, 12"]),
    ("[parameters: ('Marchand', datetime.date(1984, 3, 12), Decimal('1840375123456'), Decimal('1984.03'), None)]", ["Marchand", "1984", "3, 12", "1840375"]),
    ("1984;03;12;DUPONT 12|03|1984 '12', '03', '1984' [12, 3, 1984]", ["1984", "03", "12"]),
    ("(1, 84, 03, 75, 123, 456, 78) (06) (12) (34) (56) (78)", ["84", "75", "06", "34"]),
    ("{'year': 1984, 'month': 3, 'day': 12} date(year=1984, month=3, day=12)", ["1984", "': 3", "=3", "': 12", "=12"]),
    (r'{\"birthDate\": {\"y\": 1984, \"m\": 3, \"d\": 12}, \"tel\": [\"06\", \"12\", \"34\"]}', ["1984", "3,", "12", "06", "34"]),
    ("née le 12 mars 1984, le 12 mars 84, March 12, 84", ["12", "84"]),
    ("19840312 840312 19840312T000000 1984-W10 12\\n03\\n1984", ["1984", "8403", "03"]),
    ("naissance : 03.12, [1984, 3]", ["03.12", "1984", "3]"]),
])
def test_what_an_adversarial_review_got_through_no_longer_does(vocabulary, line, secrets):
    masked = mask(line, vocabulary)
    for secret in secrets:
        assert secret not in masked, (secret, masked)
    assert unknown_words(masked, vocabulary) == []


def test_the_guard_and_the_masking_agree_and_long_or_odd_input_is_handled(vocabulary):
    import time
    assert unknown_words(mask("Task finished in 12.5s, 3.2 Mo, (1204, 12) rows", vocabulary), vocabulary) == []  # un décimal passe des deux côtés
    assert "12.5" in mask("in 12.5 s", vocabulary) and "(1204, 12)" in mask("shape (1204, 12)", vocabulary)
    start = time.monotonic()  # un mot très long (jeton, base64) ou une longue ligne de tirets : pas de calcul qui s'emballe
    mask("x " + "a1b2c3d4" * 2000 + " " + "-" * 5000 + " y.py", vocabulary)
    assert time.monotonic() - start < 2
    masked = mask('"comment": "merci \\ud83d\\ude00 \\u00e9l\\u00e8ve"', vocabulary)  # un demi-caractère reste échappé, un accent est rendu
    masked.encode("utf-8")
    assert "merci" not in masked and not any(0xD800 <= ord(c) <= 0xDFFF for c in masked)  # aucun demi-caractère en sortie
    assert not vocabulary.knows("lombalgie") and "transform_firm_status" in vocabulary.words


@pytest.mark.parametrize("text", ["bad lot 3 Marchand 7 lignes", "12 Marchand 1204", "3/abcd/7", "7 'Grossesse' 9", "3 password=x 7", "7 firm_status.py 9 12"])
def test_a_masked_word_between_two_numbers_does_not_refuse_the_whole_sheet(vocabulary, text):
    """Le contrôle remplaçait une étiquette par une espace : les deux nombres voisins se recollaient, et la fiche n'était pas écrite."""
    assert unknown_words(mask(text, vocabulary), vocabulary) == []


def test_the_guard_refuses_a_number_in_pieces_that_nobody_masked(vocabulary):
    for text in ("date(1984, 3, 12)", "12|03|1984", "le 12 mars", "en 1984", "03.12"):
        assert unknown_words(text, vocabulary), text


def test_an_ordinary_error_sheet_stays_useful(vocabulary, tmp_path):
    """Ce qui sert à corriger passe encore : type d'erreur, fichier, ligne, nom de colonne, comptes ; et la fiche s'écrit."""
    from types import SimpleNamespace
    from jarvis import dag_errors
    log = LOG + """
[2026-12-18, 10:42:06 UTC] {base.py:1987} ERROR - lot 3 Marchand 7 lignes
  File "/opt/airflow/dags/repo/src/lib/steps/firm_status.py", line 2012, in transform_firm_status
psycopg2.errors.NotNullViolation: null value in column "birthDate", DETAIL: (Marchand, datetime.date(1984, 3, 12)), shape (1204, 12)
[2026-12-18, 10:42:07 UTC] {local_task_job.py:15} INFO - Task exited with return code 1"""
    air = SimpleNamespace(tis=lambda dag, run: [{"task_id": "load", "state": "failed", "try_number": 1}], ti_log=lambda dag, run, t: log,
                          classify=lambda text: ("fatal", text), ti_label=lambda t: t["task_id"])
    sheet, own = dag_errors.error_sheet("acme-etl-firm", "run-1", vocabulary, air)
    assert dag_errors._write(tmp_path / "fiche.md", sheet, vocabulary, own=own)
    for kept in ("KeyError: 'employeeSourceId'", 'firm_status.py", line 9, in transform_firm_status', "line 2012, in transform_firm_status", "{base.py:1987} ERROR",
                 'null value in column "birthDate"', "(1204, 12)", "Task exited with return code 1", "[2026-12-18, 10:42:06 UTC]", "[response] status  : 400"):
        assert kept in sheet, kept
    assert "Marchand" not in sheet and "1984" not in sheet and "3, 12" not in sheet


def test_a_first_name_written_in_air_py_is_not_a_word_of_the_reports():
    from jarvis import dag_errors
    words = dag_errors._report_vocabulary(Vocabulary())
    assert not words.knows("Arthur") and not words.knows("Claude") and words.knows("Volumétrie") and words.knows("créations")
