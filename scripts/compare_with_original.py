"""Compare a TARSUS Step 7 table with the original pipeline's, by peptide and by spectrum.

The showcase page (``site/index.html``) reports the purified human GAPDH comparison
with these numbers: unique substituted peptides found by each pipeline, how many
both find, and whether those get the same change at the same position (D-083).

Peptide unit: the substituted peptide sequence (``dependent``), Leu normalised to
Ile on both sides (MS cannot tell them apart). Agreement on a shared peptide means
the same set of (origin, destination, ``mistranslatedPos``). Spectrum IDs are
normalised to ``file:scan:charge`` (the original writes ``file:scan:charge``,
TARSUS ``file_sub.scan.scan.charge``).

Usage::

    uv run python scripts/compare_with_original.py            # GAPDH, run 616275f
    uv run python scripts/compare_with_original.py --original A/subs.ipc --tarsus B/subs.ipc
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import polars as pl

ORIGINAL_GAPDH = Path(
    "/home/labs/pilpel/slavat/tehilapaper/revisions/hoMS/GAPDH/2d/fragpipe_fullpipeline/subs.ipc"
)
TARSUS_GAPDH = Path("output/2026-11-05-d073/gapdh_24814/07_analyze/subs.ipc")
CALL = ["origin", "destination", "mistranslatedPos"]
Call = tuple[str, str, int]


def _spectrum_key(spectrum: str) -> str:
    if ":" in spectrum:
        file, scan, charge = spectrum.split(":")
    else:
        file, scan, _, charge = spectrum.rsplit(".", 3)
        file = file.removesuffix("_sub")
    return f"{file}:{int(scan)}:{charge}"


def load(path: Path) -> pl.DataFrame:
    return pl.read_ipc(path, memory_map=False).select(
        pl.col("Spectrum").map_elements(_spectrum_key, return_dtype=pl.Utf8).alias("spectrum"),
        pl.col("dependent").str.replace_all("L", "I").alias("peptide"),
        pl.col("origin").str.replace_all("L", "I"),
        pl.col("destination").str.replace_all("L", "I"),
        "mistranslatedPos",
    )


def _calls(df: pl.DataFrame, key: str, keep: set[str]) -> dict[str, frozenset[Call]]:
    rows = df.filter(pl.col(key).is_in(list(keep))).select(key, *CALL).unique()
    out: dict[str, set[Call]] = {}
    for k, origin, dest, pos in rows.iter_rows():
        out.setdefault(k, set()).add((origin, dest, pos))
    return {k: frozenset(v) for k, v in out.items()}


def compare(orig: pl.DataFrame, tars: pl.DataFrame) -> dict[str, int]:
    res: dict[str, int] = {}
    for unit in ("peptide", "spectrum"):
        a, b = set(orig[unit]), set(tars[unit])
        shared = a & b
        ca, cb = _calls(orig, unit, shared), _calls(tars, unit, shared)
        res |= {
            f"{unit}_original": len(a),
            f"{unit}_tarsus": len(b),
            f"{unit}_both": len(shared),
            f"{unit}_same_call": sum(ca[k] == cb[k] for k in shared),
        }
    for name, df, other in (("original", orig, tars), ("tarsus", tars, orig)):
        only = df.filter(~pl.col("peptide").is_in(other["peptide"].unique().to_list()))
        per = only.group_by("peptide").agg(pl.col("spectrum").n_unique().alias("n"))
        res[f"peptide_only_{name}"] = per.height
        res[f"peptide_only_{name}_one_spectrum"] = per.filter(pl.col("n") == 1).height
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--original", type=Path, default=ORIGINAL_GAPDH)
    ap.add_argument("--tarsus", type=Path, default=TARSUS_GAPDH)
    args = ap.parse_args()
    res = compare(load(args.original), load(args.tarsus))
    width = max(map(len, res))
    for k, v in res.items():
        print(f"{k:<{width}}  {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
