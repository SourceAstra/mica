"""Start Mica with a product identity in Linux process monitors."""

import ctypes
import runpy


def main() -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
    ]
    libc.prctl.restype = ctypes.c_int
    if libc.prctl(15, ctypes.c_char_p(b"Mica"), 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, "prctl(PR_SET_NAME) failed")
    runpy.run_module("mica", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
