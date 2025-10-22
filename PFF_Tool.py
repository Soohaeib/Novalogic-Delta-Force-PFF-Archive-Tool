# PFF_Tool.py
from typing import cast, Tuple, Optional
import webview
import os
import shutil
import tempfile
import json
import uuid

# Keep heavy modules imported lazily inside methods to speed startup.


def _make_unique_token() -> str:
    return uuid.uuid4().hex[:10]


def _mkstemp_noext(prefix: str = "pff_", dir: Optional[str] = None) -> Tuple[str, str]:
    """
    Create an exclusive temporary file (fd created and closed) and return a pair:
    (tmp_path, final_path). The tmp_path is the actual file created by mkstemp (may have extension),
    final_path is a deterministic name in the same directory with no extension.
    Caller should write/copy into tmp_path, then call _atomic_finalize_noext(tmp_path, final_path).
    """
    root = dir or tempfile.gettempdir()
    # create an exclusive temp file to avoid race conditions
    fd, tmp_path = tempfile.mkstemp(prefix=prefix, dir=root)
    os.close(fd)
    base = os.path.basename(tmp_path)
    # strip extension from basename to create a no-extension final name
    if "." in base:
        base_noext = base.split(".", 1)[0]
    else:
        base_noext = base
    # ensure final name is unique to avoid collision with existing files
    final_path = os.path.join(root, base_noext)
    if os.path.exists(final_path):
        final_path = os.path.join(root, f"{base_noext}_{_make_unique_token()}")
    return tmp_path, final_path


def _atomic_finalize_noext(tmp_path: str, final_path: str) -> None:
    """
    Atomically move tmp_path to final_path (replace if exists).
    On failure, remove tmp_path (best-effort) and re-raise.
    """
    try:
        os.replace(tmp_path, final_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        raise


class Api:
    """
    Backend API exposed to the JavaScript frontend. Methods are instance
    callables that will be exposed to JS via window.expose(...).
    """

    def __init__(self, window: webview.Window):
        self.window = window
        self.source_path: Optional[str] = None
        self.working_path: Optional[str] = None
        self.save_location: Optional[str] = None
        self.undo_stack: list[str] = []

        # simple mtime-based cache to avoid repeated parse() on UI refreshes
        self._cached_mtime: Optional[float] = None
        self._cached_files = None
        self._cached_stats = None

    def _invalidate_cache(self) -> None:
        self._cached_mtime = None
        self._cached_files = None
        self._cached_stats = None

    def _cleanup(self, *args) -> None:
        """Removes temporary files and resets state. Accepts args to be used as an event handler."""
        if self.working_path and os.path.exists(self.working_path):
            try:
                os.remove(self.working_path)
            except Exception:
                pass
        for path in list(self.undo_stack):
            try:
                if os.path.exists(path):
                    os.remove(path)
            except Exception:
                pass
        self.undo_stack.clear()
        self.working_path = None
        self.source_path = None
        self.save_location = None
        self._invalidate_cache()

    def _create_backup(self) -> None:
        """
        Create a backup copy of the current working file using no-extension temp helpers.
        Appends the final path to undo_stack.
        """
        if not self.working_path:
            return
        # create temp-without-extension in same directory as working copy when possible
        archive_dir = os.path.dirname(self.working_path) or None
        tmp, final = _mkstemp_noext(
            prefix=f"pff_undo_{len(self.undo_stack)}_", dir=archive_dir
        )
        try:
            # copy into tmp path
            shutil.copy2(self.working_path, tmp)
            # finalize atomically to final (no-extension)
            _atomic_finalize_noext(tmp, final)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            raise
        self.undo_stack.append(final)
        # cache for working file remains valid until content changes

    def _get_current_state(self):
        if not self.working_path:
            return {"error": "No working path available."}
        try:
            try:
                mtime = os.path.getmtime(self.working_path)
            except Exception:
                mtime = None

            if (
                mtime is not None
                and self._cached_mtime is not None
                and mtime == self._cached_mtime
                and self._cached_files is not None
                and self._cached_stats is not None
            ):
                return {
                    "path": self.save_location,
                    "files": self._cached_files,
                    "stats": self._cached_stats,
                }

            # lazy import to reduce startup cost
            from res.pff_archive import PFFArchive  # type: ignore

            files, stats = PFFArchive(self.working_path).parse()
            self._cached_mtime = mtime
            self._cached_files = files
            self._cached_stats = stats
            return {"path": self.save_location, "files": files, "stats": stats}
        except Exception as e:
            return {"error": str(e)}

    # ---------- New: version-aware creation ----------
    def new_archive_with_version(self, version: str = "PFF4"):
        result = self.window.create_file_dialog(
            webview.FileDialog.SAVE, file_types=("PFF Archives (*.pff)",)
        )
        if not result:
            return None
        path = result[0]
        try:
            self._cleanup()
            from res.pff_archive import PFFArchive  # lazy import

            PFFArchive.create_new(path, version=version)
            self.source_path = path
            self.save_location = path
            archive_dir = os.path.dirname(path) or None

            # create working copy as no-extension temp (visible)
            tmp, final = _mkstemp_noext(prefix="working_copy_", dir=archive_dir)
            try:
                shutil.copy(path, tmp)
                _atomic_finalize_noext(tmp, final)
            except Exception:
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except Exception:
                    pass
                raise

            self.working_path = final
            self._invalidate_cache()
            return self._get_current_state()
        except Exception as e:
            return {"error": str(e)}

    # Preserve default new_archive for compatibility (defaults to PFF4)
    def new_archive(self):
        return self.new_archive_with_version("PFF4")

    def open_archive(self):
        result = self.window.create_file_dialog(
            webview.FileDialog.OPEN, file_types=("PFF Archives (*.pff)",)
        )
        if not result:
            return None
        path = result[0]
        try:
            self._cleanup()
            self.source_path = path
            self.save_location = path
            archive_dir = os.path.dirname(path) or None

            tmp, final = _mkstemp_noext(prefix="working_copy_", dir=archive_dir)
            try:
                shutil.copy(path, tmp)
                _atomic_finalize_noext(tmp, final)
            except Exception:
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except Exception:
                    pass
                raise

            self.working_path = final
            self._invalidate_cache()
            return self._get_current_state()
        except Exception as e:
            return {"error": str(e)}

    def check_for_duplicates(self, new_files_json):
        if not self.working_path:
            return {"error": "No archive is open."}
        new_files = json.loads(new_files_json)
        new_filenames = {os.path.basename(f["path"]) for f in new_files}
        try:
            from res.pff_archive import PFFArchive  # lazy import

            existing_files, _ = PFFArchive(self.working_path).parse()
            existing_filenames = {
                f["filename"] for f in existing_files if not f["is_dead"]
            }
            duplicates = list(new_filenames.intersection(existing_filenames))
            return {"duplicates": duplicates}
        except Exception as e:
            return {"error": str(e)}

    # ---------- New: version-aware add ----------
    def add_files_with_target_version(
        self, new_files_json, resolution="skip", target_version: Optional[str] = None
    ):
        if not self.working_path:
            return {"error": "No archive is open."}
        new_files = json.loads(new_files_json)
        if not new_files:
            return None
        self._create_backup()
        try:
            from res.pff_archive import PFFArchive  # lazy import

            PFFArchive(self.working_path).add_files(
                new_files, resolution, target_version=target_version
            )
            self._invalidate_cache()
            return self._get_current_state()
        except Exception as e:
            return {"error": str(e)}

    def add_files(self, new_files_json, resolution="skip"):
        # Backwards compatible endpoint without conversion
        return self.add_files_with_target_version(
            new_files_json, resolution, target_version=None
        )

    def save_archive(self):
        if not self.working_path or not self.save_location:
            return self.save_archive_as()
        try:
            shutil.copy2(self.working_path, self.save_location)
            self.source_path = self.save_location
            return {"success": True, "path": self.save_location}
        except Exception as e:
            return {"error": str(e)}

    def save_archive_as(self):
        if not self.working_path:
            return {"error": "No archive is open."}
        result = self.window.create_file_dialog(
            webview.FileDialog.SAVE, file_types=("PFF Archives (*.pff)",)
        )
        if not result:
            return None
        path = result[0]
        try:
            shutil.copy2(self.working_path, path)
            self.save_location = path
            self.source_path = path
            return {"success": True, "path": path}
        except Exception as e:
            return {"error": str(e)}

    # ---------- New: version-aware optimize/convert ----------
    def optimize_archive_to(self, target_version: str):
        if not self.working_path:
            return {"error": "No archive is open."}
        self._create_backup()
        try:
            from res.pff_archive import PFFArchive  # lazy import

            PFFArchive(self.working_path).optimize(target_version=target_version)
            self._invalidate_cache()
            return self._get_current_state()
        except Exception as e:
            return {"error": str(e)}

    def optimize_archive(self):
        if not self.working_path:
            return {"error": "No archive is open."}
        self._create_backup()
        try:
            from res.pff_archive import PFFArchive  # lazy import

            PFFArchive(self.working_path).optimize()
            self._invalidate_cache()
            return self._get_current_state()
        except Exception as e:
            return {"error": str(e)}

    def undo_last_operation(self):
        if not self.undo_stack or not self.working_path:
            return None
        last_backup = self.undo_stack.pop()
        try:
            # restore by atomic move: copy to tmp then replace working_path
            archive_dir = os.path.dirname(self.working_path) or None
            tmp, final = _mkstemp_noext(prefix="restore_", dir=archive_dir)
            try:
                shutil.copy2(last_backup, tmp)
                _atomic_finalize_noext(tmp, final)
                # replace current working file with restored final
                _atomic_finalize_noext(final, self.working_path)
            except Exception:
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except Exception:
                    pass
                raise
            self._invalidate_cache()
            return self._get_current_state()
        except Exception as e:
            if os.path.exists(last_backup):
                self.undo_stack.append(last_backup)
            return {"error": str(e)}

    def delete_files(self, file_metadata_json):
        if not self.working_path:
            return {"error": "No archive is open."}
        self._create_backup()
        files_to_delete = json.loads(file_metadata_json)
        try:
            positions = [f["metadata_pos"] for f in files_to_delete]
            from res.pff_archive import PFFArchive  # lazy import

            PFFArchive(self.working_path).mark_files_dead(positions)
            self._invalidate_cache()
            return self._get_current_state()
        except Exception as e:
            return {"error": str(e)}

    def rename_file(self, metadata_pos, new_name):
        if not self.working_path:
            return {"error": "No archive is open."}
        self._create_backup()
        try:
            from res.pff_archive import PFFArchive  # lazy import

            PFFArchive(self.working_path).rename_file(metadata_pos, new_name)
            self._invalidate_cache()
            return self._get_current_state()
        except Exception as e:
            return {"error": str(e)}

    def export_files(self, file_metadata_json):
        if not self.working_path:
            return {"error": "No archive is open."}
        files_to_export = json.loads(file_metadata_json)
        result = self.window.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return None
        export_dir = result[0]
        try:
            from res.pff_archive import PFFArchive  # lazy import

            archive = PFFArchive(self.working_path)
            for f in files_to_export:
                temp_path = archive.export_file(f["offset"], f["size"])
                # create a no-extension tmp and move the export there then to final
                tmp, final = _mkstemp_noext(prefix="pff_export_", dir=None)
                try:
                    shutil.move(temp_path, tmp)
                    _atomic_finalize_noext(tmp, final)
                    shutil.move(final, os.path.join(export_dir, f["filename"]))
                except Exception:
                    try:
                        if os.path.exists(tmp):
                            os.remove(tmp)
                    except Exception:
                        pass
                    raise
            return {"success": True, "count": len(files_to_export)}
        except Exception as e:
            return {"error": str(e)}

    def show_open_dialog_for_import(self):
        result = self.window.create_file_dialog(
            webview.FileDialog.OPEN, allow_multiple=True
        )
        return (
            [{"path": p, "name": os.path.basename(p)} for p in result] if result else []
        )

    def show_detailed_user_guide(self):
        """Ask the frontend to open the detailed guide (guide HTML moved to index.html)."""
        try:
            self.window.evaluate_js(
                "window.openDetailedGuide && window.openDetailedGuide();"
            )
            return {"success": True}
        except Exception as e:
            return {"error": str(e)}

    def quit(self):
        self._cleanup()
        self.window.destroy()


if __name__ == "__main__":
    window = webview.create_window(
        "PFF Archive Manager",
        "index.html",
        width=800,
        height=600,
        resizable=True,
        min_size=(640, 480),
    )

    assert window is not None, "create_window returned None"
    window = cast(webview.Window, window)

    api = Api(window)

    # Expose Python functions to JavaScript
    window.expose(
        api.new_archive,
        api.new_archive_with_version,
        api.open_archive,
        api.check_for_duplicates,
        api.add_files,
        api.add_files_with_target_version,
        api.save_archive,
        api.save_archive_as,
        api.optimize_archive,
        api.optimize_archive_to,
        api.undo_last_operation,
        api.delete_files,
        api.rename_file,
        api.export_files,
        api.show_open_dialog_for_import,
        api.show_detailed_user_guide,
        api.quit,
    )

    window.events.closing += api._cleanup
    webview.start(debug=False)
