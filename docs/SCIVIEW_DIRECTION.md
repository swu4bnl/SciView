# SciView workspace and Notebook decisions

The December 18 Notebook revision discussion and the user's subsequent implementation request supersede earlier proposals. Work in the SciView desktop application. Notebook is unreleased. Retire redundant designs freely and protect users' scientific work.

## Scientific workflow

A scientist starts with a folder, a current detector frame or a selection in Image Browser. The current experiment exists before anyone names or saves it. Image Browser owns browsing, Calibration and Mask Editing own detector resources, Reduction owns integration controls, and Batch owns named analyses and concurrent calculations. Keep the existing tabs. Reuse scientific code across these entry points.

One analysis owns an ordered set of measurements, calibration geometry, a mask and processing instructions. Give it a stable identity independent of its name or any figure. Selecting one analysis must never redirect a running job. Capture the exact inputs at launch. Keep the last successful result and its applied settings together even if the draft changes or the next calculation fails.

Notebook is for writing, inspecting figures and communicating findings. Add a completed result deliberately. Keep data selection, detector previews, ROI editing, processing forms and routine status text out of the document. A figure reveals the actual procedure on demand. Inspecting recorded evidence must not modify the live analysis. Allow deliberate reuse without rewriting the source. Do not create a separate temporary editor tab per figure.

## Save and recovery

Undo and Redo support exploration. Save defines a version. A calculation, incoming file or guessed intent does not. Save the document, its owned evidence and the associated analysis state together. The Markdown file and matching assets directory travel together. Raw detector files remain external and are required for recomputation. Preserve readable evidence offline.

## Design boundaries

Use a named workflow for independent SAXS and WAXS work. Avoid duplicate resource files and manual version suffixes. Future work can extend this to shared processed data views, live intake and sequential operations. Defer the workspace sidebar, indexing, caching and backend replacement. Do not treat those research questions as requirements for this implementation.

## Review

Follow a real measurement from Browser through processing, Notebook, save, reopen and reuse. Check that the scientist can explain differences between two results, including when another analysis is running. Inspect the actual desktop interface. Automated checks support this review.
