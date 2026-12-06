"""Retain engine-materialized bytes for the private Desktop evidence browser.

No archive/image reader lives here. Run only after every plugin has committed,
before CaseSession removes its temporary workspace.
"""
from contextlib import closing
import json
import os
from pathlib import Path, PurePosixPath
import sqlite3


def relative(value, *, display=False):
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or (not path.parts and not display) or any(p in ("..", ".") or (not display and ":" in p) for p in path.parts):
        raise ValueError("Invalid registered relative path")
    return path


def retain(case, opened):
    destination = case.case_dir / "desktop-evidence"
    destination.mkdir(exist_ok=True)
    index = destination / "index.sqlite3"
    pending = destination / "index.pending.sqlite3"
    pending.unlink(missing_ok=True)
    with closing(sqlite3.connect(pending)) as output, output:
        output.execute("CREATE TABLE entry(input_id TEXT,file_id TEXT,root_key TEXT,display_path TEXT,kind TEXT,size INTEGER,relative_file TEXT,status TEXT,modified TEXT,PRIMARY KEY(input_id,file_id))")
        for item in opened:
            input_id = str(item.input_source_id)
            key = getattr(item, "desktop_key", item.input_role)
            with closing(sqlite3.connect(item.database_path.resolve().as_uri() + "?mode=ro", uri=True)) as evidence:
                columns = {r[1] for r in evidence.execute("PRAGMA table_info(file_entry)")}
                if not {"vfs_path_spec", "access_state", "parent_file_id"} <= columns:
                    continue  # Legacy DJI app inventories keep their existing physical-file route.
                entries = evidence.execute("SELECT hex(file_entry_id),logical_path,entry_type,size_bytes,vfs_path_spec,access_state,hex(parent_file_id) FROM file_entry WHERE input_source_id=? ORDER BY coalesce(json_extract(vfs_path_spec,'$.sequence'),0),file_entry_id", (item.input_source_id.bytes,)).fetchall()
            if not any("work_relative_path" in json.loads(row[4] or "{}") for row in entries):
                continue  # DJI app source_relative_path inventories retain their existing physical-file binding.
            records = []
            directories = set()
            by_id = {row[0]: row for row in entries}
            display_paths = {}
            used_paths = set()

            def display_for(file_id, ancestors=()):
                if file_id in display_paths:
                    return display_paths[file_id]
                if file_id in ancestors:
                    raise ValueError("Inventory has a cyclic parent chain")
                row = by_id[file_id]
                logical = str(relative(row[1], display=True))
                parent = by_id.get(row[6])
                if parent is not None:
                    parent_logical = str(relative(parent[1], display=True))
                    suffix = logical[len(parent_logical)+1:] if logical.startswith(parent_logical+"/") else logical
                    container = display_for(parent[0], (*ancestors,file_id))
                    display = container if logical == "." else "/".join(p for p in (container, suffix) if p)
                else:
                    display = "" if logical == "." else logical
                if logical == ".":
                    display_paths[file_id] = display
                    return display
                base = display
                counter = 1
                while display in used_paths:
                    counter += 1
                    display = base + f" ({counter})"
                used_paths.add(display)
                display_paths[file_id] = display
                return display

            for file_id, logical, kind, size, locator, state, parent in entries:
                spec = json.loads(locator or "{}")
                work = spec.get("work_relative_path")
                try:
                    display = display_for(file_id)
                    if kind.lower() in {"directory", "dir"} and str(relative(logical, display=True)) == ".":
                        continue  # Archive root entries refer to their container, not an extra child.
                except (ValueError, AttributeError):
                    display = "경로 확인 필요/항목 " + str(len(records)+1)
                records.append((file_id.lower(), display, kind.lower(), size, work, state, spec.get("modified_at")))
                directories.update(str(p) for p in PurePosixPath(display).parents if str(p) != ".")
                if kind.lower() in {"directory", "dir"}: directories.add(display)
            used = set()
            moved = {}
            for file_id, display, kind, size, work, state, modified in records:
                if kind not in {"directory", "dir"} and display in directories:
                    display += "/원본_" + PurePosixPath(display).name
                base = display
                counter = 1
                while display in used:
                    counter += 1
                    display = base + f" ({counter})"
                used.add(display)
                cached = None
                status = state or "미확인"
                if kind == "file" and work and state.upper() in {"READY", "READABLE", "SUCCEEDED"}:
                    try:
                        source_root = case.workspace_path / input_id
                        source = source_root.joinpath(*relative(work).parts)
                        if source.is_symlink() or not source.resolve().is_relative_to(source_root.resolve()):
                            raise ValueError("Working file leaves its registered input workspace")
                        if source in moved:
                            cached = moved[source]
                        elif source.is_file() and source.stat().st_size == size:
                            suffix = PurePosixPath(work).suffix
                            suffix = suffix if len(suffix)<=13 and suffix[1:].isalnum() else ""
                            cached = input_id + "/" + file_id + suffix
                            target = destination / cached
                            target.parent.mkdir(exist_ok=True)
                            try:
                                os.link(source, target)
                            except OSError:
                                # Same-volume rename retains the already prepared file without copying bytes.
                                os.replace(source, target)
                            moved[source] = cached
                        else:
                            status = "작업 사본 없음"
                    except (OSError, ValueError) as error:
                        status = str(error)
                if kind == "file" and cached is None and status == "READY":
                    status = "보존된 작업 사본 없음"
                output.execute("INSERT OR REPLACE INTO entry VALUES (?,?,?,?,?,?,?,?,?)", (input_id,file_id,key,key+"/"+display,kind,size,cached,status,modified))
    os.replace(pending, index)
    return index


def main():
    import argparse
    import sys
    from contextlib import redirect_stdout
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text("utf-8-sig"))
    root = Path(config["engineRoot"]).resolve()
    sys.path[:0] = [str(root / "engine/src"), str(root)]
    from cerberus_engine.cases.session import CaseSession
    from cerberus_engine.evidence.intake import restore_input
    from dataclasses import fields
    from types import SimpleNamespace
    import shutil
    from tempfile import TemporaryDirectory
    saved = json.loads((args.case / "desktop-result.json").read_text("utf-8-sig"))
    if (args.case / "desktop-evidence/index.sqlite3").exists():
        return 0
    # Engine restoration appends audit events. Restore isolated inventory copies,
    # so browsing a completed case never changes its original Evidence DBs.
    with TemporaryDirectory(prefix=".desktop-browser-restore-",dir=args.case.parent) as temporary:
        snapshot = Path(temporary) / "case"
        (snapshot / "evidence").mkdir(parents=True)
        shutil.copy2(args.case / "case.json", snapshot / "case.json")
        selected = []
        for source in saved["sources"]:
            database = args.case / "evidence" / (source["inputSourceId"] + ".sqlite3")
            if not database.exists():
                continue
            copied = snapshot / "evidence" / database.name
            shutil.copy2(database,copied)
            for suffix in ("-wal","-shm"):
                sidecar = Path(str(database)+suffix)
                if sidecar.exists(): shutil.copy2(sidecar,Path(str(copied)+suffix))
            with closing(sqlite3.connect(copied)) as evidence:
                members = evidence.execute("SELECT 1 FROM file_entry WHERE json_extract(vfs_path_spec,'$.metadata.archive_format') IS NOT NULL OR json_extract(vfs_path_spec,'$.metadata.backend')='dfvfs' LIMIT 1").fetchone()
            if members is None:
                continue
            selected.append(source)
        if not selected:
            raise ValueError("This saved result has no restorable engine inventories")
        with redirect_stdout(sys.stderr), CaseSession(snapshot) as case:
            case.activate()
            if str(case.case_id) != saved["caseId"]:
                raise ValueError("Saved result belongs to another case")
            opened = []
            for source in selected:
                restored = restore_input(case, source["inputSourceId"])
                opened.append(SimpleNamespace(**{f.name: getattr(restored,f.name) for f in fields(restored)}, desktop_key=source["key"]))
            retain(case, opened)
        destination = args.case / "desktop-evidence"
        if destination.exists():
            raise ValueError("An incomplete browser directory already exists; preserve it for inspection")
        os.replace(snapshot / "desktop-evidence",destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
