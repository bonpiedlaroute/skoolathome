"""One installation per family: the child's class in the prompts, a key on the desktop instead of the
remote signer, and `skoolathome setup` to put it all in place."""

from __future__ import annotations

import stat

import httpx
import pytest
from nostr_sdk import PublicKey

from skoolathome import family, setup
from skoolathome.agent.prompts import Prompt
from skoolathome.publish import keys
from skoolathome.publish.client import ApiClient
from skoolathome.publish.nip46 import NIP98_KIND

REAL_READ = family.read  # the tests' family is set by conftest: this one reads the file


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SKOOLATHOME_SECRETS", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("class_name, level, school", [
    ("5EME A", "5e", "collège"), ("5E3", "5e", "collège"), ("6ème 2", "6e", "collège"),
    ("Quatrième B", "4e", "collège"), ("3EME", "3e", "collège"), ("2NDE 4", "seconde", "lycée"),
    ("1ERE G2", "première", "lycée"), ("TLE 1", "terminale", "lycée"), ("CM2 B", "CM2", "primaire"),
    ("ULIS", "collège", "collège"), ("", "collège", "collège"),
])
def test_the_level_comes_from_the_class(class_name, level, school):
    assert family.level_of(class_name) == family.Level(level, school)


def test_the_prompts_say_the_childs_level():
    prompt = Prompt("x", None, [{"role": "user", "content": "un élève de {{niveau}}, un prof de {{etablissement}}"}])
    assert prompt.compile()[0]["content"] == "un élève de 5e, un prof de collège"  # conftest: 5EME A
    assert prompt.compile(niveau="4e")[0]["content"].startswith("un élève de 4e")


def test_the_class_follows_the_school_year(config_dir, monkeypatch):
    monkeypatch.setattr(family, "read", REAL_READ)
    assert family.read() == {} and family.level().name == "collège" and family.student_id() is None
    student = {"id": 4242, "first_name": "Alex", "class_name": "5EME A", "modules": []}
    assert family.remember(student) and not family.remember(student)  # written once
    assert family.student_id() == 4242 and family.level().name == "5e"
    assert family.remember({**student, "class_name": "4EME B"}) and family.level().name == "4e"
    assert stat.S_IMODE((config_dir / "family.json").stat().st_mode) == 0o600


def test_without_the_bunker_the_desktop_signs_with_its_own_key(config_dir):
    assert keys.kind() is None
    with pytest.raises(FileNotFoundError, match="skoolathome setup"):
        keys.check()
    npub = keys.new_local()
    assert keys.kind() == "local" and keys.new_local() == npub  # made once
    assert stat.S_IMODE((config_dir / "agent-key.json").stat().st_mode) == 0o600
    with keys.session() as signer:
        event = signer.sign(NIP98_KIND, "", [["u", "https://x.invalid/api/agent/home"], ["method", "PUT"]])
    assert event.verify() and event.author().to_hex() == PublicKey.parse(npub).to_hex()
    assert keys.new_local(replace=True) != npub


def test_the_bunker_signs_when_it_is_set_up(config_dir):
    keys.new_local()
    (config_dir / "bunker.json").write_text('{"uri": "bunker://abc", "token": "t"}')
    (config_dir / "bunker.json").chmod(0o600)
    assert keys.kind() == "bunker"


def test_a_call_signed_with_the_local_key_carries_it(config_dir):
    keys.new_local()
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Authorization"])
        return httpx.Response(200, json={"ok": True})

    with keys.session() as signer:
        client = ApiClient("https://x.invalid", signer, httpx.Client(transport=httpx.MockTransport(handler)))
        client._call("GET", "/api/agent/feedback")
    assert seen[0].startswith("Nostr ") and signer.signatures == 1


def test_the_units_point_at_this_clone():
    text = (setup.UNITS_DIR / "skoolathome-evening.service").read_text()
    written = setup.render_unit(text, setup.REPO, "/opt/uv")
    assert f"WorkingDirectory={setup.REPO}\n" in written and "ExecStart=/opt/uv run --frozen skoolathome evening" in written
    for name in setup.TIMERS:  # every timer the README lists has its two files
        assert (setup.UNITS_DIR / f"skoolathome-{name}.service").is_file()
        assert (setup.UNITS_DIR / f"skoolathome-{name}.timer").is_file()


def test_the_timers_are_checked_where_systemd_reads_them(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "unit_dir", lambda: tmp_path)
    assert not setup.check_timers().ok
    said = []
    setup.timers(lambda q: "n", said.append, run=lambda *a, **k: None)
    assert (tmp_path / "skoolathome-quality.timer").is_file()
    enabled = lambda *command: type("R", (), {"stdout": "enabled\n"})()
    assert setup.check_timers(run=enabled).ok
    disabled = lambda *command: type("R", (), {"stdout": "disabled\n"})()
    step = setup.check_timers(run=disabled)
    assert not step.ok and "enable --now" in step.todo[0]


def test_one_child_is_picked_among_several():
    students = [{"id": 1, "first_name": "Léa", "class_name": "CM2", "modules": ["EDT"]},
                {"id": 2, "first_name": "Alex", "class_name": "5EME A", "modules": ["CAHIER_DE_TEXTES"]},
                {"id": 3, "first_name": "Sam", "class_name": "3EME", "modules": ["CAHIER_DE_TEXTES", "NOTES"]}]
    said = []
    answers = iter(["9", "2"])
    assert setup.choose_student(students, lambda q: next(answers), said.append)["id"] == 3
    assert setup.choose_student(students[:2], lambda q: "", said.append)["id"] == 2  # the only one with a diary
    assert setup.choose_student(students[:1], lambda q: "", said.append) is None


def test_the_models_ollama_lacks(monkeypatch):
    from skoolathome.agent import config

    models = config.load().models

    def get(url, timeout):
        have = [{"name": models["generator"].model}, {"name": "bge-m3:latest"}]
        return httpx.Response(200, json={"models": have}, request=httpx.Request("GET", url))

    required, optional = setup.missing_models(get)
    assert required == [models["judge"].model]
    assert models["night_judge"].model not in optional  # the judge's model: asked once, as required
    assert models["vision"].model not in optional  # the same as the generator: already there
    step = setup.check_models(get)
    assert not step.ok and f"ollama pull {models['judge'].model}" in step.todo

    def down(url, timeout):
        raise httpx.ConnectError("refused")

    assert setup.missing_models(down) is None and "ne répond pas" in setup.check_models(down).detail


def test_what_vercel_needs(config_dir):
    lines = setup.vercel_variables("npub1abc")
    assert lines[0] == "SKOOLATHOME_AGENT_PUBKEY=npub1abc"
    assert {line.split("=", 1)[0] for line in lines} == {"SKOOLATHOME_AGENT_PUBKEY", "SKOOLATHOME_VAPID_PUBLIC_KEY",
                                                         "SKOOLATHOME_VAPID_PRIVATE_KEY", "CRON_SECRET"}


def test_the_local_database_password_is_made_once(config_dir):
    assert setup.db_password() and not setup.db_password()
    path = config_dir / "app-db-password"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and len(path.read_text().strip()) == 48


class FakeEcoleDirecte:
    """Asks the security question once, then gives the account's children."""

    logins: list = []

    def __init__(self, username, password, device):
        self.device = device
        FakeEcoleDirecte.logins.append((username, password, device))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def connect(self, answer):
        from skoolathome.collectors.ecoledirecte.client import Device

        assert answer("Quelle est ton année de naissance ?", ["1980", "1984"]) == "1984"
        self.device = Device("cn1", "cv1")

    def students(self):
        return [{"id": 4242, "first_name": "Alex", "class_name": "4EME B", "modules": ["CAHIER_DE_TEXTES"]}]


def test_ecole_directe_is_set_up_with_one_login(config_dir, monkeypatch):
    import json

    from skoolathome.collectors.ecoledirecte import probe

    monkeypatch.setattr(family, "read", REAL_READ)
    monkeypatch.setattr(probe, "answer_in_terminal", lambda question, choices: choices[1])
    FakeEcoleDirecte.logins = []
    said = []
    setup.ecoledirecte(lambda q: "parent.dupont", said.append, password=lambda q: "secret",
                       client_factory=FakeEcoleDirecte)
    assert FakeEcoleDirecte.logins == [("parent.dupont", "secret", None)]  # one login
    saved = json.loads((config_dir / "ecoledirecte.json").read_text())
    assert saved == {"username": "parent.dupont", "password": "secret", "cn": "cn1", "cv": "cv1"}
    assert family.student_id() == 4242 and family.level().name == "4e" and "niveau 4e" in said[-1]
    assert setup.check_ecoledirecte().ok
    # Run again: already set up, nothing asked of École Directe unless the parent wants it.
    setup.ecoledirecte(lambda q: "n", said.append, client_factory=FakeEcoleDirecte)
    assert len(FakeEcoleDirecte.logins) == 1
