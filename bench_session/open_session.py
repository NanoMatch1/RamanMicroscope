"""
The record of the open bench session, kept on disk so it survives a restart of the application.

Restarting is what picks up new code, so a session must not end with it: the application reads
this record at start and resumes the session (a new typed-commands log, the same folder). The
record is a small JSON file in the application's data directory (per machine, not in git):

    {"name": "2026-12-08_g1-g2", "folder": "<notebook>/bench_sessions/2026-12-08_g1-g2",
     "started_at": "2026-12-08T13:05:12"}
"""

import json
import os


class OpenSessionStore:
    """Reads, writes and clears the open-session record at `path`."""

    def __init__(self, path):
        self.path = path

    def read(self):
        """The record as a dict, or None when no session is open (or the file is unreadable,
        which is reported by the caller as no session)."""
        if not os.path.isfile(self.path):
            return None
        try:
            with open(self.path) as record_file:
                record = json.load(record_file)
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) and record.get('folder') else None

    def write(self, name, folder, started_at):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        with open(self.path, 'w') as record_file:
            json.dump({'name': name, 'folder': folder, 'started_at': started_at}, record_file,
                      indent=1)

    def clear(self):
        if os.path.isfile(self.path):
            os.remove(self.path)
