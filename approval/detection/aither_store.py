"""Shell-path patterns for the Aither home and its protected stores (#109367).

The terminal approval gate (approval.detection.patterns) prompts before destructive verbs reach these
targets; the store list is AITHER_PROTECTED_SUBPATHS, shared with agent.file_safety's write deny.
"""
import re

from aither_cli.home_data_layout import AITHER_PROTECTED_SUBPATHS

# The Aither home itself and the application-owned stores the file tools refuse to write
# (AITHER_PROTECTED_SUBPATHS: state.db, sessions/, vault/, ...). Destroying them is recoverable only
# from backup, so destructive shell verbs on these targets prompt; reads and copies OUT stay clean.
_AITHER_HOME_ROOT = r'(?:~/\.aither|(?:\$home|\$\{home\})/\.aither|(?:\$aither_home|\$\{aither_home\}))'
_PATH_WORD_END = r'["\']?(?=[\s"\'`;|&<>()]|$)'
# A store, its SQLite sidecars (state.db-wal) or a path inside a directory store (sessions/x.jsonl).
# Neighbours such as state.db.bak or sessions-old.tar are not stores (agent.file_safety agrees).
_AITHER_STORE_FILE = (
    _AITHER_HOME_ROOT + r'/(?:' + '|'.join(
        re.escape(sub) + (r'(?:-wal|-shm|-journal)?' if sub.endswith('.db') else r'(?:/[^\s"\'`;|&<>()]*)?')
        for sub in AITHER_PROTECTED_SUBPATHS) + r')' + _PATH_WORD_END
)
# Overwrites inside credential directories must prompt (vault.key, MCP OAuth tokens, browser cookies).
# New session transcript files stay clean, as before; only the sessions/ root is an overwrite target.
_AITHER_STORE_ROOT = (
    _AITHER_HOME_ROOT + r'/(?:' + '|'.join(
        re.escape(sub) + (
            r'(?:-wal|-shm|-journal)?' if sub.endswith('.db')
            else r'/?' if sub == 'sessions' else r'(?:/[^\s"\'`;|&<>()]*)?'
        )
        for sub in AITHER_PROTECTED_SUBPATHS) + r')' + _PATH_WORD_END
)
_AITHER_HOME_BARE = rf'{_AITHER_HOME_ROOT}/?\*?{_PATH_WORD_END}'
_AITHER_STORE_PATH = rf'(?:{_AITHER_STORE_FILE}|{_AITHER_HOME_BARE})'
