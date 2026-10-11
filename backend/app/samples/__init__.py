"""Real sample data: a real office RGB-D scan, its walkthrough video and photos (TUM RGB-D, CC BY 4.0), real CCTV-style
footage (TUM, Intel IoT Devkit, CC BY 4.0) and the optional model files, with licences and attribution.

* ``catalog``: what each sample / model is, where it downloads from (sizes and sha256 pinned), licence, attribution.
* ``fetch``: resumable, checksum-verified downloads into ``data_dir/samples/<id>/`` and ``data_dir/models/``.
* ``tum``: TUM RGB-D sequence -> capture bundle, plain video + photo set, ground truth and trajectory error (ATE).
* ``presets``: hand-made plans and camera calibrations for the CCTV clips, ground-truth settings.
* ``load``: loads a sample into an organisation (spaces, scans, cameras; the ``samples.load`` and
  ``models.download`` jobs) and reports the state for ``GET /samples`` and ``GET /system/models``.
* ``python -m app.samples list | fetch <id|all> | load <id|all> [--publish] [--wait]``: the same from a shell.

Heavy imports (OpenCV, scipy, httpx) happen inside the functions, so importing this package is cheap.
"""
