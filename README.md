# Tek Scope Analyzer

GUI for browsing and processing Tektronix oscilloscope waveforms (`.wfm`),
built for FastFrame acquisitions where each frame is one trigger event
(e.g. ⁵⁵Fe events recorded with a charge-sensitive preamp).

![layout](docs/screenshot.png)

## Run

```sh
python3 scope_analyzer.py                      # loads all .wfm in ./Waveforms_data
python3 scope_analyzer.py path/to/ch1.wfm ...  # load specific files
```

Requires: Python 3, `numpy`, `PyQt5`, `pyqtgraph` (all present in the
miniforge base environment).

## Usage

- **Open WFM…** adds files (multi-select); each file is one channel, with
  Tektronix-style colors picked from the `chN` tag in the filename. You can
  also drag & drop `.wfm` files onto the window. **Clear** empties the session.
- **Event navigation**: ◀/▶ buttons, spinbox, slider, or keyboard —
  `←`/`→` step one event, `PgUp`/`PgDn` step 10, `Home`/`End` jump to
  first/last. The trigger timestamp and the Δt to the previous event are
  shown for each event.
- **Layout**: *Stacked* (default) gives each channel its own plot with linked
  time axes — best when channels have very different scales; *Overlay* puts
  all channels on one scope-like plot with a legend.
- **Zoom/pan** with the mouse (pyqtgraph: drag = pan, wheel = zoom,
  right-drag = axis zoom). `R` or *Reset zoom* shows the full record again.
  *Auto Y scale per event* re-fits the vertical axis as you browse.
- **Measurements** for the current event and each visible channel: baseline
  (mean of the early pre-trigger samples), RMS noise, min, max, and
  amplitude relative to baseline.

Traces are drawn with peak-preserving downsampling, so narrow spikes stay
visible even with 500k-point records, and stepping through events takes
~10 ms.

## Files

- `tekwfm.py` — standalone reader for `:WFM#003` files (DPO/MSO 5k/7k/70k
  series), FastFrame-aware. The curve buffer is memory-mapped, so a 62 MB
  file opens instantly and only the displayed event is read from disk.
  Exposes per-frame trigger timestamps (`gmt_sec` + `frac_sec`) and the
  sub-sample trigger offset (`tt_offset`).
- `scope_analyzer.py` — the PyQt5 + pyqtgraph GUI.

## Notes / next steps

Planned processing features can hook into `Channel.measurements()` /
`TekWfm.volts()`: pulse-height spectra over all events, baseline
subtraction, filtering, rise-time fits, etc.
