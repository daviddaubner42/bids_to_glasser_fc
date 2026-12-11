#!/usr/bin/env python3
"""
Build a per-subject BIDS overlay so fMRIPrep can use the spin-echo EPI
fieldmaps. The original dataset is only read, never modified.

  * Every file of sub-X/ses-N/{anat,func,fmap} (and dataset-level files) is
    symlinked into the overlay, except the JSON sidecars listed below.
  * Fieldmaps are matched to BOLD by run label: BOLD run k uses the fieldmap
    run k pair (dir-AP + dir-PA) when a distinct run-k set exists. If run k
    is missing, incomplete, or byte-identical to the first set, the first set
    is reused for that BOLD run. Both fieldmap JSONs get B0FieldIdentifier and
    the BOLD JSONs get B0FieldSource (same value). These JSONs are written as
    real files (IntendedFor removed); all other fieldmap runs are left
    untagged and are ignored by fMRIPrep.
"""
import json
import os
import re
from glob import glob
from os.path import dirname, join


def link(src, dst, overwrite=True):
    os.makedirs(dirname(dst), exist_ok=True)
    if os.path.lexists(dst):
        if not overwrite:
            return
        os.remove(dst)
    try:
        os.symlink(os.path.abspath(src), dst)
    except FileExistsError:  # created by a concurrent job
        pass


def write_tagged_json(src, dst, tags):
    with open(src) as fh:
        meta = json.load(fh)
    meta.pop("IntendedFor", None)  # avoid mixing association schemes
    meta.update(tags)
    os.makedirs(dirname(dst), exist_ok=True)
    if os.path.lexists(dst):
        os.remove(dst)  # never write through a symlink into rawdata
    with open(dst, "w") as fh:
        json.dump(meta, fh, indent=2)
        fh.write("\n")


def sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(raw_dir, overlay_dir, subid, ses, bold_stems, ok_path):
    sub = f"sub-{subid}"
    raw_sub = join(raw_dir, sub)
    raw_ses = join(raw_sub, ses)

    # ---- choose a fieldmap set for each BOLD run --------------------------
    # Discover complete AP+PA fieldmap sets, keyed by run label.
    fmap = {}  # run -> {"AP": json, "PA": json}
    for j in sorted(glob(join(raw_ses, "fmap", f"{sub}_{ses}_*_epi.json"))):
        mdir = re.search(r"dir-(AP|PA)", os.path.basename(j))
        mrun = re.search(r"run-([A-Za-z0-9]+)", os.path.basename(j))
        if mdir and mrun:
            fmap.setdefault(mrun.group(1), {})[mdir.group(1)] = j

    complete = {r: d for r, d in fmap.items() if set(d) == {"AP", "PA"}}
    if not complete:
        raise ValueError(f"{sub}: no complete AP+PA fieldmap set found")

    # Collapse duplicate sets: a later run whose images are byte-identical to
    # the first distinct set is treated as "the same" and ignored.
    runs = sorted(complete)
    distinct = [runs[0]]
    for r in runs[1:]:
        same = all(
            sha256(complete[r][d].replace(".json", ".nii.gz"))
            == sha256(complete[distinct[0]][d].replace(".json", ".nii.gz"))
            for d in ("AP", "PA")
        )
        if not same:
            distinct.append(r)

    primary = distinct[0]  # used for any BOLD run lacking its own distinct set

    tags = {}  # raw JSON path -> metadata to add
    problems = []
    for stem in bold_stems:
        run = re.search(r"run-([A-Za-z0-9]+)", stem).group(1)
        fmap_run = run if run in distinct else primary
        b0id = f"pepolar_{ses.replace('-', '')}_run{fmap_run}"

        bold_json = join(raw_ses, "func", f"{sub}_{ses}_{stem}_bold.json")
        if not os.path.exists(bold_json):
            problems.append(f"missing {os.path.basename(bold_json)}")
            continue
        tags[bold_json] = {"B0FieldSource": b0id}

        for d in ("AP", "PA"):
            tags[complete[fmap_run][d]] = {"B0FieldIdentifier": b0id}

    if problems:
        raise ValueError(f"{sub}: cannot build overlay:\n  " + "\n  ".join(problems))

    # ---- write the overlay -------------------------------------------------
    os.makedirs(overlay_dir, exist_ok=True)
    for f in os.listdir(raw_dir):  # dataset-level files
        p = join(raw_dir, f)
        if os.path.isfile(p):
            link(p, join(overlay_dir, f), overwrite=False)

    def mirror(src_dir, dst_dir):
        for f in sorted(os.listdir(src_dir)):
            p = join(src_dir, f)
            if not os.path.isfile(p):
                continue
            if p in tags:
                write_tagged_json(p, join(dst_dir, f), tags[p])
            else:
                link(p, join(dst_dir, f))

    mirror(raw_sub, join(overlay_dir, sub))
    mirror(raw_ses, join(overlay_dir, sub, ses))
    for dt in ("anat", "func", "fmap"):
        if os.path.isdir(join(raw_ses, dt)):
            mirror(join(raw_ses, dt), join(overlay_dir, sub, ses, dt))

    os.makedirs(dirname(ok_path), exist_ok=True)
    with open(ok_path, "w") as fh:
        fh.write("overlay OK\n")


if "snakemake" in globals():
    sm = snakemake  # noqa: F821
    main(
        raw_dir=sm.params.raw_dir,
        overlay_dir=sm.params.overlay_dir,
        subid=sm.wildcards.subid,
        ses=sm.params.ses,
        bold_stems=sm.params.bold_stems,
        ok_path=sm.output[0],
    )