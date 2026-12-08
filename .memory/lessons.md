# Lessons — read before changing pipeline code

Distilled from every bug that actually cost us time (D-026 → D-058). This is not a style guide;
each rule below is here because breaking it burned days of cluster time. Update it when a new bug
teaches something the list does not already cover.

---

## The one failure mode that caused most of our bugs

**Silent defaults over missing data.** Not one of our serious bugs was a crash. Every one of them
was code that *quietly did the wrong thing* when data was absent, and reported success:

| Pattern | Where it bit us | Cost |
|---|---|---|
| `.get(col, 0)` on a renamed column | Step 11 read `mistranslatedPos`; Step 7 emits `mistranslated_pos`. Default `0` made the expected position always 1 — unreachable. **Step 11 could never return a row.** | D-048 |
| `fill_null(0)` after a left join | Variants never rescored against base got `delta_score = score - 0 > 0` and were silently admitted | D-048 |
| Reading the wrong column | Step 8 keyed on `Spectrum` (`f_sub.101063.101063.2`) vs MGF titles (`f:101063:2`) → **0/1,113 matched, 0-byte MGF** | D-049 |
| `.done` stamped over empty output | Steps 7/8/9/10/11 marked complete over 0 rows; failure surfaced 3 steps later, misattributed | D-043, D-047 |
| Guardrail checking the wrong artifact | Step 8's guard counted input chunks (4,287 — non-empty!) while its MGF was 0 bytes | D-049 |
| `re.sub` on an absent key | A patch whose key is missing from the workflow is a **no-op**. No error, wrong science. | D-051 |
| Artifact written only at end-of-step | `.calibration_params` written at the end of Step 3a — which is *skipped* on resume via `.done`. Fix silently no-ops on every rerun. | D-051 |
| `[ -s file ]` as a completeness check | A download killed by a timeout left a **truncated 1.6 GB** `.raw` (should be 10.9 GB). "Exists and non-empty" declared it complete and skipped the re-fetch. **I wrote this one myself, in the same session I wrote this table.** | D-055 |

**"Non-empty" is not "complete."** Size, checksum, or a parse is a completeness check. Existence is
not. This applies to downloads, to `.done` sentinels, and to every output file this pipeline writes.

**Rule: when data is missing, raise. Never default.** If a column, file, or key is absent, that is a
contract violation — say so loudly. Steps 7, 8 and 10 now have explicit guardrails. Steps 9 and 11
still do not; add them when you touch those files.

---

## Do not "optimize" a contract you have not read

Commit `e143a46` changed Step 2 to index `*_sub.mzML` instead of the original mzML. It looked free —
half the spectra, same result. It silently moved every spectrum title into a new namespace, and cost
**a full week**: it produced D-032's false scan-number diagnosis, which motivated the peptide-only
Step 4 rewrite (D-044), which produced the NPE (D-045) and the mass disagreement (D-046) — both
*self-inflicted* by the `-varMod 2,33` added to compensate. Step 7 emitted 0 rows for a month.

**Rule: before changing what a step consumes or produces, find what downstream depends on it.**
Spectrum titles, column names, and file namespaces are contracts. `.context/architecture.md` records
the spectrum-title invariant — read it.

---

## Ground truth beats reasoning

We spent a week theorizing about why targeted PepQuery "couldn't work" (D-045, D-046), and wrote a
959-line plan (Option C) to work around it. Then we found the colleagues' completed run at
the reference pipeline's EVpar run — it used exact targeted validation, worked
fine, and its index titles answered the whole question in one `grep`. Option C's premise was false;
we cancelled it unimplemented.

**Rule: before building a workaround, go find a working example.** Read the reference's *artifacts*,
not just its scripts — `second.workflow`, `psmrankall.txt`, `subs.ipc` told us more than the source did.

---

## Reuse the tool's own output; don't reconstruct it

D-051 (first attempt) regex-scraped MSFragger's log for `New fragment_mass_tolerance = 10.0 PPM`
lines to rebuild calibration settings — while FragPipe had already written
`03a_first_pass/fragpipe-second-pass.workflow` containing exactly those values, which is the file the
reference actually consumes.

**Rule: if a tool emits a machine-readable artifact, use it. Parsing a human-readable log to recover
data that exists in structured form is a bug waiting to happen.**

---

## A test that does not call the code is not a test

`TestWorkflowPatching` re-implemented step03c's regex patches *inside the test* and asserted against
its own copy. It would have stayed green if the real function were deleted. Meanwhile the actual
`_patch_workflow` had zero coverage.

**Rules:**
- Every test must import and call the function under test.
- When a bug is found, the regression test must *fail* against the old code first. Verify that.
- Pin invariants that fail silently: e.g. "every key we `re.sub` exists in the template."

---

## Verify the load-bearing assumption before spending cluster time

Before the D-047 rerun (days of compute) we checked the single assumption everything rested on: that
`_sub.mzML` preserves the original scan numbers. First probe said **no** — which would have made the
whole fix wrong. It was a parser bug: ThermoRawFileParser writes `value="2" name="ms level"`,
FragPipe writes them in the opposite order, and an order-sensitive regex silently reported "no
precursor found." Re-probed correctly: identical m/z, charge, msLevel. The fix was sound.

**Rule: name the one assumption the change depends on, and test it directly — cheaply — before
launching. And when a quick check contradicts a well-evidenced conclusion, suspect the check.**

---

## Some bugs are only findable by running it

Steps 8–11 had *never executed successfully*. The moment they did, four bugs surfaced in one hour
(D-049, D-050): a JVM heap larger than its own LSF reservation; an Xvfb display race that only bites
when two shards land on the same host; a missing `mkdir`; PepQuery emitting 26-field rows against its
own 22-column header (4 of 19,913 — zero in the reference's data).

**Rule: green tests are not evidence the pipeline works. Drive it end-to-end.** Prefer a cheap dry
run on real artifacts (`python -c` against `output/trial/...`) before submitting to LSF — that is how
Steps 10 and 11 landed in a single pass.

---

## Faithful ≠ efficient, and that is fine

Step 9 submits one LSF job **per peptide** (4,287 jobs; one JVM + one 150 MB MGF parse each). This
looks broken. It is not — the reference does the same (`n=1`, 6,664 files). It is wasteful, and
batching would probably be result-identical.

**"Probably result-identical" is exactly the reasoning behind `e143a46`.** Deviations from the
reference are allowed, but each one is a deliberate, tested, documented decision — never a passing
tidy-up. Known deliberate deviations: D-048 defect 4 (title-suffix strip), msbooster disabled.

---

## `.done` records THAT a step ran — not WHICH CODE ran it

The single most expensive bug in this project (D-057). `output/trial/03b_candidates` was built
**2026-06-30 13:14**. The fix `4c2d9d6 "I/L normalization in variant peptide generation"` landed
**14:30 — 76 minutes later.** That library therefore held **0 of 7,369,406 `→Ile` variants**, and was
preserved as "unaffected" by *every* subsequent invalidation (D-047's index fix, D-051's calibration
fix, all of them). Each of those judgments was individually correct **about its own change**. None
asked whether Step 3b's artifact predated a fix to *Step 3b*.

Result: **two weeks of AlaGGC results were computed against a search space that could not contain the
answer**, and it was only caught because the substitution spectrum showed an impossible pattern
(D→I = 0 vs 249; N→I = 0 vs 76 — all-or-nothing is technical, never biological).

**Rule: justify every preserved sentinel by artifact provenance, not by reasoning about scope.**

```bash
find output/<run>/<step> -name '<artifact>' -printf '%TY-%Tm-%Td %TH:%TM\n'
git log -1 --format='%ad' --date=format:'%Y-%m-%d %H:%M' -- src/tarsus/steps/<that_step>.py
```

If the artifact is older than the code, it is stale — no matter how confident you are that your
change "doesn't touch that step."

**Corollary — an impossible data pattern is a bug, not a discovery.** Zero-vs-hundreds, perfectly
absent categories, or effects far larger than the biology permits: suspect the pipeline first.

---

## Do not edit source that a running job is importing

Both `TARSUS_BC` and another project (`LIS1`) execute **one shared, editable source
tree**. `orchestration.py` imports each step module **lazily**, when the master reaches it — so a
master running for hours picks up whatever is on disk at that moment. A live edit is executed by a
live pipeline; a briefly-broken file kills a run hours in; and a changed signature meets an `lsf`
module cached in `sys.modules` since Step 1, raising `TypeError` mid-run.

```bash
bjobs | grep us_master     # any master running -> src/tarsus/ is FROZEN
```

Docs, tests, `.memory/` are always safe. Only `src/` is live. **Nothing records which commit produced
a given result** — which is the same disease as D-057 in a different organ.

---

## Test the whole hypothesis, not the piece you happened to name

For weeks I tested **G→A** as *the* signature of `AlaGGC`, on the assumption that the three letters
were the codon read. They are the **anticodon** (D-058). Anticodon `GGC` decodes codon `GCC` = Ala, so
the tRNA is *cognate*; the real prediction is near-cognate misreading giving **X→Ala** from **six**
origins {D,G,P,S,T,V}.

G→A happened to be in that set — **by coincidence**, because the anticodon `GGC` and the Gly codon
`GGC` are the same three letters. So every "G→A is depleted!" test was (a) a sixth of the hypothesis
and (b) underpowered (n=8 vs 5, p=0.171).

**Rules:**
- **Derive the prediction from the mechanism before testing it.** Ask the domain expert for the
  expected result on day one; do not infer it from a filename.
- **A right answer for the wrong reason is not a validated method** — it will not generalise to the
  next condition.
- Beware effects the design makes invisible: all three wobble changes from GCC (GCA/GCG/GCU) are *also
  Alanine*, i.e. **silent** — and wobble is where misreading is most common. A small or null result may
  be the true biology, not a broken pipeline.

---

## A shared lazily-built artifact is a race. Build it ONCE, up front.

PepQuery builds `<db>.fmi` lazily on first use. All 4,784 Step 5 chunks share one `-db`, so with the
index absent **they all raced to write the same file** — and did not merely trip over each other, they
**permanently corrupted it**: the raced index came out **238 MB against a correct 191 MB**, inflated by
concurrent truncate-and-rewrite at different offsets. *Everything* crashes against it, forever, even
single-process hours later (D-059).

**Rule: any artifact that N parallel jobs build lazily on shared state must be built once, serially,
before the fan-out.** The same shape appeared in Step 2's index and in `stage_pepquery_db` — check for
it whenever you add a fan-out.

**Corollary — a fix that addresses *where* but not *how many* is half a fix.** D-054 staged the FASTA
into a writable directory (fixing the permission error) and left the concurrency untouched. I named the
race in that very commit message, said "build it once, serially", and shipped only the staging half.
**Write the guard when you notice the hazard, not later.**

---

## Diagnose from evidence; a plausible mechanism is not a diagnosis

On the FMIndex crash I produced **three** explanations, and the first two were wrong:

1. *"PepQuery bug on large FASTAs"* (the note) — wrong; PepQuery indexes the 101 MB proteome fine.
2. *"A transient race — readers catch the file mid-write"* (mine) — **wrong, and confidently asserted.**
   It fit the symptoms (interleaved crashes and successes, index mtime moving for hours) and I wrote it
   into a decision record. **A transient race predicts the crashes stop once the writing stops.** They
   did not: 11/11 chunks still crashed, single-process, against the stable file.
3. The truth, only from running the experiment: **the file is permanently corrupt.** Deleting it and
   rebuilding cleanly (191 MB) fixed everything.

**Rules:**
- **State what your hypothesis predicts, then test that prediction** — not just whether it "explains"
  what you already saw. Mine made a falsifiable claim (crashes stop) and I never checked it.
- **Then check the blast radius.** I next assumed the 1,992 "successes" must be poisoned too and advised
  discarding all 4,784. Re-running a sample against a clean index proved **3/3 byte-identical** across
  the entire race window — the successes were fine. **PepQuery fails loudly on a bad index rather than
  returning wrong matches.** Over-caution has a cost too: it would have thrown away hours of valid work.
- The user caught both errors. **When a user pushes back on an unproven claim, they are usually right —
  the claim was unproven.**

---

## Pre-flight checklist for any pipeline change

1. **Contract:** what does this step consume/produce? Who downstream reads it? (`architecture.md`)
2. **Reference:** what does `TARSUS_elizabev/` — and the reference's real completed run — actually do?
3. **Missing data:** does every new read raise on absence, or does it default? Remove the defaults.
4. **Resume:** does this still work when upstream steps are skipped via `.done`? (D-051's trap)
5. **Silent no-ops:** any `re.sub`/`.get`/join that does nothing when its key is absent? Pin it.
6. **Test:** does it call the real function? Does it fail against the old code?
7. **Assumption:** name the one thing this rests on. Test it cheaply on real data.
8. **Sentinels:** which `.done` files must be invalidated for the change to take effect? State it.
   *Move* stale outputs aside; do not delete.
9. **Results:** will this change the SAAV counts? If yes, say so — and mark progress.md stale.

---

## Mechanically correct ≠ scientifically right

We spent weeks making the pipeline faithful to the reference. It now is: same spectrum-title
contract, same PepQuery flags, same second-pass search parameters, completes end-to-end. **And the
biology still does not validate.** The dataset is named `AlaGGC` — which should mean Ala
misincorporated at Gly codons, i.e. G→A substitutions — and G→A comes out **8x *depleted*** relative
to the reference's EVpar dataset (0.31% vs 2.58%), while the substitutions that *are* enriched
cluster at ±1/±2/±16 Da, the signature of isotope and oxidation misassignment rather than
mistranslation. See D-053.

**Rules:**
- **Get the expected result before you start optimizing toward it.** Nobody ever wrote down what
  `AlaGGC` should produce. We built, debugged and validated a pipeline for weeks against a target
  that was never stated. Ask for the positive control on day one.
- **A green pipeline is not a correct one.** Every acceptance criterion passed while the headline
  scientific claim remained unsupported.
- **Never tune parameters until the expected signal appears.** That is fitting to a number nobody
  supplied. If the signal is absent, the honest outputs are "the experiment did not work", "the
  method cannot detect it", or "we misunderstood the design" — decide which *with the scientists*.
- **Check the artifact signature.** Substitutions whose Δmass is ≈ ±1 Da (C13), ±2 Da (2×C13),
  ±16 Da (oxidation), or ≈ 0 Da (near-isobaric, e.g. Q→K at +0.036 Da) are chemistry, not biology.
  If those dominate the results, treat the result set as suspect regardless of how clean the code is.

## Still open

- **The validation is a clean NULL, and it is UNDERPOWERED (D-060).** AlaGGC vs its paired control:
  X→A **0.94x, p=0.65**. Same code, same params, same-commit libraries — the comparison is finally
  sound. But it is **one replicate pair**. The panel has **3 replicates x 9 tRNAs** (PRIDE PXD071134).
  **Do not conclude "the strain does not mistranslate." Do not tune parameters until a signal appears.**
  The power is in analysing all replicates and the whole panel as a dose-response.
- **No provenance recording.** `tarsus run` should stamp `git rev-parse HEAD` + a dirty flag into the
  output dir and **refuse to run on a dirty tree**. Direct fix for D-057 (stale artifact) *and* the
  shared-mutable-source hazard. **Highest-value engineering item remaining.**
- **Other projects share TARSUS's mutable source tree.** Pin source per run, or snapshot per run.
- **Config not externalized.** 9 steps hardcode `queue="gsla-cpu"`; `--queue` reaches only the master
  job. `.agents/project.md` promises per-lab overridability; the repo does not deliver it. This is the
  real blocker for the stated cross-lab goal.

## polars `read_ipc` mmaps by default — writing back to the same path destroys the file

**Date:** 2026-07-16 (during D-065)

`pl.read_ipc(path)` **memory-maps** the file. String columns keep pointing into that
mapping. `write_ipc(path)` to the **same path** then truncates the file *while the
mapping is live*, so the write reads freed pages → **SIGBUS/SIGSEGV, and the file is
left at 0 bytes.**

This destroyed `output/trial/07_analyze/subs.ipc` (2,940 rows → 0 bytes), and it is
the real cause of two earlier crashes I misdiagnosed:
- exit 139 during the D-065 relabel loop — I blamed **matplotlib**. It was this.
- `hoMS/11_localized/subs_localized.csv` at 0 bytes — I blamed the same phantom
  matplotlib segfault. It was the `.csv` write that followed the `.ipc` write-back.

It does **not** reproduce on a small synthetic frame (polars materialises those), so a
quick repro will lie to you. It bites on real files.

**The rule for any read-modify-write of an `.ipc`:**

```python
d = pl.read_ipc(p, memory_map=False)   # do not mmap the file we are about to clobber
out = d.with_columns(...)
tmp = p.with_suffix(".ipc.tmp")
out.write_ipc(tmp)                     # write elsewhere...
os.replace(tmp, p)                     # ...then replace atomically
```

`memory_map=False` removes the hazard; the temp+`os.replace` makes the write atomic, so
a crash leaves the **old** file intact instead of a 0-byte stub.

**Transferable lesson.** In-place rewrite of a memory-mapped file is not an edit, it is
a use-after-free with a filename. And when a crash and a truncated file appear together,
suspect *the writer*, not whatever library happened to run next — I blamed matplotlib
twice because it was the noisiest thing in the traceback's neighbourhood, and it was
innocent both times.

## A bigger search library makes you LESS sensitive, not more

**Date:** 2026-07-16

Step 3b mutagenizes **every peptide the first pass identified**. That is the whole search space,
and nobody chooses it explicitly — it falls out of how many peptides you happened to identify.

FragPipe holds FDR by counting **decoys**, and every candidate gets a decoy twin. More
candidates → more decoys scoring well by chance → MSFragger **raises the score threshold** to
keep FDR at 1%. **The same spectrum, same evidence, same parameters, passes in a small search
and fails in a large one.**

Measured (hoMS/GAPDH, identical raw data and parameters):

| | library base peptides | forward candidates | second-pass PSMs |
|---|---|---|---|
| GAPDH-focused (reference) | 79 | 23,280 | **16,341** |
| proteome-wide (ours) | 4,667 | 941,020 | **8,979** |

A **40x larger library gave 1.8x FEWER PSMs**, and that gap propagates untouched: PepQuery
tested 7,113 vs 4,814 spectra → output 233 vs 167. For a long time I read this as "he is more
sensitive" and hunted for a defect in our filtering. **There was no defect.** He was searching a
smaller haystack.

**How to tell which situation you are in:** look at `protein_burden.png`. If one protein carries
almost everything (hoMS: 43 of 44 rows on GAPDH), you are paying a huge FDR penalty to search
thousands of peptides you will report nothing from — restrict the library to the target protein.
If the substitutions are spread across the proteome (E. coli tRNA panel: 84–174 proteins),
proteome-wide is correct.

**Transferable lesson.** In FDR-controlled search, *the size of the question changes the answer*.
Comparing yields between two runs is meaningless unless their search spaces are the same size —
this is the same class of error as D-053 (comparing across FragPipe versions). Before concluding
"they found more than us," check **what each one searched**.

### CORRECTION (2026-07-16): the above lesson's conclusion was refuted — see D-067

The mechanism above (bigger library -> more decoys -> higher FDR threshold -> fewer PSMs) is
**real and measured**: an 80x smaller hoMS library gave **+53% second-pass PSMs** (8,979 ->
13,744).

But I then concluded "so restrict the library to gain sensitivity" and wrote it into the README.
**I tested it. It is false.** The final answer moved **44 -> 45**. The gain dies at PepQuery,
whose confident count is invariant across an 80x library range and two pipelines (165/160/151).

**The real lesson is the one I nearly missed: a mechanism being real does not make it matter.**
I measured a true effect at one stage, extrapolated it to the output, and documented a
recommendation — all before testing whether it survived the next step. The cheap experiment
(one filtered `peptide.tsv`, ~1h on LSF) refuted in an afternoon what I had already written down
as guidance.

**Do not document a causal claim until you have measured it at the stage you care about.**
Intermediate metrics (PSM counts) are not the deliverable (localized substitutions).

---

### 2026-07-27: reverse decoys (`rev_`) leak into `subs.ipc` — the reference's 0 was luck, not a filter

**Symptom:** `subs.ipc` carries rows whose `Protein_right` (and sometimes
`Mapped Proteins_right`) starts with `rev_` — reverse-decoy proteins, 1–8 rows in
7/12 panel runs. Slava's reference `subs.ipc` has 0.

**Root cause — NOT an FDR bug.** Decoys in the *first-pass* `psm.tsv` are normal:
Slava's own first-pass `psm.tsv` has 26 `rev_` rows (0.15%); ours 65/246,816
(0.03%) — our decoy rate is *lower*. The leak is that `step07`'s first/second
join (`on=["base","Charge"]`) has **no decoy filter** — it faithfully mirrors the
reference `analyze_outputs.py`, which also has none. A few decoy first-pass PSMs
collide on `(base, Charge)` with a real variant candidate and drag their `rev_`
protein (and a bogus `first Intensity` → bogus `dpbp` denominator) into the table.
The reference got **0 collisions by luck**; we got 1–8.

**Lesson:** matching the reference's *code* does not mean matching its *output* — a
missing filter can be invisible in the reference because its inputs happened not to
trigger it. When our output has junk the reference lacks, check whether the
reference merely got lucky, then add the principled filter (drop `rev_`-prefixed
protein rows — `rev_` never prefixes a real variant id, so it cannot drop a genuine
detection). Fix staged in the plan file; apply only when no master is live.

### 2026-07-27: I claimed "no E. coli reference" after searching ONE tree — wrong

I told the user the tRNA panel had no Slava reference, having searched only
a colleague's directory (which indeed holds `subs.ipc` for EV controls only). The user
was right — the colleague's tree has the whole counterpart experiment, incl.
`csvs_from_Slava/<tRNA>_subs_qdp_ratios.csv` for every tRNA sample and a full
`EVpar/tarsus_analysis/subs.ipc`.

**Two lessons:**
1. **Verify ABSENCE as hard as presence.** "No reference exists" is a strong
   negative claim — search every collaborator's tree (by sample-name AND raw-file
   signature) before asserting it to a user. I asserted absence from a one-directory search.
2. **A reference in a different method is not a replication reference.** The
   `csvs_from_Slava` tRNA tables are **MaxQuant dependent-peptide** output
   (`DP …`, `dependentPeptides ratio`), not FragPipe/TARSUS. Comparing our TARSUS
   output to them measures TARSUS-vs-MaxQuant **method concordance**, NOT "does my
   code reproduce Slava's TARSUS code." The only like-for-like TARSUS reference on
   E. coli is the reference's `EVpar/tarsus_analysis/subs.ipc` (3,922 rows — the
   figure D-070 already matched). Check the reference's *tool/schema* before
   calling any comparison a "recapitulation."

### 2026-11-04: the published scripts are not the code that produced the paper's tables

**What happened:** while ingesting the Nature paper, the paper's own Supplementary Table 1 contradicted the published `make_peptides.py` + `subs_exclude.csv` that we (and `TARSUS_elizabev/`) replicate: ST1 has 1,161 I/L-origin substitutions the published code cannot generate (rename no-op), and 181 rows of E>Q, D>N, F>M that the published CSV excludes. The published `localize.py` also uses 0.01 Da where the reference copy uses 0.05.

**Why it matters:** "faithful to the reference scripts" and "faithful to the paper" are different targets. D-061/D-064 were reasoned from the scripts; the paper's data agrees with D-064 (I/L origins exist) but not with D-061's claim that F>M is excluded by the reference.

**Correct approach:** when a behavior is in question, check three sources, not one: the scripts, the reference run's artifacts (`second.workflow`, `fragpipe-second-pass.workflow`, `subs.ipc`), and the paper's own tables (`data/paper/tsv/`). Example: D-069 says our MSBooster block "already matches the reference"; that is true of EVpar, but Slava's GAPDH run used `find-best-*-model=true` and its second pass ran `AlphaPept_rt_generic`/`AlphaPept_ms2_generic` (follow-up to D-069, not a rewrite of it).

**Files:** `.context/paper-methods-vs-tarsus.md`, `scripts/fetch_paper_supplements.py`.

### 2026-11-19: D-073 assumed FragPipe carries pass 1's model choices into pass 2; FragPipe 24.0 does not

**What went wrong:** D-073 turned MSBooster find-best on and reasoned that FragPipe writes the chosen models into `fragpipe-second-pass.workflow`, as Slava's FragPipe 22/23 file shows. FragPipe 24.0's generated file keeps `find-best=true` and DIA-NN defaults, so pass 2 re-selected models: two of four runs crashed in MSBooster (ms2pip citation NPE) and Hb ran a different RT model in pass 2.

**Why:** the claim was checked against the reference run's artifact from an older FragPipe, not against what our installed FragPipe writes. A tool-generated file is version-specific behavior.

**Correct approach:** when a decision depends on what a tool writes, read the file our installed version wrote (one trial run is enough), not the reference's copy. Take a value from the tool's own record of what it did (`msbooster_params.txt`) and pin it, rather than relying on the tool to propagate it (D-075).

**Files/commands involved:** `src/tarsus/steps/step03c_second_pass.py`, `output/2026-11-05-d073/*/03a_first_pass/{fragpipe-second-pass.workflow,msbooster_params.txt}`.

### 2026-11-19: launched four runs without `make test-tools`; a deleted PDV JAR killed two at S06 after ~1.5 h

**What went wrong:** the 2026-11-05 runs skipped the tool pre-flight that `docs/rerun_qc_20260723.sh` runs. Commit `a718192` (GitHub restructure) had deleted `tools/PDV-2.1.2/` from git and disk, so GAPDH and Hb died at S06 start.

**Correct approach:** run `make test-tools` (and `make test-pdv-full` when PDV matters) before every `tarsus run` launch. Restoring the JAR: `rtk proxy git cat-file blob 3c86293:tools/PDV-2.1.2/PDV-2.1.2.jar`, check SHA256 against the Makefile's `PDV_SHA256`, and recreate `lib` and `resources` as symlinks to `../PDV-2.2.3/` (the JAR's manifest Class-Path reads `lib/`). `tools/**` is gitignored, so this keeps the tree clean.

### 2026-11-19: three transient failures, none in our code, each killed a multi-hour master

**What happened:** in one day's four runs: an MSBooster 1.4.14 `ConcurrentModificationException` (Hb S03c), and two LSF jobs that exited 255 in 0-1 s with no output and "CPU time used is unknown" (GAPDH S09 on cn653, Hb S05 on cn745). `wait_for_jobs` raises on any failed child, so one bad job in ~2,400 stops the master.

**How each was proven transient, not ours:** MSBooster's 15 `.pin` inputs were byte-identical to Nov 5, when the same step passed, and three other runs passed it the same day. The LSF failures had 708/709 and 1717/1718 siblings succeed, including ones on the same node, and a normal input file; `bhist -l <job>` gives the exit code when `bjobs` has purged it.

**Correct approach:** compare inputs byte-for-byte with a run that passed before touching code. To resume: keep the failure record in `<run>/_failed-<date>-<what>/` (copy the job log; move `master.log` and `provenance.json`), then rerun `tarsus run` with the original args. Steps 5 and 9 skip chunks that already have `psm_rank.txt`, so only the failed chunk reruns. A retry for exit-255-with-no-output jobs in `lsf.py` would remove the manual step (not implemented; Bar's call).

### 2026-11-22: Slava's production Step 9 used `-itol 0.05`; the published script and ours say 0.01

**What happened:** feeding Slava's own Step 7 output into our Steps 8-10 gave identical Step 8 fake spectra, but 38 of 116 PARK7 base scores differed (same spectrum, same peptide, e.g. 26.10 vs 38.09), and Step 11 then missed 1 ST14 peptide and added 3. Rerunning our exact Step 9 command with only `-itol 0.05` reproduced his scores to full precision: PARK7 117/117, GAPDH 167/167. With that, Step 11 matched his results.

**Why it was missed:** `TARSUS_elizabev/query_psm_base.sh` and `step09_query_psm_base.py:113` both pass `-itol 0.01`, so "matches the reference script" was true and still wrong. This is the third place (with `localize.py` 0.05 and the I/L library) where the production runs differ from the published scripts.

**Correct approach:** to find where we diverge from a reference run, feed the reference's own intermediate artifacts into our next step and compare outputs step by step (Step 7 -> 8 -> 10 -> 11). Then test the suspected parameter on two or three spectra before rerunning everything. Reference run directories keep no `parameter.txt`, so exact score reproduction is the only evidence of the settings used.

**Files/commands involved:** `.scratch/slava-steps8-10/` (`run_steps8_10_on_slava.py`, `run_step9_10_itol005.py`, `compare.py`, `itol_test/`), `src/tarsus/steps/step09_query_psm_base.py:113`.

### 2026-11-23: an inherited off-by-two survived because every test checked one ion, and one unit test pinned the bug

**What happened:** Step 7's y-ion range (`n - position + 2`) was ported verbatim from `TARSUS_elizabev/analyze_outputs.py`, whose own docstring says `n - position`. It cost 8% of Step 7 spectra on the D-073 runs (D-078). Liz found it, not us. The validation test's comment expected y4 but asserted only `y6 in ions`; the unit test asserted the buggy output exactly (`["b1".."b4"]` with no y ion, `"y4" not in result`).

**Why it was missed:** "matches the reference" was the acceptance bar, and the tests were written from the code's output rather than from the definition (which ions contain residue p).

**Correct approach:** test index arithmetic with exact, hand-derived lists at the edges (position 0, 1, middle, last), from the definition, not from running the function. When a reference's docstring and code disagree, treat the code as suspect and say so; parity is not correctness.

**Files/commands involved:** `src/tarsus/steps/step07_analyze_outputs.py` (`_compute_expected_ions`), `tests/unit/test_step07_analyze_outputs.py`, `tests/validation/test_step07_analyze.py`.

### 2026-11-24: the publication clean-up deleted a required jar, and nobody tested a fresh clone

**What happened:** `a718192` (GitHub publication) removed `tools/PDV-2.1.2/PDV-2.1.2.jar` from git and added `tools/**` and `.agents/` to `.gitignore`. Every working copy still had the jar on disk, so nothing failed. A fresh clone could not finish `make setup`; it also hit a PepQuery recipe broken since the Makefile's first commit (`cae65bb`) and MSFragger/IonQuant defaults pointing into another user's home (D-080). The same `.agents/` ignore would have kept the partner setup skill out of every clone.

**Why it was missed:** "works here" was tested only in trees whose `tools/` was already populated; an install path is only proven by a clone that has never seen the old files.

**Correct approach:** after any change that deletes tracked files, edits `.gitignore` or touches the Makefile, clone fresh and run `make setup && make test-tools && make test-pdv-full` as one LSF job. Check that a file meant to ship is trackable with `git check-ignore -v <path>` (prints nothing).

**Files/commands involved:** `Makefile`, `.gitignore`, `.scratch/fresh-clone-test/` (jobs 678178, 678573, 681275).

### 2026-11-24: a CLI flag whose help said "all jobs" reached only the master

**What happened:** `tarsus run --queue` set only the master job's queue; every child job went to `gsla-cpu` (D-081). The help text and the plan both said "overridable with --queue", and the guide for partner labs was written on that basis. The reviewer of the guide found it by running the real CLI to Step 1 with bsub intercepted.

**Correct approach:** for every user-facing option, a test asserts it reaches the place its help text names, through the real entry point (the D-076 / D-081 pattern: CLI -> master argv -> `run_pipeline` -> step). Documentation claims about a flag are verified the same way before they are written.

### 2026-11-24: `git show <rev>:<binary> | sha256sum` gave a wrong hash under the RTK hook

**What happened:** checking the restored PDV jar against its pinned sha256, the hash of `git show 3c86293:tools/PDV-2.1.2/PDV-2.1.2.jar` did not match, although the blob was right. The RTK hook rewrites `git show` output.

**Correct approach:** compare binaries with `rtk proxy git cat-file blob <sha> | sha256sum` or `git hash-object <file>`, never through a rewritten command.

### 2026-11-25: page copy written from the developer's side confused the first biologist who read it

**What happened:** Slava (a co-author) could not tell which tests the page meant, read "E. coli and human GAPDH" as one recombinant sample, and could not tell whether 166/233 was a reproduction or an improvement.

**Why:** the copy used project-internal words (golden outputs, reference run, both pipelines, Step 7/11, score nulls) and hid the explanations in tooltips that cover the text on a phone.

**Correct approach:** write each visible line so a biologist understands it without the tooltip; name each dataset fully every time; say plainly whether a number is a reproduction or a gain; keep developer facts (test counts, null counts) off pages for users. `site/index.html`, D-082.

### 2026-12-07: a number on the page outlived the run that produced it

**What happened:** Slava asked for the GAPDH comparison by unique peptides. The page's 233/166 spectrum numbers came from the `d3d43ff` run, whose output had been deleted in a cleanup, and the script that produced last week's peptide numbers lived in a session scratchpad that was cleared before the page edit.

**Why:** the page cited a run without keeping its tables, and the comparison was a one-off script outside the repo.

**Correct approach:** a number shown on the page must be reproducible from the repo: its source run stays on disk (or its tables are kept), and the comparison is a script in `scripts/` (`scripts/compare_with_original.py`, `scripts/compare_with_paper_st14.py`) with default paths for the cited run. When switching what the page cites, cite one run for all numbers of the same kind.

### 2026-12-07: a failed Pages deploy is a GitHub race, and "Re-run failed jobs" makes it worse

**What happened:** after PR #6 merged, `actions/deploy-pages` failed 5 of 6 times: "No artifacts named github-pages" (the artifact existed a minute later), once "Deployment failed, try again later", and once, after `gh run rerun --failed`, "Multiple artifacts named github-pages".

**Why:** open GitHub bug (actions/deploy-pages #451, #458): when upload and deploy run in the same job, the artifact lookup can come back empty right after upload. Re-running only the failed job uploads a second artifact with the same name, which the deploy step rejects.

**Correct approach:** start a fresh run with `gh workflow run pages.yml -R pilpelab/TARSUS --ref master` (as pilpelab), never `gh run rerun --failed`; repeat until it succeeds, then check the live page with `curl` against `site/index.html`. A lasting fix would split `pages.yml` into separate build and deploy jobs (the delay between jobs avoids the race); not done.

### 2026-12-08: follow-up - pages.yml now uploads and deploys in separate jobs

**What changed:** `.github/workflows/pages.yml` has a `build` job (checkout, configure-pages, upload-pages-artifact) and a `deploy` job (`needs: build`, deploy-pages). Starting the second job takes a new runner, which gives GitHub time to list the artifact.

**Correct approach now:** if a deploy still fails, "Re-run failed jobs" (or `gh run rerun --failed`) is safe: it re-runs only `deploy` and reuses the artifact from `build`. The warning in the 2026-12-07 entry applied to the old one-job layout.
