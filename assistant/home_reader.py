"""Single-owner archive shared by the standalone and HTTPS installations."""

import asyncio
import os
from pathlib import Path

from .account_catalog import Catalog
from .account_login import locked_session
from .archive_rows import install_rows
from .collector.__main__ import remove_session
from .home_policy import HomeArchive
from .store import Store, _iso, _now
from .study_facts import install


class HomeCatalog(Catalog):
    # Installed bots are identified by their stable Telegram ID at publication.
    legacy_service = False

    def start_unlinked(self):
        # A recovered archive has no reusable Telegram login. Keep it sealed
        # through restarts until Telegram has supplied a fresh peer inventory.
        with self.store._db() as db:
            if (
                db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name='home_recovery'"
                ).fetchone()
                and db.execute("SELECT 1 FROM home_recovery WHERE id=1").fetchone()
                and not db.execute("SELECT 1 FROM account_access").fetchone()
                and not db.execute(
                    "SELECT 1 FROM data_dialog WHERE selection IS NOT NULL AND blocked IS NULL"
                ).fetchone()
            ):
                return
        self.detach()

    def exclusions(self, db):
        hidden = {self.sid(peer) for (peer,) in db.execute("SELECT bot FROM home_bot")}
        if db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='home_services'"
        ).fetchone():
            hidden.update(s for (s,) in db.execute("SELECT sid FROM home_services"))
        return hidden


def require_reauthentication(catalog, path):
    # A host crash after erase/disconnect may leave the old session on disk.
    # Never reconnect it if the durable archive no longer records a link.
    with catalog.store._db() as db:
        catalog.check(db)
        if not db.execute(
            "SELECT 1 FROM account_state WHERE linked=1 AND policy=?",
            (catalog.signature,),
        ).fetchone():
            remove_session(path)


def check_installation(store, owner):
    """Only the isolated reader can initialise an installation."""
    catalog = Catalog(store, HomeArchive(owner=str(owner)), int(owner))
    with store._db() as db:
        catalog.check(db)
        if (
            not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='home_installation'"
            ).fetchone()
            or not db.execute(
                "SELECT 1 FROM home_installation h JOIN account_state a ON a.policy=h.policy WHERE h.policy=?",
                (catalog.signature,),
            ).fetchone()
        ):
            raise PermissionError


def install_owner(db):
    db.execute("""CREATE TABLE IF NOT EXISTS home_installation(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), policy TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS home_bot(
            id INTEGER PRIMARY KEY CHECK(id=1), bot INTEGER NOT NULL,
            observed INTEGER NOT NULL, started INTEGER NOT NULL DEFAULT 0)""")

    db.execute("""CREATE TABLE IF NOT EXISTS account_alias(
            peer_key TEXT PRIMARY KEY, sid TEXT UNIQUE NOT NULL) WITHOUT ROWID""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS account_alias_reset AFTER DELETE ON account_state
                      BEGIN DELETE FROM account_alias; END""")


def home_catalog(store, owner, bot_id=None, *, first_owner=False):
    if type(owner) is not int or not 1 <= owner < 10**16 or store.demo:
        raise PermissionError
    archive = HomeArchive(owner=str(owner))
    catalog = HomeCatalog(store, archive, owner)
    with store._db(True) as db:
        # Keep a durable owner binding even when the owner disconnects. Reusing
        # storage for another account needs a new, empty installation directory.
        install_owner(db)
        catalog.aliases = dict(db.execute("SELECT peer_key,sid FROM account_alias"))
        prior = db.execute("SELECT policy FROM home_installation").fetchone()
        binding = db.execute("SELECT policy FROM study_binding").fetchone()
        if first_owner:
            from .recovery import FORMAT

            db.execute(f"PRAGMA user_version={FORMAT}")
            if prior:
                raise PermissionError
            db.execute("""CREATE TABLE IF NOT EXISTS local_owner(
                id INTEGER PRIMARY KEY CHECK(id=1),owner INTEGER NOT NULL)""")
            db.execute("INSERT INTO local_owner VALUES(1,?)", (owner,))
        if prior and prior[0] != catalog.signature:
            raise PermissionError
        if not prior:
            if (
                binding
                or db.execute("SELECT 1 FROM data_dialog LIMIT 1").fetchone()
                or db.execute("SELECT connected FROM data_state").fetchone()[0]
            ):
                raise PermissionError
            db.execute(
                "INSERT INTO home_installation VALUES (1,?)", (catalog.signature,)
            )
        if binding and binding[0] != catalog.signature:
            raise PermissionError
        if bot_id is not None:
            existing = db.execute("SELECT bot FROM home_bot").fetchone()
            if not 1 <= bot_id < 10**16 or (existing and existing[0] != bot_id):
                raise PermissionError
            db.execute(
                "INSERT OR IGNORE INTO home_bot(id,bot,observed) VALUES(1,?,0)",
                (bot_id,),
            )
        db.execute("UPDATE home_bot SET observed=0")
        install_rows(db)
        db.execute("CREATE INDEX IF NOT EXISTS study_replies ON study_row(sid,reply)")
        install(db)
        if not binding:
            # Use the existing local archive permissions, retention, search and
            # digest paths. The verified account lease separately gates live data.
            db.execute(
                "INSERT INTO study_binding VALUES (1,?,?,?)",
                (catalog.signature, _iso(_now()), archive.until),
            )
            db.execute("UPDATE data_state SET connected=1")
    catalog.attach()
    return catalog


def main():
    from .account_sync import Reader

    try:
        with locked_session() as path:
            bot_id = os.environ.get("SOVA_HOME_BOT_ID")
            catalog = home_catalog(
                Store("/db/assistant.sqlite3"),
                int(os.environ["ASSISTANT_OWNER_ID"]),
                int(bot_id) if bot_id else None,
            )
            require_reauthentication(catalog, path)
            asyncio.run(
                Reader(catalog, path).serve(
                    Path("/link/reader.sock"),
                    private_desktop=True,
                    desktop_socket=Path("/link/owner.sock"),
                )
            )
    except (Exception, KeyboardInterrupt):  # noqa: BLE001
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
