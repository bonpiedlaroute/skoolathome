"""Who signs the laptop's calls to the API (NIP-98): the remote signer when it is set up, otherwise
a key kept on this laptop.

The remote signer (nip46.py, on Railway) keeps the key off the laptop: the safest, and an
afternoon of setup. The local key is the simple way for another family: one file,
~/.config/skoolathome/agent-key.json, readable by its owner only (mode 600, like the École
Directe password next to it). Anyone who reads it can publish to this family's API, nothing more:
the API trusts this key for the laptop's calls only, and the key can be replaced in one command.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from nostr_sdk import Event, EventBuilder, Keys, Kind, Tag

from skoolathome import secrets
from skoolathome.publish import nip46

SECRET_NAME = "agent-key"  # {"nsec": "nsec1…"}


class LocalSigner:
    """Signs with the key on this laptop. Same interface as nip46.BunkerSession."""

    where = "clé locale"

    def __init__(self, keys: Keys) -> None:
        self._keys = keys
        self.signatures = 0

    def public_key(self):
        return self._keys.public_key()

    def sign(self, kind: int, content: str, tags: list[list[str]]) -> Event:
        event = EventBuilder(Kind(kind), content).tags([Tag.parse(t) for t in tags]).finalize(self._keys)
        self.signatures += 1
        return event

    def close(self) -> None:
        pass


def load_local() -> Keys | None:
    conf = secrets.read(SECRET_NAME)
    return Keys.parse(conf["nsec"]) if conf and conf.get("nsec") else None


def new_local(replace: bool = False) -> str:
    """Make the laptop's key; returns its public key (npub), for SKOOLATHOME_AGENT_PUBKEY."""
    current = load_local()
    if current is not None and not replace:
        return current.public_key().to_bech32()
    keys = Keys.generate()
    secrets.write(SECRET_NAME, {"nsec": keys.secret_key().to_bech32()})
    return keys.public_key().to_bech32()


def kind() -> str | None:
    """« bunker », « local », or None when nothing can sign yet. The bunker first: when both are
    there, the remote signer was set up on purpose."""
    bunker = secrets.read(nip46.SECRET_NAME) or {}
    if bunker.get("uri") and bunker.get("token"):
        return "bunker"
    return "local" if load_local() is not None else None


def check() -> None:
    """Raise FileNotFoundError, with what to run, when nothing can sign."""
    if kind() is None:
        raise FileNotFoundError("rien pour signer : lance « skoolathome setup » (clé locale) "
                                "ou « skoolathome signer new-token » (bunker)")


@contextmanager
def session() -> Iterator[LocalSigner | nip46.BunkerSession]:
    """One signing session: a bunker session (NIP-46), or the local key."""
    check()
    if kind() == "bunker":
        with nip46.BunkerSession() as bunker:
            yield bunker
        return
    yield LocalSigner(load_local())
