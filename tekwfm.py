"""
Reader for Tektronix .wfm waveform files (format :WFM#003, as written by
DPO/MSO 5k/7k/70k-series scopes), including FastFrame acquisitions.

The curve data is memory-mapped, so opening a file is cheap and individual
frames (events) are only read from disk when accessed.

Format reference: Tektronix "Performance Oscilloscope Reference Waveform
File Format" (077-0220-xx).
"""

import os
import struct
import warnings

import numpy as np

# Explicit-dimension format codes -> numpy dtype characters
_FORMAT_CODES = {
    0: 'i2',  # int16
    1: 'i4',  # int32
    2: 'u4',  # uint32
    3: 'u8',  # uint64
    4: 'f4',  # float32
    5: 'f8',  # float64
    6: 'u1',  # uint8
    7: 'i1',  # int8
}

# Fixed byte offsets of the fields we need, valid for :WFM#003
_BASE_HEADER_SIZE = 838
_UPDATE_SPEC_SIZE = 24   # per extra FastFrame
_CURVE_SPEC_SIZE = 30    # per extra FastFrame


class WfmReadError(Exception):
    pass


class TekWfm:
    """A parsed .wfm file. Frames (events) are exposed lazily via volts()."""

    def __init__(self, path):
        self.path = path
        self.filesize = os.path.getsize(path)
        with open(path, 'rb') as f:
            header = f.read(_BASE_HEADER_SIZE)
        if len(header) < _BASE_HEADER_SIZE:
            raise WfmReadError(f'{path}: file too short to be a WFM file')

        magic = struct.unpack_from('<H', header, 0)[0]
        if magic == 0x0F0F:
            self._bo = '<'
        elif magic == 0xF0F0:
            self._bo = '>'
        else:
            raise WfmReadError(f'{path}: bad byte-order magic 0x{magic:04X} '
                               '(not a Tektronix WFM file?)')

        self.version = header[2:10].decode('ascii', errors='replace')
        if self.version != ':WFM#003':
            raise WfmReadError(f'{path}: unsupported version {self.version!r} '
                               '(only :WFM#003 is supported)')

        u = lambda fmt, off: struct.unpack_from(self._bo + fmt, header, off)[0]

        self.bytes_per_point = u('B', 15)
        self.curve_offset = u('i', 16)
        n_extra = u('I', 72)
        self.set_type = u('i', 78)            # 0 = single, 1 = FastFrame
        self.frames = n_extra + 1
        self.summary_frame = u('h', 154)      # last frame is a summary if != 0

        # Explicit dimension 1: vertical scaling
        self.vscale = u('d', 168)             # volts per LSB
        self.voffset = u('d', 176)            # volts
        self.vunits = header[188:208].split(b'\x00')[0].decode('ascii',
                                                               errors='replace')
        fmt_code = u('i', 240)
        if fmt_code not in _FORMAT_CODES:
            raise WfmReadError(f'{path}: unknown curve format code {fmt_code}')
        self._dtype = np.dtype(self._bo + _FORMAT_CODES[fmt_code])
        if self._dtype.itemsize != self.bytes_per_point:
            raise WfmReadError(f'{path}: format code {fmt_code} disagrees with '
                               f'bytes-per-point {self.bytes_per_point}')

        # Implicit dimension 1: time base
        self.tscale = u('d', 488)             # seconds per point
        self.tstart = u('d', 496)             # time of first point vs trigger
        self.record_len = u('I', 504)
        self.tunits = header[508:528].split(b'\x00')[0].decode('ascii',
                                                               errors='replace')

        # Frame 0 trigger timestamp + curve layout
        tt_offset = [u('d', 788)]             # trigger pos, fraction of sample
        frac_sec = [u('d', 796)]
        gmt_sec = [u('i', 804)]
        data_start = u('I', 822)              # offsets within one frame buffer
        postcharge_start = u('I', 826)
        frame_bytes = u('I', 834)             # full buffer incl. pre/postcharge

        # Extra FastFrame headers: N update specs, then N curve specs
        if n_extra:
            extra_size = n_extra * (_UPDATE_SPEC_SIZE + _CURVE_SPEC_SIZE)
            with open(path, 'rb') as f:
                f.seek(_BASE_HEADER_SIZE)
                extra = f.read(extra_size)
            if len(extra) < extra_size:
                raise WfmReadError(f'{path}: truncated FastFrame headers')
            for i in range(n_extra):
                off = i * _UPDATE_SPEC_SIZE
                tt_offset.append(struct.unpack_from(self._bo + 'd', extra, off + 4)[0])
                frac_sec.append(struct.unpack_from(self._bo + 'd', extra, off + 12)[0])
                gmt_sec.append(struct.unpack_from(self._bo + 'i', extra, off + 20)[0])
            cs_base = n_extra * _UPDATE_SPEC_SIZE
            for i in range(n_extra):
                off = cs_base + i * _CURVE_SPEC_SIZE
                ds = struct.unpack_from(self._bo + 'I', extra, off + 14)[0]
                ps = struct.unpack_from(self._bo + 'I', extra, off + 18)[0]
                if ds != data_start or ps != postcharge_start:
                    raise WfmReadError(f'{path}: frame {i + 1} has a different '
                                       'curve layout (unsupported)')

        self.tt_offset = np.asarray(tt_offset)
        self.frac_sec = np.asarray(frac_sec)
        self.gmt_sec = np.asarray(gmt_sec, dtype=np.int64)

        # Memory-map the curve buffer: one row per frame, then cut away the
        # pre/postcharge points so columns are exactly the record.
        isz = self._dtype.itemsize
        if frame_bytes % isz or data_start % isz or postcharge_start % isz:
            raise WfmReadError(f'{path}: curve offsets not aligned to point size')
        avail = (self.filesize - self.curve_offset) // frame_bytes
        if avail < self.frames:
            warnings.warn(f'{path}: file truncated, only {avail} of '
                          f'{self.frames} frames present')
            self.frames = avail
        raw = np.memmap(path, dtype=self._dtype, mode='r',
                        offset=self.curve_offset,
                        shape=(self.frames, frame_bytes // isz))
        self._raw = raw[:, data_start // isz: postcharge_start // isz]
        if self._raw.shape[1] != self.record_len:
            # Trust the curve specs over the dimension size, but say so.
            warnings.warn(f'{path}: record length {self.record_len} != curve '
                          f'data size {self._raw.shape[1]}; using the latter')
            self.record_len = self._raw.shape[1]

    # ------------------------------------------------------------------ data

    def raw(self, frame):
        """Raw ADC codes of one frame (no copy, memory-mapped)."""
        return self._raw[frame]

    def volts(self, frame):
        """One frame scaled to volts, as float32."""
        return self._raw[frame].astype(np.float32) * np.float32(self.vscale) \
            + np.float32(self.voffset)

    def time(self):
        """Time axis in seconds relative to the trigger (same for all frames)."""
        return self.tstart + self.tscale * np.arange(self.record_len)

    def trigger_epoch(self, frame):
        """Absolute trigger time of a frame as seconds since the Unix epoch."""
        return self.gmt_sec[frame] + self.frac_sec[frame]

    # ------------------------------------------------------------------ misc

    @property
    def sample_rate(self):
        return 1.0 / self.tscale

    def __repr__(self):
        return (f'TekWfm({os.path.basename(self.path)!r}: {self.frames} frame(s)'
                f' x {self.record_len} pts @ {self.sample_rate:.4g} S/s)')
