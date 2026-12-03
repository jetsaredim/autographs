"""Exchange staged and live wallet directories on the Linux deployment host."""

import ctypes
import os
import sys


def exchange(staged, live):
    for path in (staged, live):
        if not os.path.isdir(path) or os.path.islink(path):
            raise OSError(f"Expected a real wallet directory: {path}")

    # Exchange keeps the live path present even if deployment is interrupted.
    at_fdcwd = -100
    rename_exchange = 2
    renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
    renameat2.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    renameat2.restype = ctypes.c_int
    if renameat2(at_fdcwd, os.fsencode(staged), at_fdcwd, os.fsencode(live), rename_exchange) != 0:
        error = ctypes.get_errno()
        raise OSError(error, "Wallet directory exchange failed")


if __name__ == "__main__":
    exchange(*sys.argv[1:])
