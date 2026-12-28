"""Optional ctypes adapter for courieremulib's native TMS320C25.

The caller supplies a locally built courier_hst_dsp library. Firmware
ROM validation remains in Python; no firmware binaries are bundled.
"""
import ctypes as C
from pathlib import Path
from hashlib import sha256


CALLBACK = C.CFUNCTYPE(C.c_int32, C.c_void_p, C.c_uint32, C.c_int16)


def native_dsp_factory(library, timer=True, clock_serial=False):
    lib = C.CDLL(str(Path(library).resolve()))
    lib.hst_new.argtypes = [C.c_void_p, C.c_size_t, C.c_int, C.c_int, CALLBACK, C.c_void_p]
    lib.hst_new.restype = C.c_void_p
    if clock_serial:
        lib.hst_clock_serial.argtypes = [C.c_void_p]
        lib.hst_clock_serial.restype = None
    lib.hst_exchange.argtypes = [C.c_void_p, C.c_uint16]
    lib.hst_exchange.restype = C.c_int
    for name in ('hst_pc', 'hst_fault_pc', 'hst_ifr', 'hst_samples', 'hst_cycles'):
        fn = getattr(lib, name)
        fn.argtypes = [C.c_void_p]
        fn.restype = C.c_uint64 if name == 'hst_cycles' else C.c_uint
    lib.hst_read.argtypes = [C.c_void_p, C.c_uint]
    lib.hst_read.restype = C.c_uint
    lib.hst_free.argtypes = [C.c_void_p]
    lib.hst_free.restype = None

    class NativeDsp:
        def __init__(self, image, pcm_input=None, pcm_output=None, preserve_reply_bit6=False):
            self._ptr = None
            if sha256(image).hexdigest() != 'fbec52575b91142dde70e4f511bc66c9606d922bb07c46e4e171ed5def10dcf4':
                raise ValueError('expected DSP0529 interleaved big-endian program words')
            self._error = None

            def codec(_user, n, tx):
                try:
                    if pcm_output is not None:
                        pcm_output(tx)
                    return int(pcm_input(n)) if pcm_input is not None else 0
                except BaseException as exc:
                    # A Python exception must not escape a C callback.
                    self._error = exc
                    return 0

            self._callback = CALLBACK(codec)
            self._ptr = lib.hst_new(image, len(image), preserve_reply_bit6,
                                    timer, self._callback, None)
            if not self._ptr:
                raise RuntimeError('native DSP boot failed')
            if clock_serial:
                lib.hst_clock_serial(self._ptr)

        def exchange(self, word):
            result = lib.hst_exchange(self._ptr, word)
            if self._error is not None:
                raise self._error
            if result < 0:
                raise RuntimeError(f'native DSP error {result} at PC {lib.hst_pc(self._ptr):04x}, '
                                   f'fault {lib.hst_fault_pc(self._ptr):04x}, '
                                   f'IMR {self.rd(4):04x}, IFR {lib.hst_ifr(self._ptr):04x}')
            return result

        def rd(self, addr):
            return lib.hst_read(self._ptr, addr)

        @property
        def pcm_frames(self):
            return lib.hst_samples(self._ptr)

        def close(self):
            if self._ptr:
                lib.hst_free(self._ptr)
                self._ptr = None

        def __del__(self):
            self.close()

    return NativeDsp
