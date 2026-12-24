"""Import this before the app's modules, so that their tests also run off Windows.

It adds only what is missing: file locks (real ones), a constant of subprocess and an empty
registry. On Windows it does nothing.
"""

import os
import subprocess
import sys
import types

if os.name != "nt":
    import fcntl

    def locking(descriptor, mode, _length):
        fcntl.flock(descriptor, mode)

    msvcrt = types.ModuleType("msvcrt")
    msvcrt.LK_LOCK, msvcrt.LK_NBLCK, msvcrt.LK_UNLCK = fcntl.LOCK_EX, fcntl.LOCK_EX | fcntl.LOCK_NB, fcntl.LOCK_UN
    msvcrt.locking = locking
    sys.modules.setdefault("msvcrt", msvcrt)

    def missing(*_args):
        raise FileNotFoundError("no registry here")

    winreg = types.ModuleType("winreg")
    winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE = 1, 2
    winreg.KEY_READ, winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY = 1, 2, 4
    winreg.OpenKey = missing
    sys.modules.setdefault("winreg", winreg)

    if not hasattr(subprocess, "CREATE_NO_WINDOW"):
        subprocess.CREATE_NO_WINDOW = 0
