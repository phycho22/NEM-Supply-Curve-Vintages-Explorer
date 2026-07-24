# NEM Curve Vintage Explorer

## Start here: open the Windows app

There are only two files you need to know about:

| Your situation | What to double-click |
|---|---|
| **First time on this computer** | `Setup NEM Curve Vintage Explorer.cmd`, then `Launch NEM Curve Vintage Explorer.cmd` |
| **Every time after setup** | `Launch NEM Curve Vintage Explorer.cmd` |

### If the app has already been set up

1. Open the repository folder in File Explorer.
   - On the owner's current computer, it is `D:\nem_curve_explorer_source`.
   - On another computer, it is whichever folder you cloned or extracted.
2. Double-click **`Launch NEM Curve Vintage Explorer.cmd`**.
3. The launcher window opens. That is all—do not open a Python file and do not
   type a command.

If the launcher says the application is not set up, close that message and follow
the first-time instructions below.

### If this is the first time on the computer

1. Make sure **64-bit Python 3.12 or newer** is installed.
   - Download it from [python.org](https://www.python.org/downloads/windows/) if
     necessary.
   - Keep the Python launcher enabled during installation.
2. Get the project folder if it is not already on the computer:
   - On GitHub, click the green **Code** button.
   - Click **Download ZIP**.
   - In File Explorer, right-click the downloaded ZIP and select **Extract All**.
   - Open the extracted folder.
   - Do **not** try to run the application from inside the ZIP.
3. Double-click **`Setup NEM Curve Vintage Explorer.cmd`**.
4. Wait until the setup window says:

   ```text
   Setup is complete.
   ```

5. Press any key when prompted to close the setup window.
6. Double-click **`Launch NEM Curve Vintage Explorer.cmd`**.

Setup is normally required only once. Future launches use only the **Launch** file.

### What to click after the launcher opens

1. Choose the **State / NEM region**.
2. Enter a delivery date as `YYYY-MM-DD`, for example `2026-01-10`.
3. Click **Download / Build Day** and wait for the successful-build message.
   - The first build needs internet access and may take several minutes.
   - Launching the app by itself does not download anything.
4. Select the completed date under **Locally available delivery days**.
5. Click **Open Day**.
6. Select an interval.
7. Click **Open Interval**.

If no dates appear in the local-days list, that means the selected state/date has
not been built yet. It does not mean the launcher is broken.

NEM Curve Vintage Explorer is a local Windows desktop research application for
historical P5 and P30 **regional price-response curves**. The launcher supports the
five NEM regions: NSW1 (New South Wales, including the ACT), QLD1, VIC1, SA1, and
TAS1. For one selected region and fixed delivery interval, it shows the curve
vintages that were eligible at an exact five-minute decision state before delivery.

The application answers this question:

> For a fixed regional delivery target, what P5, P30, and, where supported,
> composite regional price-response curves were publicly available at the selected
> as-of state?

It does not forecast price, replay dispatch, reconstruct unit offers, attribute a
point to a generator, or use realised dispatch. The horizontal axis is a regional
requirement under a demand scenario, not cumulative offered generation. These
curves are not generator bid stacks.

## Evidence boundary

Only official AEMO/NEMWEB archives are production inputs. Raw values are retained
as observed; suspicious values remain queryable and are never repaired from later
runs. SQLite is the authoritative processed store, while immutable ZIP files and a
deterministic manifest retain the source evidence. The checked 12:30 test fixture is
a small, provenance-bearing extract of official rows for offline tests; it is not a
substitute source for `build-day`.

Every selection uses the strict information rule:

```text
source.available_at < selected_as_of < target_datetime
```

All market timestamps use fixed NEM time: AEST (`UTC+10`) throughout the year.
January timestamps are deliberately **not** converted to `Australia/Sydney` daylight
saving time or inferred from the Windows timezone.

For retained P5 monthly sensitivities, exact historical posting time is unavailable.
The application therefore labels sensitivity `LASTCHANGED` as
`LASTCHANGED_PROXY`, emits a timing warning, and cross-checks retained daily P5 base
publication evidence where available. It never presents that proxy as an exact
publication timestamp. Retained P30 sensitivity member filename timestamps are
labelled `ARCHIVE_FILENAME_TIMESTAMP`.

## The three windows

1. **Launcher** — state/NEM-region selection, date entry, `Download / Build Day`,
   successful locally available days for that region, `Open Day`, and
   background-build status. Launching does not rebuild data.
2. **Delivery day** — all 288 five-minute interval endings, including an explicit
   next-midnight final interval, with a plain capability label on every row.
3. **Fixed-target curve** — an integer as-of slider, source times and bases,
   independent P5/P30/composite controls, absolute or relative coordinates, one
   embedded chart, diagnostics, and click-to-inspect point lineage. The target never
   changes while this window is open.

P30 is attached only to an exact native half-hour target. Thus 12:30 may show all
three series, while 12:35 is P5-only with the reason `no native P30 target`.

Region selection is target-specific and explicit. Changing the launcher selection
creates a region-bound service/build session and refreshes the local-day list; it
does not change windows already opened for another region. Build records, source
selection, targets, as-of states, manifests, and curve queries remain scoped to the
selected `region_id`.

The current uncalibrated composite method, `p5_anchor_p30_shape_v1`, is specified
only for NSW1. QLD1, VIC1, SA1, and TAS1 can display their stored native P5 and P30
curves, but the composite remains unavailable with an explicit case-alignment
reason. The application never substitutes NSW data or silently applies the NSW
method to another region.

## Fixed-target axes and base forecasts

The chart defaults to **Axes: Full target history**. Its selected-region,
exact-target envelope spans finite points from distinct referenced P5/P30 vintages
and successful active-method composites. It excludes other regions or targets,
unreferenced vintages, failed composites, non-finite points, and records at or after
target. Absolute and Relative diagnostic bounds are separate; native relative curves
use their own bases and include zero.

This later-vintage frame is display-only: it never enters `CurveBundle`, selection,
fusion, or CLI values. Non-zero spans receive deterministic 5% padding per side;
named unit fallbacks handle zero span. **Current state** fits drawable curves, and
`Reset axes` restores the mode after zoom or pan.
Slider/visibility changes reuse every artist.

**Base forecasts** reports each selected native zero-shock point. Absolute view draws
a thin vertical dashed inelastic-demand reference at base requirement, a horizontal
dotted price guide at base RRP, and a queryable base marker. P5 and P30 are never
averaged. Composite uses P5 rather than a third reference, so Composite-only retains
P5. P30 appears only with P30: early P30-only states show just P30 and non-half-hour
targets show none. A valid P5 base may remain visible when quality prevents fusion.
Relative view uses one zero crosshair while the readout retains both absolute bases.

## Windows prerequisites and installation

- 64-bit Python 3.12 or newer with Tkinter
- Internet access to public NEMWEB archives for a source build
- Enough free space for immutable compressed sources, SQLite, and ZIP working space

Verify Tkinter before installing the project:

```powershell
py -3.12 -m tkinter
```

### What the two command files do

The **Start here** section at the top is all a normal user needs. The details below
explain what happens when those two files are opened.

After cloning or extracting the repository, double-click
`Setup NEM Curve Vintage Explorer.cmd` once. It finds Python 3.12 or newer, creates
the local `.venv`, installs the application, and checks Python, Tkinter, Matplotlib,
and the package import. If setup cannot continue, its window stays open with an
actionable error.

Thereafter, double-click `Launch NEM Curve Vintage Explorer.cmd`. It starts the
Tkinter launcher with `pythonw.exe`, the repository's `config.json`, and no lingering
terminal window. The command files resolve paths from their own location, so they do
not depend on the current working directory. They provide the requested
double-clickable Windows experience without bundling another Python runtime or
adding a packaging dependency.

In the launcher, choose the state/NEM region, enter the required delivery date, and
select `Download / Build Day`. NSW1 also represents ACT because ACT is not a
separate NEM region. Only the chosen region and day's automatically discovered
official source coverage is processed; launching the app itself does not download
or rebuild a day.

To obtain the repository with Git:

```powershell
git clone https://github.com/phycho22/NEM-Supply-Curve-Vintages-Explorer.git D:\nem_curve_explorer_source
```

The manual environment commands below remain useful for development or
troubleshooting.

Create an isolated environment and install the application plus development tools:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

The only runtime package dependency is Matplotlib. Tkinter and SQLite come with the
standard Windows Python distribution.

## Commands

With no subcommand, the module prints help and exits normally:

```powershell
.\.venv\Scripts\python.exe -m nem_curve_explorer
```

Build the checked delivery day from official sources:

```powershell
.\.venv\Scripts\python.exe -m nem_curve_explorer build-day 2026-01-10
```

Select another region explicitly from the CLI when required:

```powershell
.\.venv\Scripts\python.exe -m nem_curve_explorer build-day 2026-01-10 --region QLD1
.\.venv\Scripts\python.exe -m nem_curve_explorer ui --region VIC1
```

Accepted IDs are `NSW1`, `QLD1`, `VIC1`, `SA1`, and `TAS1`. Without `--region`,
the command uses `region_id` from `config.json` (NSW1 in the checked-in config).

Inspect an exact persisted decision state through the same `CurveService` used by
the GUI:

```powershell
.\.venv\Scripts\python.exe -m nem_curve_explorer inspect-curve --target "2026-01-10 12:30" --as-of "2026-01-10 12:00"
.\.venv\Scripts\python.exe -m nem_curve_explorer inspect-curve --target "2026-01-10 12:30" --as-of "2026-01-10 12:29:59" --json
.\.venv\Scripts\python.exe -m nem_curve_explorer inspect-curve --target "2026-01-10 12:35" --as-of "2026-01-10 12:30"
.\.venv\Scripts\python.exe -m nem_curve_explorer inspect-curve --target "2026-01-10 12:30" --as-of "2026-01-10 12:00" --region TAS1
```

Add `--plot` to a text or JSON inspection to open one Matplotlib absolute-view plot.
Open the desktop launcher with:

```powershell
.\.venv\Scripts\python.exe -m nem_curve_explorer ui
```

The installed `nem-curve-explorer` entry point accepts the same arguments. JSON is
also available from `build-day --json` and `inspect-curve --json`.

## Configuration and data locations

[`config.json`](config.json) contains only paths, region/date defaults, official base
locations, and HTTP controls. A relative `data_dir` resolves beside the configuration
file, not beside the process working directory. Database, raw-cache, manifest, and
log paths then resolve beneath `data_dir`. Supply another configuration before the
subcommand:

```powershell
.\.venv\Scripts\python.exe -m nem_curve_explorer --config C:\research\curve-config.json build-day 2026-01-10
$env:NEM_CURVE_EXPLORER_CONFIG = 'C:\research\curve-config.json'
```

The [GitHub repository](https://github.com/phycho22/NEM-Supply-Curve-Vintages-Explorer)
and runtime data share one self-contained tree at `D:\nem_curve_explorer_source`.
Runtime data is kept below `data/`:

| Purpose | Path |
|---|---|
| Repository root | `D:\nem_curve_explorer_source\` |
| Runtime data root | `D:\nem_curve_explorer_source\data\` |
| Immutable source cache | `D:\nem_curve_explorer_source\data\raw\` |
| Human-readable build manifests | `D:\nem_curve_explorer_source\data\manifests\` |
| Authoritative processed SQLite database | `D:\nem_curve_explorer_source\data\processed\nem_curve_explorer.sqlite3` |
| Build/application logs | `D:\nem_curve_explorer_source\data\logs\nem_curve_explorer.log` |

Downloaded archives, manifests, logs, the database, and transient `data/work/`
content are excluded from Git even though source and runtime data now share this one
repository tree. The empty runtime directories retain only their `.gitkeep`
placeholders in Git. Cloning therefore starts without market downloads; users choose
the regions and delivery days to build. Small checked test fixtures remain versioned
under `tests/fixtures/`.

`build-day` discovers the prior-day boundary automatically; it never asks for a
source-file date. It reads the current official catalog even when some files are
cached, downloads only missing archives, verifies every retained ZIP and checksum,
and refuses changed bytes at an existing source identity. Once a successful database
exists, inspection and UI browsing are fully offline. Unit tests are offline. A new
production build normally needs official catalog access; it never falls back to a
mirror or synthetic data.

## Validation

Run formatting, lint, tests, and compilation from the repository root:

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m pytest --cov=nem_curve_explorer --cov-report=term-missing
.\.venv\Scripts\python.exe -m compileall src
```

Real-source tests are marked `integration` and must not download large archives as
part of the default suite. Run them only after explicitly preparing the retained
official source set:

```powershell
.\.venv\Scripts\python.exe -m pytest -m integration
```

Automated Windows startup checks passed for Tkinter and the application with empty
standard error. This verifies startup, not visible interaction; manual inspection is
still pending.

The bounded 2026-01-10 audit expectations and verified official-source results are:

| Metric | Expected | Actual | Difference |
|---|---:|---:|---:|
| NSW1 five-minute targets | 288 | 288 | 0 |
| P5 target-vintage combinations | 3,456 (12 per target) | 3,456 | 0 |
| P30 target-vintage combinations | 2,664 | 2,664 | 0 |
| Compatible native P30 targets | 48 (32–79 vintages each) | 48 (32–79 each) | 0 |
| NSW own-shock scenario points, excluding bases | 29,016 | 29,016 | 0 |
| P5 / P30 own-shock points | 10,368 / 18,648 | 10,368 / 18,648 | 0 / 0 |
| Five-minute as-of states | 18,728 | 18,728 | 0 |
| Half-hour / other-target states | 15,848 / 2,880 | 15,848 / 2,880 | 0 / 0 |
| Missing scenarios, timing rejects, duplicates | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| P5 native curves rejected from fusion | 96 | 96 | 0 |

The 96 retained failures are eight complete runs whose three NSW sensitivities are
zero against non-zero bases. The verified build retained 9 archives/344 members,
streamed 1,990,783 rows, stored 35,136 native points, and produced 560 available
composites, 2 warnings, and 0 source rejects. A cache rebuild reproduced the counts.
Expectations are audit assertions only and never alter source data or selection.

## Clean rebuild without deleting raw sources

Close the UI, open PowerShell in the repository root, back up processed files and
the manifest, then rebuild. These commands never select or move the immutable `raw`
cache:

```powershell
$repoRoot = (Resolve-Path '.').Path
$curveDataRoot = Join-Path $repoRoot 'data'
$backupDir = Join-Path $curveDataRoot ('work\rebuild-backup-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $backupDir | Out-Null
foreach ($name in 'nem_curve_explorer.sqlite3','nem_curve_explorer.sqlite3-wal','nem_curve_explorer.sqlite3-shm') {
    $databaseFile = Join-Path $curveDataRoot "processed\$name"
    if (Test-Path -LiteralPath $databaseFile) { Move-Item $databaseFile $backupDir }
}
$manifestFile = Join-Path $curveDataRoot 'manifests\2026-01-10.manifest.json'
if (Test-Path -LiteralPath $manifestFile) {
    Copy-Item -LiteralPath $manifestFile -Destination $backupDir
}
.\.venv\Scripts\python.exe -m nem_curve_explorer build-day 2026-01-10
```

The retained manifest supplies cached ZIP checksums and is replaced only after a
successful rebuild; its backup remains available for comparison.

## Troubleshooting

- **Build reports insufficient disk space:** free enough space for the exact missing
  compressed-byte count plus the reported working reserve, then rerun. The preflight
  stops before a partial large download.
- **A source returns HTML, is truncated, or changes checksum:** retain the manifest
  and log evidence. Do not rename or edit the response into a ZIP. Retry official
  NEMWEB later.
- **No exact as-of state:** the inspect command accepts only a state persisted for
  that exact target. Open the day window to see slider states or query JSON from a
  known state.
- **Tkinter does not open:** rerun `py -3.12 -m tkinter` and repair/reinstall a Python
  distribution that includes Tcl/Tk.
- **Matplotlib import fails:** activate the project virtual environment and rerun
  `pip install -e ".[dev]"`.
- **A failed day is absent from the launcher:** this is intentional. Only successful
  build records with a valid database and manifest are offered.

See [architecture](docs/architecture.md), [source details](docs/data_sources.md), and
[acceptance traceability](docs/traceability.md) for the auditable design boundary.
