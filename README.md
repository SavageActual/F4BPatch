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

F4BPatch reads and writes `.hkx` files itself, so **you don't need Java or HKXPack**. It only needs your Fallout 4 game folder; see [The built-in .hkx converter](#the-built-in-hkx-converter). HKXPack is still supported as an optional external converter.

## Using the app

**1. Setup**
- **Vanilla behaviours:** point this at `Fallout 4\Data`. The app reads the vanilla graphs straight out of the base-game and DLC `.ba2` archives, with DLC overriding the base game, and caches them. A folder of already-extracted vanilla files also works.
- **Behaviour mods:** add each mod folder, or click **Import MO2 profile…**. The import reads the profile's `modlist.txt`, keeps the mods that are enabled and contain behaviour files, puts them in load order and adds MO2's Overwrite folder. The list runs from lowest priority at the top to highest at the bottom. *Move up/down* and *Enable/disable* change it.
- **Output Meshes folder:** use a mod that loads after all behaviour mods, e.g. `MO2\mods\Behaviour Merge\Meshes`. The MO2 import fills this in for you.
- **Fallout 4 game folder:** this is where the built-in converter finds `Fallout4.exe`. It's filled in automatically when the vanilla source is the game's `Data` folder.
- **HKXPack jar / Java:** optional, only for the HKXPack converter. *Test tools* builds the class layouts from your game and checks HKXPack if it's set.

**2. Options**

| Option | Effect |
|---|---|
| Clash tiebreak | Only for a *true clash* (two mods set one field to two different values; see below): **later mod** · **earlier mod** · **ask me** (pick each winner on the Conflicts tab) · **stop** (write nothing for that graph) |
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
| .hkx converter | **Built-in** (default; reads Fallout4.exe, no Java) or **HKXPack** (external) |
| Cache folder / Clear cache | Where vanilla graphs and class layouts are cached |

**3. Conflicts:** after **Analyse (dry run)** this tab lists every conflict: the graph, the node and field (e.g. `RootSM › Idle › IdleClip.playbackSpeed`), the mods involved and each mod's value. To decide one yourself, select it, pick a winner and click **Set winner**. Your choices are saved and apply under every policy, including *Stop on any conflict*.

**4. Log:** progress, and a summary line for each graph. *Open report* opens the full report.

Settings are saved to `%APPDATA%\f4bpatch\settings.json`. Run the merge again whenever you add, remove or update a behaviour mod.

## Command line

```bat
f4bpatch-cli run --vanilla "C:\Games\Fallout 4\Data" --mo2 "C:\MO2" --profile Default ^
    -o "C:\MO2\mods\Behaviour Merge\Meshes"
f4bpatch-cli run --vanilla VanillaMeshes --mods ModA\Meshes ModB\Meshes -o Out\Meshes ^
    --game "C:\Games\Fallout 4" --policy earlier
f4bpatch-cli merge --base vanilla.hkx --mod A.hkx --patch B.f4bpatch.json -o out.hkx --game ...
f4bpatch-cli extract --base vanilla.hkx --mod MyMod.hkx -o MyMod.f4bpatch.json --game ...
f4bpatch-cli unpack RaiderRootBehavior.hkx --game ...     (.hkx -> .xml; files or whole folders)
f4bpatch-cli pack RaiderRootBehavior.xml --game ...       (.xml -> .hkx)
f4bpatch-cli ba2 --data "C:\Games\Fallout 4\Data" -o VanillaBehaviours
f4bpatch-cli check RaiderRootBehavior.hkx --game ...
```

When `--vanilla` is the game's `Data` folder, `--game` is found automatically.

Shared flags:
- `--policy later|earlier|ask|strict`
- `--resolve "graph::field=Mod"` (repeatable) or `--resolutions file.json`
- `--no-moves`, `--no-reorder`, `--prune`
- `--event-field`, `--var-field`
- `--keep-xml`, `--dry-run`
- `--game DIR`, `--converter native|hkxpack`, `--hkxpack JAR`, `--java`, `--cache DIR`

Mod authors can ship a `.f4bpatch.json` file next to (or instead of) a full graph, named `RaiderRootBehavior.f4bpatch.json` in the same folder. It holds only that mod's changes and no vanilla data.

## The built-in .hkx converter

F4BPatch has its own converter (`f4bpatch/hkx/`), written from scratch in Python with HKXPack as the reference. It reads and writes Fallout 4's Havok packfiles (`hk_2014.1.0-r1`, 64-bit) directly. It's available on its own as `f4bpatch-cli unpack` and `pack`.

- **Container** (`container.py`): the 64-byte header, three sections (`__classnames__`, `__types__`, `__data__`), and the local, global and virtual fix-up tables that mark every pointer, string, array and object.
- **Class layouts** (`reflect.py`):
  - **Source.** Havok needs to know every class's fields to read an object. That data isn't in the `.hkx` files, and HKXPack keeps its own copy out of its repository. Fallout 4 itself carries it: `Fallout4.exe` (and `CreationKit.exe`) hold Havok's reflection tables (field name, type, subtype, flags, offset) as plain data. F4BPatch scans **your own executable** for them, then assembles full class layouts using a small recipe (`recipe.json`).
  - **The recipe.** It records each class's base class and a SHA-1 fingerprint of its own field table. **No Havok or Bethesda data is in this repository.** Layouts are rebuilt from your game in under a second and cached.
  - **Enum names.** Havok's enum value names are recovered the same way, so XML written by HKXPack (which uses names like `MODE_LOOPING`) packs too.
- **Coverage.** The recipe covers all 83 classes and 35 structs used by vanilla behaviour, character and project graphs: every `hkb…` class plus Bethesda's `BS…`/`BGS…` classes. It was worked out by matching the executable's tables against all 580 vanilla graphs. Each match was checked against object sizes, pointer positions, array headers and field values in every instance.
- **Reader and writer** (`binary.py`): objects come out in the same model the XML reader gives, so merging works the same either way. When the writer emits an object it starts from that object's original bytes, so any runtime or unknown bytes survive. It reproduces Havok's own object order, data-block layout, string alignment and fix-up order exactly.

**Verified on real game data:** all 580 vanilla graphs from `Fallout4 - Animations.ba2` come back **byte for byte identical** through each of these routes:
- `.hkx` → model → `.hkx`
- the same with no original bytes used
- `.hkx` → XML → `.hkx`
- `.hkx` → merge model → `.hkx` (keys, symbols and rebuilt tables)

Layouts from `Fallout4.exe` and `CreationKit.exe` are identical.

If a mod uses a Havok class that never appears in vanilla, the built-in converter can't read that file. It says so, and falls back to HKXPack if one is configured.

## How the merge works

1. **Parse** `.hkx` files with the built-in converter (or packfile XML from HKXPack) into a generic object model. Character and project files work too.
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
5. **Combine everything, field by field.** Each change is applied at the smallest level it touches:
   - **Lists** (states, transitions, children, modifiers, triggers, bindings, …): every mod's additions are kept. Later mods' additions go after earlier mods' at the same spot, and removals only take out what that mod removed.
   - **Structs** (a transition, an event, a binding, an interval): each field separately. One mod changing a transition's priority and another its condition both apply.
   - **Flags**: bit by bit, so two mods setting different flags on one transition combine.
   - **Number arrays** (e.g. bone weights): element by element.
   - **Events and variables**: added names are unioned, and changed records merge field by field.
   - Two mods making the *same* change isn't a conflict.

   A **true clash** happens only when two mods set the very same leaf value (one field, one array element or one bit) to different values. One slot can't hold both, so the tiebreak option or your per-clash choice decides, and the report lists every clash. Load order matters for nothing else.
6. **Rebuild:**
   - Where new states share a `stateId`, the later one is renumbered and every transition that targets it (including from parent state machines) is updated.
   - New events and variables are appended after the vanilla ones, so vanilla indices never move. All tables are rebuilt.
   - Objects nothing references are dropped, and everything is renumbered and written out.

## Testing status

`python -m pytest tests` runs 20 tests. Set `F4B_GAME` to your Fallout 4 folder to include the two tests that use real game data; without it they're skipped, as on GitHub.
- **Merge engine (synthetic graphs):**
  - two mods adding events, variables, states, transitions and bindings, with colliding state IDs
  - every conflict policy, and manual resolutions
  - removals, re-ordering and moved nodes
  - pruning
  - two mods creating the same new object
  - patch files giving the same output as full files
- **Sources and command line:** reading BA2 archives, MO2 import, the command line.
- **Built-in converter:**
  - a format round trip with hand-made layouts (runs anywhere)
  - **every vanilla graph round-tripped from your game**
  - **a merge of two mods built from the real `RaiderRootBehavior.hkx`**: both add an event and a state using the same new state ID, one adds a variable plus a binding, and both add a transition to a state that had none. Everything is merged, re-numbered and re-indexed correctly.
- **App and build:** the app was driven end to end on real game data (vanilla read from the archive, layouts from `Fallout4.exe`). A frozen build was checked against a real graph.

**Still to check in game:** the merged files are structurally exact, but nobody has loaded them in-game yet. Merge your real mods, then test each mod's animations in game.

**Out of scope:**
- **Creation Kit data in plugins** (animation subgraphs, `AnimTextData`): that is plugin (.esp/.esm) data, so it needs a plugin-level patch (e.g. xEdit), not a graph merge.
- **TagXML:** the XML reader uses packfile XML (built-in and HKXPack). TagXML from other converters isn't read; use `.hkx` instead.
- **Classes never used in vanilla:** a mod using one of these needs HKXPack as a fallback, or an extended recipe.

## Code map

| File | Purpose |
|---|---|
| `f4bpatch/packfile.py` | Packfile XML ⇄ object model |
| `f4bpatch/symbolic.py` | Stable keys, tables, index/state symbols, renumbering, rebuild |
| `f4bpatch/merge.py` | Diff, move reconciliation, re-order, policies, resolutions, pruning |
| `f4bpatch/hkx/container.py` | Havok packfile container: header, sections, fix-ups |
| `f4bpatch/hkx/reflect.py`, `recipe.json` | Class layouts and enum names rebuilt from your Fallout4.exe |
| `f4bpatch/hkx/binary.py` | Native `.hkx` reader/writer |
| `f4bpatch/driver.py` | Converters (built-in / HKXPack), vanilla lookup, planning, batch run, reports |
| `f4bpatch/ba2.py` | Fallout 4 GNRL BA2 reader (archive versions 1/7/8) |
| `f4bpatch/mo2.py` | Mod Organizer 2 instance/profile import |
| `f4bpatch/options.py` | Options and saved settings |
| `f4bpatch/gui.py` | Desktop UI (tkinter) |
| `f4bpatch/cli.py` | Command line |
| `app_gui.py`, `app_cli.py`, `build.bat`, `.github/workflows/build.yml` | .exe packaging |
| `tests/` | Fixtures and tests |
