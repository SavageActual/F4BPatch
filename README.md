# F4BPatch: Fallout 4 Behaviour Merger

Fallout 4 keeps its animation logic in Havok behaviour graphs (`Meshes\Actors\...\Behaviors\*.hkx`, format `hk_2014.1.0-r1`). Every behaviour mod ships a complete copy of each graph it changes, so when two mods edit the same graph, the one that loads last wipes out the other. F4BPatch compares each mod's copy against vanilla and writes one graph that contains every mod's changes. Skyrim has Nemesis and Pandora for this job.

## Getting the program

| File | What it is |
|---|---|
| `F4BPatch.exe` | The desktop app |
| `f4bpatch-cli.exe` | The same engine on the command line, for scripts and MO2 executables |

Build both on Windows in one of two ways:

- **Locally:** install Python 3.9+ from python.org (tick *Add python.exe to PATH*), then double-click **`build.bat`**. It runs the tests and puts both .exe files in `dist\`.
- **GitHub:** push this folder to a GitHub repository. The workflow in `.github/workflows/build.yml` builds the .exe files on GitHub's Windows machines. Download them from the run's **Artifacts** (*F4BPatch-windows*).

You also need **Java 8+** and **HKXPack** (`hkxpack-cli.jar`). HKXPack converts `.hkx` to `.xml` and back. F4BPatch calls it for you.

## Using the app

**1. Setup**
- **Vanilla behaviours:** point this at `Fallout 4\Data`. The app reads the vanilla graphs straight out of the base-game and DLC `.ba2` archives, with DLC overriding the base game, and caches them. A folder of already-extracted vanilla files also works.
- **Behaviour mods:** add each mod folder, or click **Import MO2 profile…**. The import reads the profile's `modlist.txt`, keeps the mods that are enabled and contain behaviour files, puts them in load order and adds MO2's Overwrite folder. The list runs from lowest priority at the top to highest at the bottom. *Move up/down* and *Enable/disable* change it.
- **Output Meshes folder:** use a mod that loads after all behaviour mods, e.g. `MO2\mods\Behaviour Merge\Meshes`. The MO2 import fills this in for you.
- **Tools:** the HKXPack jar and Java. *Test tools* checks both.

**2. Options**

| Option | Effect |
|---|---|
| Conflict policy | **Later mod wins** (load order) · **Earlier mod wins** · **Ask me**: analyses first, then you pick each winner on the Conflicts tab · **Stop on any conflict**: writes nothing for a graph that has an unresolved conflict |
| Only merge graphs touched by 2+ mods | Untick to rewrite single-mod graphs as well |
| Detect nodes a mod moved | A node one mod moves to a new parent still gets other mods' edits |
| Apply list re-ordering | Keeps a mod's new order for states, children or modifiers, without losing other mods' additions |
| Remove events/variables a mod deleted | Removes them only when nothing in the merged graph still uses them |
| Write as .hkx / .xml | Game-ready `.hkx`, or `.xml` for inspection |
| Write report files | Writes `f4bpatch_report.txt` and `.json` to the output folder |
| Export each mod's changes as patch files | Writes small `.f4bpatch.json` files under `_patches\` |
| Keep merged .xml | Keeps the `.xml` next to every `.hkx`, for debugging |
| Extra event/variable-index fields | Field names to treat as indices on top of the automatic detection |
| Archive filter | Which `.hkx` files inside the BA2s count as behaviour graphs |
| Cache folder / Clear cache | Where unpacked vanilla and XML files are kept |

**3. Conflicts:** after **Analyse (dry run)** this tab lists every conflict: the graph, the node and field (e.g. `RootSM › Idle › IdleClip.playbackSpeed`), the mods involved and each mod's value. To decide one yourself, select it, pick a winner and click **Set winner**. Your choices are saved and apply under every policy, including *Stop on any conflict*.

**4. Log:** progress, and a summary line for each graph. *Open report* opens the full report.

Settings are saved to `%APPDATA%\f4bpatch\settings.json`. Run the merge again whenever you add, remove or update a behaviour mod.

## Command line

```bat
f4bpatch-cli run --vanilla "C:\Games\Fallout 4\Data" --mo2 "C:\MO2" --profile Default ^
    -o "C:\MO2\mods\Behaviour Merge\Meshes" --hkxpack C:\Tools\hkxpack-cli.jar
f4bpatch-cli run --vanilla VanillaMeshes --mods ModA\Meshes ModB\Meshes -o Out\Meshes --policy earlier
f4bpatch-cli merge --base vanilla.hkx --mod A.hkx --patch B.f4bpatch.json -o out.hkx --hkxpack ...
f4bpatch-cli extract --base vanilla.xml --mod MyMod.xml -o MyMod.f4bpatch.json
f4bpatch-cli ba2 --data "C:\Games\Fallout 4\Data" -o VanillaBehaviours
f4bpatch-cli check RaiderRootBehavior.hkx --hkxpack ...
```

Shared flags:
- `--policy later|earlier|ask|strict`
- `--resolve "graph::field=Mod"` (repeatable) or `--resolutions file.json`
- `--no-moves`, `--no-reorder`, `--prune`
- `--event-field`, `--var-field`
- `--keep-xml`, `--dry-run`

Mod authors can ship a `.f4bpatch.json` file next to (or instead of) a full graph, named `RaiderRootBehavior.f4bpatch.json` in the same folder. It holds only that mod's changes and no vanilla data.

## How the merge works

1. **Parse** HKXPack's packfile XML into a generic object model. It doesn't need a class schema, so character and project files work too.
2. **Remove the numbering that breaks merges.**
   - Object IDs (renumbered on every repack) become stable keys built from names, e.g. `ROOT>…>hkbStateMachine:RootSM>hkbStateMachineStateInfo:Idle`.
   - Event, variable and character-property indices become names (`@@event:dodge`). These index fields are recognised automatically: `eventId`, `*EventId`, `*EventIndex`, `*VariableIndex`, `syncVariableIndex`, every `hkbEventProperty` (any struct with `id` + `payload`), and `variableIndex` in bindings (resolved by `bindingType`). You can add more names in the options.
   - State-ID references (`toStateId`, `startStateId`, the nested ids) become references to the state object itself.
   - The parallel event and variable tables, including the quad and variant value pools, become named records.
3. **Reconcile moves:** a named node whose vanilla position is gone, and which appears exactly once somewhere new, is treated as moved. It goes back under its vanilla key, so other mods' edits still reach it.
4. **Diff each mod against vanilla:**
   - new objects
   - changed fields
   - element-wise list changes (insert after an anchor / remove / modify / re-order). Transitions are matched by *event + target state*, bindings by `memberPath`, and notify events by `id`.
   - added, changed or deleted events and variables
5. **Merge in load order:**
   - All mods' additions are kept, and later mods' additions go after earlier mods' at the same spot.
   - Removals only take out what that mod removed.
   - When two mods set the same field to different values, the conflict policy or your choice decides, and the conflict is reported.
6. **Rebuild:**
   - Where new states share a `stateId`, the later one is renumbered and every transition that targets it (including from parent state machines) is updated.
   - New events and variables are appended after the vanilla ones, so vanilla indices never move. All tables are rebuilt.
   - Objects nothing references are dropped, and everything is renumbered and written out.

## Testing status

- **Automated tests:** 16 tests (`python -m pytest tests`) cover:
  - a lossless round trip
  - two mods adding events, variables, states, transitions, wildcard transitions and bindings, with colliding state IDs
  - every conflict policy and manual resolutions
  - removals, re-ordering and moved nodes
  - pruning
  - patch files giving the same output as full files
  - reading the vanilla graphs from BA2 archives, with DLC overriding the base game and the cache
  - MO2 profile import
  - the command line
- **App and build:** the app was driven end to end on a virtual display, and a PyInstaller build of both programs ran.

**Not yet verified:** all test graphs are synthetic. Before relying on it, check it against your real files:
1. Run `f4bpatch-cli check` on a few vanilla graphs; it should report no warnings.
2. Merge vanilla with itself; the game should behave exactly as vanilla.
3. Merge two real behaviour mods and test each one's animations in game.

**Out of scope:**
- **Creation Kit data in plugins** (animation subgraphs, `AnimTextData`): that is plugin (.esp/.esm) data, so it needs a plugin-level patch (e.g. xEdit), not a graph merge.
- **TagXML:** the reader uses HKXPack's packfile XML. TagXML from other converters isn't read.

## Code map

| File | Purpose |
|---|---|
| `f4bpatch/packfile.py` | Packfile XML ⇄ object model |
| `f4bpatch/symbolic.py` | Stable keys, tables, index/state symbols, renumbering, rebuild |
| `f4bpatch/merge.py` | Diff, move reconciliation, re-order, policies, resolutions, pruning |
| `f4bpatch/driver.py` | HKXPack calls and cache, vanilla lookup, planning, batch run, reports |
| `f4bpatch/ba2.py` | Fallout 4 GNRL BA2 reader (archive versions 1/7/8) |
| `f4bpatch/mo2.py` | Mod Organizer 2 instance/profile import |
| `f4bpatch/options.py` | Options and saved settings |
| `f4bpatch/gui.py` | Desktop UI (tkinter) |
| `f4bpatch/cli.py` | Command line |
| `app_gui.py`, `app_cli.py`, `build.bat`, `.github/workflows/build.yml` | .exe packaging |
| `tests/` | Fixtures and tests |
