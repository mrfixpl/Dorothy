"""Sample-preserving zlib stream compression shared by container writers.

Zopfli is optional; the CLI can install verified wheels in its private cache.
Disable it explicitly with
DOROTHY_ZOPFLI=0 for fast mode or a reproducible zlib-only comparison.
"""
import os
import zlib

try:
    from zopfli.zlib import compress as _zopfli_compress
except ImportError:
    _zopfli_compress = None

STRATEGIES = (zlib.Z_DEFAULT_STRATEGY, zlib.Z_FILTERED, zlib.Z_RLE, zlib.Z_HUFFMAN_ONLY)


def zopfli_available():
    return _zopfli_compress is not None


def load_cached_zopfli():
    """Activate a verified private installation without downloading/writing files."""
    global _zopfli_compress
    if zopfli_available():return True
    from .zopfli_setup import verified_package,import_cached
    package=verified_package()
    if package is None:return False
    _zopfli_compress=import_cached(package)
    return True


def zopfli_enabled():
    return zopfli_available() and os.environ.get('DOROTHY_ZOPFLI', '1') != '0'


def verify_stream(packed, raw):
    decoder = zlib.decompressobj()
    try:
        decoded = decoder.decompress(packed, len(raw) + 1)
    except zlib.error as exc:
        raise ValueError('Compressor produced an invalid zlib stream') from exc
    if decoded != raw or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        raise ValueError('Compressor zlib roundtrip/end verification failed')


def compress_zlib(raw, original=None, strategies=STRATEGIES):
    """Keep the smallest verified zlib stream, including the original if supplied.

    No PNG filtering, colour conversion, quantisation or native layout changes.
    15 Zopfli iterations for buffers <1 MiB, 5 for larger buffers; block splitting
    enabled. Original wins ties, preserving byte-identical no-op streams.
    """
    best = original if original is not None else zlib.compress(raw, 9)
    verify_stream(best, raw)
    for strategy in strategies:
        encoder = zlib.compressobj(9, zlib.DEFLATED, zlib.MAX_WBITS, 8, strategy)
        candidate = encoder.compress(raw) + encoder.flush()
        verify_stream(candidate, raw)
        if len(candidate) < len(best):
            best = candidate
    if zopfli_enabled():
        try:
            candidate = _zopfli_compress(raw, numiterations=15 if len(raw)<1024*1024 else 5,
                                         blocksplitting=1, blocksplittingmax=15)
        except Exception as exc:
            raise ValueError('Zopfli compression failed: ' + str(exc)) from exc
        verify_stream(candidate, raw)
        if len(candidate) < len(best):
            best = candidate
    return best
