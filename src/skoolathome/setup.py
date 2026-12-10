"""`skoolathome setup`: install the agent for one family, on its own Linux desktop, step by step.

Each family has its own installation: its desktop and its models, its own online database and
site, and its École Directe password on its own desktop. Nobody else holds the child's data.

The command checks each step and says what is done and what is left. It asks before it changes
anything outside ~/.config/skoolathome: start the local database, download a model, install
the timers. It can be run again at any time. `skoolathome setup --check` only reports.
What happens on someone else's site (Vercel, Neon) is printed, to do by hand.
"""

from __future__ import annotations

import getpass
import secrets as random
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from skoolathome import family, secrets

REPO = Path(__file__).resolve().parents[2]
UNITS_DIR = REPO / "deploy" / "systemd"
TIMERS = ("collect", "evening", "explain", "quality", "proposals")
# The paths the unit files are written with: the developer's clone and uv.
UNIT_REPO, UNIT_UV = "%h/boulot/dev/skoolathome", "%h/.local/bin/uv"
OPTIONAL_ROLES = {"night_judge": "relecture de la nuit", "vision": "photos du cahier"}

Ask = Callable[[str], str]
Run = Callable[..., subprocess.CompletedProcess]


@dataclass
class Step:
    name: str
    ok: bool
    detail: str = ""
    todo: list[str] = field(default_factory=list)  # what is left to do by hand


def _run(*command: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(command, text=True, check=check)


def _quiet(*command: str) -> subprocess.CompletedProcess:
    return subprocess.run(command, text=True, capture_output=True, check=False)


def yes(ask: Ask, question: str, default: bool = True) -> bool:
    answer = ask(f"{question} [{'O/n' if default else 'o/N'}] ").strip().lower()
    return default if not answer else answer in ("o", "oui", "y", "yes")


# ----------------------------------------------------------------------------- the checks


def check_local_db() -> Step:
    import psycopg

    from skoolathome.store import db
    from skoolathome.store.migrate import available

    try:
        with psycopg.connect(db.database_url(), connect_timeout=5) as conn:
            done = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    except FileNotFoundError:
        return Step("Base locale", False, "pas de mot de passe", ["uv run skoolathome setup"])
    except psycopg.errors.UndefinedTable:
        return Step("Base locale", False, "jamais migrée", ["uv run skoolathome db migrate"])
    except psycopg.OperationalError as error:
        return Step("Base locale", False, f"injoignable ({type(error).__name__})",
                    ["docker compose -f deploy/compose.yaml up -d", "uv run skoolathome db migrate"])
    left = [version for version, _ in available() if version not in done]
    if left:
        return Step("Base locale", False, f"{len(left)} migration(s) en attente", ["uv run skoolathome db migrate"])
    return Step("Base locale", True, "démarrée et à jour")


def check_ecoledirecte() -> Step:
    conf = secrets.read("ecoledirecte") or {}
    if not conf.get("username"):
        return Step("École Directe", False, "identifiants absents", ["uv run skoolathome setup"])
    found = family.read()
    if not found.get("student_id"):
        return Step("École Directe", False, "élève et classe pas encore enregistrés : la prochaine collecte "
                                            "le fait", ["uv run skoolathome collect"])
    device = "appareil reconnu" if conf.get("cn") else "question de sécurité pas encore passée"
    return Step("École Directe", True, f"{found.get('first_name') or 'élève'} "
                                       f"({found.get('class_name') or 'classe inconnue'}, fiches de niveau "
                                       f"{family.level().name}), {device}")


def installed_models(native_url: str, get=httpx.get) -> set[str] | None:
    """The models Ollama has, or None when it does not answer."""
    try:
        response = get(f"{native_url}/api/tags", timeout=5)
        response.raise_for_status()
    except httpx.HTTPError:
        return None
    names = set()
    for item in response.json().get("models", []):
        names |= {item.get("name", ""), item.get("model", "")}
    return {name for name in names if name}


def missing_models(get=httpx.get) -> tuple[list[str], list[str]] | None:
    """(required, optional) models Ollama does not have; None when Ollama does not answer."""
    from skoolathome.agent import config

    conf = config.load()
    have = installed_models(conf.engine.native_url, get)
    if have is None:
        return None
    have |= {name.removesuffix(":latest") for name in have}
    required, optional = [], []
    for role, model in conf.models.items():
        if model.base_url or (model.engine and model.engine != "ollama") or model.model in have:
            continue
        target = optional if role in OPTIONAL_ROLES else required
        if model.model not in required + optional:
            target.append(model.model)
    return required, [m for m in optional if m not in required]


def check_models(get=httpx.get) -> Step:
    missing = missing_models(get)
    if missing is None:
        return Step("Modèles (Ollama)", False, "Ollama ne répond pas",
                    ["curl -fsSL https://ollama.com/install.sh | sh   (puis voir README, Local models)"])
    required, optional = missing
    if required:
        return Step("Modèles (Ollama)", False, f"{len(required)} modèle(s) à télécharger",
                    [f"ollama pull {name}" for name in required + optional])
    if optional:
        return Step("Modèles (Ollama)", True, "les modèles du soir sont là ; facultatifs absents",
                    [f"ollama pull {name}" for name in optional])
    return Step("Modèles (Ollama)", True, "tous présents")


def check_signer() -> Step:
    from skoolathome.publish import keys

    found = keys.kind()
    if found is None:
        return Step("Signature des envois", False, "ni clé locale ni bunker", ["uv run skoolathome setup"])
    if found == "bunker":
        return Step("Signature des envois", True, "bunker distant (Railway)")
    return Step("Signature des envois", True, f"clé locale, {keys.load_local().public_key().to_bech32()}")


def check_api(get=httpx.get) -> Step:
    from skoolathome.publish.client import API_SECRET_NAME

    url = (secrets.read(API_SECRET_NAME) or {}).get("url")
    if not url:
        return Step("Site en ligne (Vercel)", False, "adresse inconnue", ["uv run skoolathome setup"])
    try:
        status = get(f"{url}/api/me", timeout=10).status_code
    except httpx.HTTPError as error:
        return Step("Site en ligne (Vercel)", False, f"{url} ne répond pas ({type(error).__name__})")
    if status == 401:  # the API answers, and asks for a paired device: as expected
        return Step("Site en ligne (Vercel)", True, url)
    return Step("Site en ligne (Vercel)", False, f"{url} répond {status}",
                ["vérifier le déploiement Vercel et ses variables"])


def unit_dir() -> Path:
    return Path.home() / ".config" / "systemd" / "user"


def render_unit(text: str, repo: Path, uv: str) -> str:
    """A unit file with this clone's path and this uv, instead of the developer's."""
    return text.replace(UNIT_REPO, str(repo)).replace(UNIT_UV, uv)


def check_timers(run: Run = _quiet) -> Step:
    target = unit_dir()
    missing = [name for name in TIMERS for suffix in ("service", "timer")
               if not (target / f"skoolathome-{name}.{suffix}").is_file()]
    if missing:
        return Step("Minuteries", False, f"{len(missing)} fichier(s) à installer", ["uv run skoolathome setup"])
    home = str(Path.home())
    stale = [name for name in TIMERS if f"WorkingDirectory={REPO}\n" not in
             (target / f"skoolathome-{name}.service").read_text().replace("%h", home)]
    off = [name for name in TIMERS
           if run("systemctl", "--user", "is-enabled", f"skoolathome-{name}.timer").stdout.strip() != "enabled"]
    if stale:
        return Step("Minuteries", False, f"chemin à corriger : {', '.join(stale)}", ["uv run skoolathome setup"])
    if off:
        return Step("Minuteries", False, f"pas activées : {', '.join(off)}",
                    ["systemctl --user enable --now " + " ".join(f"skoolathome-{n}.timer" for n in off)])
    return Step("Minuteries", True, "installées et activées")


def check_langfuse() -> Step:
    if secrets.read("langfuse"):
        return Step("Langfuse (facultatif)", True, "configuré")
    return Step("Langfuse (facultatif)", True, "pas installé : les fiches se font sans",
                ["deploy/langfuse/langfuse.sh init && deploy/langfuse/langfuse.sh start"])


def report() -> list[Step]:
    return [check_local_db(), check_ecoledirecte(), check_models(), check_signer(), check_api(),
            check_timers(), check_langfuse()]


def show(steps: list[Step], say: Callable[[str], None] = print) -> None:
    for step in steps:
        say(f"{'✓' if step.ok else '✗'} {step.name} : {step.detail}")
        for todo in step.todo:
            say(f"    → {todo}")


# ----------------------------------------------------------------------------- the actions


def db_password(directory: Path | None = None) -> bool:
    """The local database's password, made once (mode 600). True when it was made now."""
    import os

    root = secrets._resolve_dir(directory)
    path = root / "app-db-password"
    if path.exists():
        return False
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as file:
        file.write(random.token_hex(24) + "\n")
    return True


def migrate_local(say) -> bool:
    import psycopg

    from skoolathome.store import db
    from skoolathome.store.migrate import migrate

    try:
        with psycopg.connect(db.database_url(), autocommit=True, connect_timeout=5) as conn:
            applied = migrate(conn)
    except psycopg.OperationalError as error:
        say(f"Base locale injoignable : {str(error).strip()[:200]}")
        return False
    say(f"Base locale à jour ({len(applied)} migration(s) appliquée(s)).")
    return True


def local_db(ask: Ask, say, run: Run = _run) -> None:
    if db_password():
        say("Mot de passe de la base locale créé (~/.config/skoolathome/app-db-password).")
    status = check_local_db()
    if status.ok:
        say("Base locale démarrée et à jour.")
        return
    if "injoignable" in status.detail:
        if not shutil.which("docker"):
            say("Docker est nécessaire pour la base locale : https://docs.docker.com/engine/install/")
            return
        if not yes(ask, "Démarrer la base locale (Docker : Postgres avec pgvector, sur 127.0.0.1:5433) ?"):
            return
        run("docker", "compose", "-f", str(REPO / "deploy" / "compose.yaml"), "up", "-d", "--wait")
    migrate_local(say)


def choose_student(students: list[dict], ask: Ask, say) -> dict | None:
    """The child this installation works for: the only one with a homework diary, or the one picked."""
    candidates = [s for s in students if "CAHIER_DE_TEXTES" in s.get("modules", [])]
    if not candidates:
        say("Aucun élève de ce compte n'a le cahier de texte ouvert par son établissement : "
            "skoolathome ne peut pas préparer de fiches.")
        return None
    if len(candidates) == 1:
        return candidates[0]
    say("Plusieurs enfants sur ce compte. Une installation travaille pour un seul enfant :")
    for number, student in enumerate(candidates, start=1):
        say(f"  {number}. {student.get('first_name', '')} ({student.get('class_name', '')})")
    while True:
        typed = ask("Numéro de l'enfant : ").strip()
        if typed.isdigit() and 1 <= int(typed) <= len(candidates):
            return candidates[int(typed) - 1]


def ecoledirecte(ask: Ask, say, password: Callable[[str], str] = getpass.getpass, client_factory=None) -> None:
    """The parent's login, the security question once, the child: one login, never a retry."""
    from skoolathome.collectors.ecoledirecte.client import (
        Device,
        EcoleDirecteClient,
        EcoleDirecteError,
    )
    from skoolathome.collectors.ecoledirecte.probe import answer_in_terminal

    conf = secrets.read("ecoledirecte") or {}
    if conf.get("username") and family.read().get("student_id"):
        if not yes(ask, "École Directe est déjà configuré. Se reconnecter pour changer d'identifiants ou d'enfant ?",
                   default=False):
            return
        conf = {}
    if not conf.get("username"):
        say("Identifiants du compte PARENT École Directe. Ils restent sur cet ordinateur "
            "(~/.config/skoolathome/ecoledirecte.json, lisible par toi seul) ; le modèle ne les voit jamais.")
        conf = {"username": ask("Identifiant : ").strip(), "password": password("Mot de passe : ")}
    device = Device(conf["cn"], conf["cv"]) if conf.get("cn") and conf.get("cv") else None
    factory = client_factory or EcoleDirecteClient
    with factory(conf["username"], conf["password"], device) as client:
        try:
            client.connect(answer_in_terminal)
            students = client.students()
        except EcoleDirecteError as error:
            say(f"Connexion refusée par École Directe : {error}. Rien n'est enregistré.")
            return
        if client.device is not None:
            conf.update(cn=client.device.cn, cv=client.device.cv)
    secrets.write("ecoledirecte", conf)
    student = choose_student(students, ask, say)
    if student is None:
        return
    family.remember(student)
    say(f"Enfant : {student.get('first_name', '')}, classe {student.get('class_name') or '?'} : "
        f"fiches de niveau {family.level().name}.")


def models(ask: Ask, say, run: Run = _run) -> None:
    missing = missing_models()
    if missing is None:
        say("Ollama ne répond pas : installe-le d'abord (README, « Local models »), puis relance skoolathome setup.")
        return
    required, optional = missing
    for name in required:
        if yes(ask, f"Télécharger {name} (nécessaire pour les fiches du soir) ?"):
            run("ollama", "pull", name)
    for name in optional:
        role = next((OPTIONAL_ROLES[r] for r, m in _roles().items() if m == name and r in OPTIONAL_ROLES), "")
        if yes(ask, f"Télécharger {name} (facultatif : {role}) ?", default=False):
            run("ollama", "pull", name)


def _roles() -> dict[str, str]:
    from skoolathome.agent import config

    return {role: model.model for role, model in config.load().models.items()}


def signer(ask: Ask, say) -> str | None:
    """The key the site trusts for this desktop's calls. Returns its npub."""
    from skoolathome.publish import keys

    if keys.kind() == "bunker":
        say("Les envois sont signés par le bunker distant (Railway).")
        return None
    npub = keys.new_local()
    say(f"Clé de cet ordinateur : {npub}")
    return npub


def vercel_variables(npub: str | None) -> list[str]:
    """What to paste in Vercel (Settings, Environment Variables), with fresh secrets."""
    from skoolathome.api.push import generate_vapid_keys

    public, private = generate_vapid_keys()
    return [
        f"SKOOLATHOME_AGENT_PUBKEY={npub or '<l’identité du bunker, npub1…>'}",
        f"SKOOLATHOME_VAPID_PUBLIC_KEY={public}",
        f"SKOOLATHOME_VAPID_PRIVATE_KEY={private}",
        f"CRON_SECRET={random.token_hex(32)}",
    ]


def online(ask: Ask, say, npub: str | None, password: Callable[[str], str] = getpass.getpass) -> None:
    """The site: Vercel's variables, its address, the online database's migrations."""
    from skoolathome.publish.client import API_SECRET_NAME

    url = (secrets.read(API_SECRET_NAME) or {}).get("url")
    if not url:
        say("\nLe site en ligne (gratuit) : un compte GitHub, un compte Vercel (offre Hobby).")
        say("  1. Fais un fork du dépôt sur GitHub, puis importe-le dans Vercel (Add New, Project).")
        say("  2. Dans le projet Vercel, onglet Storage : ajoute une base Neon, région Europe.")
        say("  3. Settings, Environment Variables (Production) : colle ces lignes (Vercel accepte un collage "
            "de plusieurs lignes) :\n")
        for line in vercel_variables(npub):
            say(f"     {line}")
        say("\n  4. Deployments : Redeploy, pour que le site lise ces variables.")
        typed = ask("\nAdresse du site une fois déployé (https://….vercel.app), vide pour finir plus tard : ").strip()
        if not typed:
            return
        if not typed.startswith("https://"):
            say("L'adresse doit commencer par https:// ; relance skoolathome setup.")
            return
        url = typed.rstrip("/")
        secrets.write(API_SECRET_NAME, {"url": url})
    say(f"Site : {url}")
    database = password("Adresse de la base Neon (DATABASE_URL, dans Vercel, Storage), vide pour passer : ").strip()
    if database:
        migrate_online(database, say)


def migrate_online(database_url: str, say) -> bool:
    """The online database's migrations, from this desktop: the address is used once, not kept."""
    import psycopg

    from skoolathome.api import MIGRATIONS_DIR
    from skoolathome.store.migrate import migrate

    try:
        with psycopg.connect(database_url, autocommit=True, connect_timeout=10) as conn:
            applied = migrate(conn, MIGRATIONS_DIR)
    except psycopg.Error as error:
        say(f"Base en ligne injoignable : {type(error).__name__}")
        return False
    say(f"Base en ligne à jour ({len(applied)} migration(s) appliquée(s)).")
    return True


def timers(ask: Ask, say, run: Run = _run) -> None:
    """The unit files written with this clone's path, then enabled if the parent agrees."""
    uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
    target = unit_dir()
    target.mkdir(parents=True, exist_ok=True)
    for name in TIMERS:
        for suffix in ("service", "timer"):
            source = UNITS_DIR / f"skoolathome-{name}.{suffix}"
            (target / source.name).write_text(render_unit(source.read_text(), REPO, uv))
    run("systemctl", "--user", "daemon-reload")
    say(f"Minuteries écrites dans {target}, pour {REPO}.")
    say("  Collecte École Directe à 7 h 15 et 18 h 30, fiches à 20 h 30, explications toutes les 5 min "
        "de 7 h à 22 h, relecture de la veille à 0 h 30, propositions de règles le samedi.")
    if yes(ask, "Les activer maintenant ?"):
        run("systemctl", "--user", "enable", "--now", *[f"skoolathome-{name}.timer" for name in TIMERS])
        run("loginctl", "enable-linger", getpass.getuser())


def first_collection(ask: Ask, say, run: Run = _run) -> None:
    """École Directe read once now: the home page and the first sheets need it."""
    if not (check_local_db().ok and check_ecoledirecte().ok):
        say("À faire quand la base locale et École Directe seront prêtes : uv run skoolathome collect")
        return
    if not yes(ask, "Lire École Directe maintenant (emploi du temps, cahier de texte, notes) ?"):
        return
    publish = ["--publish"] if check_api().ok and check_signer().ok else []
    run(shutil.which("uv") or "uv", "run", "skoolathome", "collect", *publish)


def guided(ask: Ask = input, say=print) -> int:
    """Every step in order: each one can be skipped and done later by running setup again."""
    say("Installation de skoolathome pour une famille. Chaque étape peut être refaite en relançant "
        "« uv run skoolathome setup ».\n")
    say("1. Base locale")
    local_db(ask, say)
    say("\n2. École Directe")
    ecoledirecte(ask, say)
    say("\n3. Modèles")
    models(ask, say)
    say("\n4. Signature des envois")
    npub = signer(ask, say)
    say("\n5. Site en ligne")
    online(ask, say, npub)
    say("\n6. Première collecte")
    first_collection(ask, say)
    say("\n7. Minuteries")
    if yes(ask, "Installer les minuteries (collecte, fiches du soir, explications, nuit) ?"):
        timers(ask, say)
    say("\nOù en est l'installation :")
    show(report(), say)
    say("\nEnsuite : « uv run skoolathome pair » pour le téléphone du parent, puis « uv run skoolathome plan » "
        "pour voir ce que ce soir préparerait.")
    return 0
