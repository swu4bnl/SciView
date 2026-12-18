# Deferred research questions

Follow [the current decisions](SCIVIEW_DIRECTION.md). The following examples are background for future research only.

## Work from three scientific examples

1. Run SAXS and WAXS simultaneously with separate masks and calibrations. Edit WAXS while both run. Explain what changes on screen, which settings each incoming frame uses, and how I know what an old figure represents.
2. Change one angle, revise a mask, then restore the previous settings. Show how I compare the results without managing filenames. Reopen after a source has moved or software has changed. Explain what remains viewable and what can be recalculated.
3. Generate a reciprocal-space map, take a line cut and fit a peak. Show how data could move between these steps without a file round trip. Show a Waterfall and heatmap of one compatible curve series. Identify where differing coordinates or uncertainty models require an explicit scientific choice.

## Inspect the existing work first

Follow a real input through src/sciview/sources, src/sciview/session, main.py, tabs/reduction_tab.py, tabs/batch_tab.py, src/sciview/processing/batch.py, waterfall.py, figure_processing.py and the Notebook. Check src/sciview/data/models.py, processing/interfaces.py, scianalysis_adapter.py and the launchers for prior headless work. Distinguish working paths from unused models. Cite files and functions. Identify duplicated state, avoidable copies, widget dependencies and existing pieces worth retaining. Check whether two concurrent jobs can share a backend safely.

## Compare alternatives on the same evidence

- Compare reworking Batch with extracting a smaller shared executor. Distinguish independent protocols from dependent steps. Sketch the smallest migration that preserves existing exports and older notebooks.
- Compare keeping only instructions, retaining all numerical results, and selective caching. Consider live acquisition that cannot be replayed, network loss, immutable identifiers, changing masks, source checksums, calibration geometry, numerical tolerances and software versions. Show which changes invalidate which computations. Include workspace portability without manual resource files.
- Separate data access from computation. Compare one image, one representative series and a repeated run. Measure reading/decompression, geometry construction, bin assignment, intensity aggregation, uncertainty, writing and display separately. Record cold and warm time, frames per second, peak memory and bytes retained. Report real measurements separately from estimates. Use representative local data. Obtain explicit authorization before accessing a remote instrument or service.
- The installed SciAnalysis circular_average_q_bin uses a q map, masks, histograms and bin assignments. Check what is already reused. Benchmark fixed-geometry pixel-to-bin reuse against today's path before considering a new backend. Verify coordinates, intensities, uncertainties, bin edges, masked pixels and sectors against reference cases. Compare pyFAI sparse integration where scientifically equivalent. Check actual Tiled adapter and storage chunk behavior before claiming lower disk I/O.

## Return a short design review

Give an independent recommendation, the strongest counterargument, one proposed experiment, and a plain-language sketch of what the scientist sees. Mark open decisions clearly. Prefer a small number of consequential questions. No model or interface redesign has been approved yet.
