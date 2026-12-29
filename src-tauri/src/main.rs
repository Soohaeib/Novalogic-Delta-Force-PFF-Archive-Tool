#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod pff;

use pff::{FileEntry, ImportFile, ParseResponse};
use serde::Serialize;
use std::collections::HashSet;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Manager, RunEvent, State, Window};
use tauri_plugin_dialog::DialogExt;

static WORK_COUNTER: AtomicU64 = AtomicU64::new(0);

#[derive(Default)]
struct InnerState {
    working_path: Option<PathBuf>,
    save_location: Option<PathBuf>,
    undo_stack: Vec<PathBuf>,
}

struct AppState(Mutex<InnerState>);

#[derive(Serialize)]
struct DuplicateResponse {
    duplicates: Vec<String>,
}

#[derive(Serialize)]
struct SaveResponse {
    success: bool,
    path: String,
}

#[derive(Serialize)]
struct ExportResponse {
    success: bool,
    count: usize,
}

fn temp_root() -> Result<PathBuf, String> {
    let dir = env::temp_dir().join("pff_archive_manager");
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    Ok(dir)
}

fn make_temp_path(prefix: &str) -> Result<PathBuf, String> {
    let id = WORK_COUNTER.fetch_add(1, Ordering::Relaxed);
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    Ok(temp_root()?.join(format!("{}_{}_{}_{}.tmp", prefix, std::process::id(), nanos, id)))
}

fn cleanup_inner(inner: &mut InnerState) {
    if let Some(p) = inner.working_path.take() {
        let _ = fs::remove_file(p);
    }
    for p in inner.undo_stack.drain(..) {
        let _ = fs::remove_file(p);
    }
    inner.save_location = None;
}

fn create_backup(inner: &mut InnerState) -> Result<(), String> {
    let Some(work) = inner.working_path.as_ref() else {
        return Err("No archive is open.".to_string());
    };
    let backup = make_temp_path("pff_undo")?;
    fs::copy(work, &backup).map_err(|e| e.to_string())?;
    inner.undo_stack.push(backup);
    Ok(())
}

fn current_state_response(inner: &InnerState) -> Result<ParseResponse, String> {
    let Some(work) = inner.working_path.as_ref() else {
        return Err("No working path available.".to_string());
    };
    let (files, stats) = pff::parse(work)?;
    let path = inner
        .save_location
        .as_ref()
        .map(|p| p.to_string_lossy().into_owned())
        .unwrap_or_else(|| "Untitled.pff".to_string());
    Ok(ParseResponse { path, files, stats })
}

#[tauri::command(async)]
fn new_archive_with_version(
    version: String,
    window: Window,
    state: State<'_, AppState>,
) -> Result<Option<ParseResponse>, String> {
    let picked = window
        .dialog()
        .file()
        .set_parent(&window)
        .add_filter("PFF Archives", &["pff"])
        .set_file_name("Untitled.pff")
        .blocking_save_file();

    let Some(file_path) = picked else {
        return Ok(None);
    };
    let dest = file_path.into_path().map_err(|e| e.to_string())?;
    let work = make_temp_path("pff_work")?;
    pff::create_new(&dest, &version)?;
    fs::copy(&dest, &work).map_err(|e| e.to_string())?;

    let mut inner = state.0.lock().map_err(|_| "State lock poisoned.".to_string())?;
    cleanup_inner(&mut inner);
    inner.working_path = Some(work);
    inner.save_location = Some(dest);
    current_state_response(&inner).map(Some)
}

#[tauri::command(async)]
fn open_archive(
    window: Window,
    state: State<'_, AppState>,
) -> Result<Option<ParseResponse>, String> {
    let picked = window
        .dialog()
        .file()
        .set_parent(&window)
        .add_filter("PFF Archives", &["pff"])
        .blocking_pick_file();

    let Some(file_path) = picked else {
        return Ok(None);
    };
    let source = file_path.into_path().map_err(|e| e.to_string())?;
    let work = make_temp_path("pff_work")?;
    fs::copy(&source, &work).map_err(|e| e.to_string())?;

    // Validate before replacing currently open archive
    if let Err(e) = pff::parse(&work) {
        let _ = fs::remove_file(&work);
        return Err(e);
    }

    let mut inner = state.0.lock().map_err(|_| "State lock poisoned.".to_string())?;
    cleanup_inner(&mut inner);
    inner.working_path = Some(work);
    inner.save_location = Some(source);
    current_state_response(&inner).map(Some)
}

#[tauri::command(async)]
fn show_open_dialog_for_import(window: Window) -> Result<Vec<ImportFile>, String> {
    let picked = window
        .dialog()
        .file()
        .set_parent(&window)
        .blocking_pick_files();

    let Some(files) = picked else {
        return Ok(Vec::new());
    };
    let mut out = Vec::with_capacity(files.len());
    for fp in files {
        let path = fp.into_path().map_err(|e| e.to_string())?;
        let name = path
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        out.push(ImportFile {
            path: path.to_string_lossy().into_owned(),
            name,
        });
    }
    Ok(out)
}

#[tauri::command(async)]
fn check_for_duplicates(
    new_files_json: String,
    state: State<'_, AppState>,
) -> Result<DuplicateResponse, String> {
    let new_files: Vec<ImportFile> =
        serde_json::from_str(&new_files_json).map_err(|e| e.to_string())?;
    let work = {
        let inner = state.0.lock().map_err(|_| "State lock poisoned.".to_string())?;
        inner
            .working_path
            .clone()
            .ok_or_else(|| "No archive is open.".to_string())?
    };

    let (existing, _) = pff::parse(&work)?;
    let existing_names: HashSet<String> = existing
        .into_iter()
        .filter(|f| !f.is_dead)
        .map(|f| f.filename)
        .collect();

    let mut seen = HashSet::new();
    let mut duplicates = Vec::new();
    for nf in new_files {
        let base = Path::new(&nf.path)
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        if existing_names.contains(&base) && seen.insert(base.clone()) {
            duplicates.push(base);
        }
    }
    Ok(DuplicateResponse { duplicates })
}

#[tauri::command(async)]
fn add_files_with_target_version(
    new_files_json: String,
    resolution: String,
    target_version: Option<String>,
    state: State<'_, AppState>,
) -> Result<Option<ParseResponse>, String> {
    let new_files: Vec<ImportFile> =
        serde_json::from_str(&new_files_json).map_err(|e| e.to_string())?;
    if new_files.is_empty() {
        return Ok(None);
    }

    let mut inner = state.0.lock().map_err(|_| "State lock poisoned.".to_string())?;
    create_backup(&mut inner)?;
    let work = inner.working_path.clone().unwrap();
    if let Err(e) = pff::add_files(&work, &new_files, &resolution, target_version.as_deref()) {
        if let Some(backup) = inner.undo_stack.pop() {
            let _ = fs::remove_file(backup);
        }
        return Err(e);
    }
    current_state_response(&inner).map(Some)
}

#[tauri::command(async)]
fn save_archive(
    window: Window,
    state: State<'_, AppState>,
) -> Result<Option<SaveResponse>, String> {
    let (work, save_loc) = {
        let inner = state.0.lock().map_err(|_| "State lock poisoned.".to_string())?;
        let work = inner
            .working_path
            .clone()
            .ok_or_else(|| "No archive is open.".to_string())?;
        (work, inner.save_location.clone())
    };

    let Some(dest) = save_loc else {
        return save_archive_as(window, state);
    };

    fs::copy(&work, &dest).map_err(|e| e.to_string())?;
    Ok(Some(SaveResponse {
        success: true,
        path: dest.to_string_lossy().into_owned(),
    }))
}

#[tauri::command(async)]
fn save_archive_as(
    window: Window,
    state: State<'_, AppState>,
) -> Result<Option<SaveResponse>, String> {
    let work = {
        let inner = state.0.lock().map_err(|_| "State lock poisoned.".to_string())?;
        inner
            .working_path
            .clone()
            .ok_or_else(|| "No archive is open.".to_string())?
    };

    let picked = window
        .dialog()
        .file()
        .set_parent(&window)
        .add_filter("PFF Archives", &["pff"])
        .blocking_save_file();

    let Some(file_path) = picked else {
        return Ok(None);
    };
    let dest = file_path.into_path().map_err(|e| e.to_string())?;
    fs::copy(&work, &dest).map_err(|e| e.to_string())?;

    let mut inner = state.0.lock().map_err(|_| "State lock poisoned.".to_string())?;
    inner.save_location = Some(dest.clone());

    Ok(Some(SaveResponse {
        success: true,
        path: dest.to_string_lossy().into_owned(),
    }))
}

#[tauri::command(async)]
fn optimize_archive_to(
    target_version: Option<String>,
    state: State<'_, AppState>,
) -> Result<ParseResponse, String> {
    let mut inner = state.0.lock().map_err(|_| "State lock poisoned.".to_string())?;
    create_backup(&mut inner)?;
    let work = inner.working_path.clone().unwrap();
    if let Err(e) = pff::optimize(&work, target_version.as_deref()) {
        if let Some(backup) = inner.undo_stack.pop() {
            let _ = fs::remove_file(backup);
        }
        return Err(e);
    }
    current_state_response(&inner)
}

#[tauri::command(async)]
fn undo_last_operation(state: State<'_, AppState>) -> Result<Option<ParseResponse>, String> {
    let mut inner = state.0.lock().map_err(|_| "State lock poisoned.".to_string())?;
    let Some(last_backup) = inner.undo_stack.pop() else {
        return Ok(None);
    };
    let Some(work) = inner.working_path.clone() else {
        inner.undo_stack.push(last_backup);
        return Ok(None);
    };

    if let Err(e) = fs::rename(&last_backup, &work) {
        if last_backup.exists() {
            inner.undo_stack.push(last_backup);
        }
        return Err(e.to_string());
    }
    current_state_response(&inner).map(Some)
}

#[tauri::command(async)]
fn delete_files(
    file_metadata_json: String,
    state: State<'_, AppState>,
) -> Result<ParseResponse, String> {
    let files: Vec<FileEntry> =
        serde_json::from_str(&file_metadata_json).map_err(|e| e.to_string())?;
    let positions: Vec<u64> = files.into_iter().map(|f| f.metadata_pos).collect();

    let mut inner = state.0.lock().map_err(|_| "State lock poisoned.".to_string())?;
    create_backup(&mut inner)?;
    let work = inner.working_path.clone().unwrap();
    if let Err(e) = pff::mark_files_dead(&work, &positions) {
        if let Some(backup) = inner.undo_stack.pop() {
            let _ = fs::remove_file(backup);
        }
        return Err(e);
    }
    current_state_response(&inner)
}

#[tauri::command(async)]
fn rename_file(
    metadata_pos: u64,
    new_name: String,
    state: State<'_, AppState>,
) -> Result<ParseResponse, String> {
    let mut inner = state.0.lock().map_err(|_| "State lock poisoned.".to_string())?;
    create_backup(&mut inner)?;
    let work = inner.working_path.clone().unwrap();
    if let Err(e) = pff::rename_file(&work, metadata_pos, &new_name) {
        if let Some(backup) = inner.undo_stack.pop() {
            let _ = fs::remove_file(backup);
        }
        return Err(e);
    }
    current_state_response(&inner)
}

#[tauri::command(async)]
fn export_files(
    file_metadata_json: String,
    window: Window,
    state: State<'_, AppState>,
) -> Result<Option<ExportResponse>, String> {
    let files: Vec<FileEntry> =
        serde_json::from_str(&file_metadata_json).map_err(|e| e.to_string())?;
    let work = {
        let inner = state.0.lock().map_err(|_| "State lock poisoned.".to_string())?;
        inner
            .working_path
            .clone()
            .ok_or_else(|| "No archive is open.".to_string())?
    };

    let picked = window
        .dialog()
        .file()
        .set_parent(&window)
        .blocking_pick_folder();

    let Some(folder_path) = picked else {
        return Ok(None);
    };
    let export_dir = folder_path.into_path().map_err(|e| e.to_string())?;

    for f in &files {
        // Strip any directory separators to prevent path traversal from crafted archives
        let safe_name = Path::new(&f.filename)
            .file_name()
            .ok_or_else(|| format!("Invalid filename in archive: {}", f.filename))?;
        pff::export_file(&work, f.offset as u64, f.size as u64, export_dir.join(safe_name))?;
    }

    Ok(Some(ExportResponse {
        success: true,
        count: files.len(),
    }))
}

#[tauri::command]
fn quit_app(app: AppHandle, state: State<'_, AppState>) {
    if let Ok(mut inner) = state.0.lock() {
        cleanup_inner(&mut inner);
    }
    app.exit(0);
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(AppState(Mutex::new(InnerState::default())))
        .invoke_handler(tauri::generate_handler![
            new_archive_with_version,
            open_archive,
            show_open_dialog_for_import,
            check_for_duplicates,
            add_files_with_target_version,
            save_archive,
            save_archive_as,
            optimize_archive_to,
            undo_last_operation,
            delete_files,
            rename_file,
            export_files,
            quit_app,
        ])
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app_handle, event| {
            if let RunEvent::Exit = event {
                let state = app_handle.state::<AppState>();
                if let Ok(mut inner) = state.0.lock() {
                    cleanup_inner(&mut inner);
                };
            }
        });
}