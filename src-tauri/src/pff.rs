use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

pub const HEADER_SIZE: u32 = 20;
pub const HEADER_SIZE_FIELD: [u8; 4] = [0x14, 0x00, 0x00, 0x00];
pub const CONTENT_MARKER: [u8; 4] = [0x24, 0x00, 0x00, 0x00];
pub const FOOTER_SIZE: usize = 12;
pub const FOOTER_MARKER: &[u8; 4] = b"KING";
pub const METADATA_BLOCK_SIZE: usize = 36;
pub const DEAD_SPACE_MARKER: &str = "<DEAD SPACE>";
pub const READ_CHUNK: usize = 4 * 1024 * 1024; // 4 MB

static TEMP_COUNTER: AtomicU64 = AtomicU64::new(0);

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FileEntry {
    pub id: usize,
    pub filename: String,
    pub size: u32,
    pub timestamp: u32,
    pub offset: u32,
    pub metadata_pos: u64,
    pub valid: bool,
    pub flag: u32,
    pub is_dead: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ArchiveStats {
    pub total_size: u64,
    pub dead_space: u64,
    pub active_content_size: u64,
    pub file_count: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub version: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ParseResponse {
    pub path: String,
    pub files: Vec<FileEntry>,
    pub stats: ArchiveStats,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ImportFile {
    pub path: String,
    pub name: String,
}

struct HeaderInfo {
    first4: [u8; 4],
    magic: [u8; 4],
    version: String,
    num_files: u32,
}

#[derive(Clone)]
struct PendingMeta {
    filename: String,
    size: u32,
    timestamp: u32,
    offset: u32,
    flag: u32,
    metadata_pos: u64,
}

fn validate_version(version: &str) -> Result<[u8; 4], String> {
    match version.to_ascii_uppercase().as_str() {
        "PFF3" => Ok(*b"PFF3"),
        "PFF4" => Ok(*b"PFF4"),
        _ => Err("version must be 'PFF3' or 'PFF4'".to_string()),
    }
}

fn unique_suffix() -> String {
    let n = TEMP_COUNTER.fetch_add(1, Ordering::Relaxed);
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    format!("{}_{}_{}", std::process::id(), nanos, n)
}

fn encode_filename_padded(name: &str, allow_truncate: bool) -> Result<[u8; 16], String> {
    let bytes = name.as_bytes();
    if !allow_truncate && bytes.len() > 15 {
        return Err("New name is too long (max 15 UTF-8 bytes).".to_string());
    }
    let mut end = bytes.len().min(15);
    while end > 0 && !name.is_char_boundary(end) {
        end -= 1;
    }
    let mut out = [0u8; 16];
    out[..end].copy_from_slice(&bytes[..end]);
    Ok(out)
}

fn read_header(f: &mut File) -> Result<HeaderInfo, String> {
    f.seek(SeekFrom::Start(0)).map_err(|e| e.to_string())?;
    let mut header = [0u8; HEADER_SIZE as usize];
    f.read_exact(&mut header)
        .map_err(|_| "Invalid or incomplete PFF header.".to_string())?;

    let first4: [u8; 4] = header[0..4].try_into().unwrap();
    let magic: [u8; 4] = header[4..8].try_into().unwrap();
    let num_files = u32::from_le_bytes(header[8..12].try_into().unwrap());
    let content_marker: [u8; 4] = header[12..16].try_into().unwrap();

    if first4 != HEADER_SIZE_FIELD {
        return Err("Invalid header size field.".to_string());
    }
    if &magic != b"PFF3" && &magic != b"PFF4" {
        return Err(format!("Unsupported PFF magic: {:?}", magic));
    }
    if content_marker != CONTENT_MARKER {
        return Err("Invalid content marker.".to_string());
    }

    Ok(HeaderInfo {
        first4,
        magic,
        version: String::from_utf8_lossy(&magic).into_owned(),
        num_files,
    })
}

fn read_footer(f: &mut File) -> Result<[u8; FOOTER_SIZE], String> {
    let total = f.seek(SeekFrom::End(0)).map_err(|e| e.to_string())?;
    if total < FOOTER_SIZE as u64 {
        return Err("Footer not found or incomplete.".to_string());
    }
    f.seek(SeekFrom::End(-(FOOTER_SIZE as i64)))
        .map_err(|e| e.to_string())?;
    let mut footer = [0u8; FOOTER_SIZE];
    f.read_exact(&mut footer)
        .map_err(|_| "Footer not found or incomplete.".to_string())?;
    if &footer[FOOTER_SIZE - 4..] != FOOTER_MARKER {
        return Err("Footer marker 'KING' missing.".to_string());
    }
    Ok(footer)
}

fn bounded_copy(src: &mut File, dst: &mut File, offset: u64, size: u64) -> Result<(), String> {
    if size == 0 {
        return Ok(());
    }
    src.seek(SeekFrom::Start(offset))
        .map_err(|e| e.to_string())?;
    let mut buf = vec![0u8; READ_CHUNK.min(size as usize)];
    let mut remaining = size;
    while remaining > 0 {
        let to_read = (buf.len() as u64).min(remaining) as usize;
        let read = src.read(&mut buf[..to_read]).map_err(|e| e.to_string())?;
        if read == 0 {
            return Err(format!(
                "Unexpected EOF copying offset={}, size={}",
                offset, size
            ));
        }
        dst.write_all(&buf[..read]).map_err(|e| e.to_string())?;
        remaining -= read as u64;
    }
    Ok(())
}

pub fn create_new<P: AsRef<Path>>(path: P, version: &str) -> Result<(), String> {
    let magic = validate_version(version)?;
    let mut f = File::create(path).map_err(|e| e.to_string())?;
    f.write_all(&HEADER_SIZE_FIELD).map_err(|e| e.to_string())?;
    f.write_all(&magic).map_err(|e| e.to_string())?;
    f.write_all(&0u32.to_le_bytes()).map_err(|e| e.to_string())?;
    f.write_all(&CONTENT_MARKER).map_err(|e| e.to_string())?;
    f.write_all(&HEADER_SIZE.to_le_bytes())
        .map_err(|e| e.to_string())?;
    f.write_all(&[0u8; 8]).map_err(|e| e.to_string())?;
    f.write_all(FOOTER_MARKER).map_err(|e| e.to_string())?;
    f.flush().map_err(|e| e.to_string())?;
    Ok(())
}

pub fn parse<P: AsRef<Path>>(path: P) -> Result<(Vec<FileEntry>, ArchiveStats), String> {
    let mut f = File::open(path).map_err(|e| e.to_string())?;
    let total_size = f.seek(SeekFrom::End(0)).map_err(|e| e.to_string())?;

    if total_size < (HEADER_SIZE as usize + FOOTER_SIZE) as u64 {
        return Ok((
            Vec::new(),
            ArchiveStats {
                total_size: 0,
                dead_space: 0,
                active_content_size: 0,
                file_count: 0,
                version: None,
            },
        ));
    }

    let header = read_header(&mut f)?;
    if header.num_files == 0 {
        return Ok((
            Vec::new(),
            ArchiveStats {
                total_size,
                dead_space: 0,
                active_content_size: 0,
                file_count: 0,
                version: Some(header.version),
            },
        ));
    }

    read_footer(&mut f)?;

    let meta_bytes_len = (header.num_files as u64)
        .checked_mul(METADATA_BLOCK_SIZE as u64)
        .ok_or_else(|| "Invalid metadata offset calculation.".to_string())?;
    let metadata_start = total_size
        .checked_sub(FOOTER_SIZE as u64)
        .and_then(|v| v.checked_sub(meta_bytes_len))
        .ok_or_else(|| "Invalid metadata offset calculation.".to_string())?;

    if metadata_start < HEADER_SIZE as u64 {
        return Err("Invalid metadata offset calculation.".to_string());
    }

    f.seek(SeekFrom::Start(metadata_start))
        .map_err(|e| e.to_string())?;

    let mut files = Vec::with_capacity(header.num_files as usize);
    let mut dead_space: u64 = 0;
    let mut active_content_size: u64 = 0;

    for i in 0..header.num_files as usize {
        let meta_pos = metadata_start + (i * METADATA_BLOCK_SIZE) as u64;
        let mut block = [0u8; METADATA_BLOCK_SIZE];
        f.read_exact(&mut block)
            .map_err(|_| "Incomplete metadata block found.".to_string())?;

        let flag = u32::from_le_bytes(block[0..4].try_into().unwrap());
        let offset = u32::from_le_bytes(block[4..8].try_into().unwrap());
        let size = u32::from_le_bytes(block[8..12].try_into().unwrap());
        let timestamp = u32::from_le_bytes(block[12..16].try_into().unwrap());

        let name_slice = &block[16..32];
        let null_pos = name_slice.iter().position(|&b| b == 0).unwrap_or(16);
        let decoded = String::from_utf8_lossy(&name_slice[..null_pos]).into_owned();

        let end = (offset as u64).checked_add(size as u64);
        let valid = offset >= HEADER_SIZE
            && end.map(|e| e >= offset as u64 && e <= metadata_start).unwrap_or(false);
        let is_dead = flag == 1 || decoded == DEAD_SPACE_MARKER;

        if is_dead {
            dead_space = dead_space.saturating_add(size as u64);
        } else if valid {
            active_content_size = active_content_size.saturating_add(size as u64);
        }

        files.push(FileEntry {
            id: i,
            filename: if is_dead {
                DEAD_SPACE_MARKER.to_string()
            } else {
                decoded
            },
            size,
            timestamp,
            offset,
            metadata_pos: meta_pos,
            valid,
            flag,
            is_dead,
        });
    }

    let file_count = files.iter().filter(|e| !e.is_dead).count();
    Ok((
        files,
        ArchiveStats {
            total_size,
            dead_space,
            active_content_size,
            file_count,
            version: Some(header.version),
        },
    ))
}

fn rebuild_archive<P: AsRef<Path>>(
    archive_path: P,
    live_files: &[FileEntry],
    new_files_paths: &[PathBuf],
    target_version: Option<&str>,
) -> Result<(), String> {
    let archive_path = archive_path.as_ref();
    let (header_first4, current_magic, footer_data, src_size) = {
        let mut src = File::open(archive_path).map_err(|e| e.to_string())?;
        let header = read_header(&mut src)?;
        let footer = read_footer(&mut src)?;
        let size = src.seek(SeekFrom::End(0)).map_err(|e| e.to_string())?;
        (header.first4, header.magic, footer, size)
    };

    let mut live_sorted = live_files.to_vec();
    live_sorted.sort_by_key(|f| f.offset);

    let mut last_end: u64 = 0;
    for fmeta in &live_sorted {
        let off = fmeta.offset as u64;
        let sz = fmeta.size as u64;
        let end = off
            .checked_add(sz)
            .ok_or_else(|| format!("Invalid file metadata detected for {}", fmeta.filename))?;
        if sz == 0 || end > src_size {
            return Err(format!(
                "Invalid file metadata detected for {}",
                fmeta.filename
            ));
        }
        if off < last_end {
            return Err("Invalid archive format (overlapping file content)".to_string());
        }
        last_end = end;
    }

    let final_magic = match target_version {
        Some(tv) => validate_version(tv)?,
        None => current_magic,
    };

    let parent = archive_path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    let tmp_path = parent.join(format!("pff_rebuild_{}.pff", unique_suffix()));

    let write_result = (|| -> Result<(), String> {
        let mut src = File::open(archive_path).map_err(|e| e.to_string())?;
        let mut dst = File::create(&tmp_path).map_err(|e| e.to_string())?;

        // Reserve header space
        dst.write_all(&[0u8; HEADER_SIZE as usize])
            .map_err(|e| e.to_string())?;
        let mut content_ptr: u64 = HEADER_SIZE as u64;
        let mut updated: Vec<PendingMeta> = Vec::with_capacity(live_sorted.len() + new_files_paths.len());

        // Copy live files sequentially
        for fmeta in &live_sorted {
            bounded_copy(&mut src, &mut dst, fmeta.offset as u64, fmeta.size as u64)?;
            let offset_u32 =
                u32::try_from(content_ptr).map_err(|_| "Archive exceeds 4 GiB PFF limit.".to_string())?;
            updated.push(PendingMeta {
                filename: fmeta.filename.clone(),
                size: fmeta.size,
                timestamp: fmeta.timestamp,
                offset: offset_u32,
                flag: 0,
                metadata_pos: 0,
            });
            content_ptr += fmeta.size as u64;
        }

        // Append new files
        for new_path in new_files_paths {
            let meta = fs::metadata(new_path).map_err(|e| e.to_string())?;
            let size_u64 = meta.len();
            if size_u64 == 0 {
                continue;
            }
            let size_u32 = u32::try_from(size_u64)
                .map_err(|_| format!("File exceeds 4 GiB PFF limit: {}", new_path.display()))?;
            let offset_u32 =
                u32::try_from(content_ptr).map_err(|_| "Archive exceeds 4 GiB PFF limit.".to_string())?;

            let mut nf = File::open(new_path).map_err(|e| e.to_string())?;
            bounded_copy(&mut nf, &mut dst, 0, size_u64)?;

            let ts = meta
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_secs().min(u32::MAX as u64) as u32)
                .unwrap_or(0);

            let filename = new_path
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_else(|| "file".to_string());

            updated.push(PendingMeta {
                filename,
                size: size_u32,
                timestamp: ts,
                offset: offset_u32,
                flag: 0,
                metadata_pos: 0,
            });
            content_ptr += size_u64;
        }

        let new_offset_mapping =
            u32::try_from(content_ptr).map_err(|_| "Archive exceeds 4 GiB PFF limit.".to_string())?;

        // Write metadata blocks
        for m in &mut updated {
            m.metadata_pos = dst.stream_position().map_err(|e| e.to_string())?;
            let name_bytes = encode_filename_padded(&m.filename, true)?;
            dst.write_all(&m.flag.to_le_bytes())
                .map_err(|e| e.to_string())?;
            dst.write_all(&m.offset.to_le_bytes())
                .map_err(|e| e.to_string())?;
            dst.write_all(&m.size.to_le_bytes())
                .map_err(|e| e.to_string())?;
            dst.write_all(&m.timestamp.to_le_bytes())
                .map_err(|e| e.to_string())?;
            dst.write_all(&name_bytes).map_err(|e| e.to_string())?;
            dst.write_all(&[0u8; 4]).map_err(|e| e.to_string())?;
        }

        // Preserve exact original 12-byte footer
        dst.write_all(&footer_data).map_err(|e| e.to_string())?;

        // Finalize header
        dst.seek(SeekFrom::Start(0)).map_err(|e| e.to_string())?;
        dst.write_all(&header_first4).map_err(|e| e.to_string())?;
        dst.write_all(&final_magic).map_err(|e| e.to_string())?;
        dst.write_all(&(updated.len() as u32).to_le_bytes())
            .map_err(|e| e.to_string())?;
        dst.write_all(&CONTENT_MARKER).map_err(|e| e.to_string())?;
        dst.write_all(&new_offset_mapping.to_le_bytes())
            .map_err(|e| e.to_string())?;
        dst.flush().map_err(|e| e.to_string())?;

        drop(src);
        drop(dst);

        fs::rename(&tmp_path, archive_path).map_err(|e| e.to_string())?;
        Ok(())
    })();

    if write_result.is_err() && tmp_path.exists() {
        let _ = fs::remove_file(&tmp_path);
    }
    write_result
}

pub fn add_files<P: AsRef<Path>>(
    archive_path: P,
    files_to_add: &[ImportFile],
    resolution: &str,
    target_version: Option<&str>,
) -> Result<(), String> {
    if files_to_add.is_empty() {
        return Ok(());
    }

    let (original_files, _) = parse(&archive_path)?;
    let mut live_files: Vec<FileEntry> = original_files
        .into_iter()
        .filter(|f| !f.is_dead && f.valid)
        .collect();

    let new_paths: Vec<PathBuf> = match resolution {
        "overwrite" => {
            let overwrite_names: HashSet<String> = files_to_add
                .iter()
                .filter_map(|f| {
                    Path::new(&f.path)
                        .file_name()
                        .map(|n| n.to_string_lossy().into_owned())
                })
                .collect();
            live_files.retain(|f| !overwrite_names.contains(&f.filename));
            files_to_add.iter().map(|f| PathBuf::from(&f.path)).collect()
        }
        "skip" => {
            let existing: HashSet<String> =
                live_files.iter().map(|f| f.filename.clone()).collect();
            files_to_add
                .iter()
                .filter(|f| {
                    let base = Path::new(&f.path)
                        .file_name()
                        .map(|n| n.to_string_lossy().into_owned())
                        .unwrap_or_default();
                    !existing.contains(&base)
                })
                .map(|f| PathBuf::from(&f.path))
                .collect()
        }
        _ => files_to_add.iter().map(|f| PathBuf::from(&f.path)).collect(),
    };

    rebuild_archive(archive_path, &live_files, &new_paths, target_version)
}

pub fn rename_file<P: AsRef<Path>>(
    archive_path: P,
    metadata_pos: u64,
    new_name: &str,
) -> Result<(), String> {
    let name_bytes = encode_filename_padded(new_name, false)?;
    let mut f = OpenOptions::new()
        .read(true)
        .write(true)
        .open(archive_path)
        .map_err(|e| e.to_string())?;
    let total = f.seek(SeekFrom::End(0)).map_err(|e| e.to_string())?;
    if metadata_pos < HEADER_SIZE as u64
        || metadata_pos.saturating_add(METADATA_BLOCK_SIZE as u64) > total.saturating_sub(FOOTER_SIZE as u64)
    {
        return Err("Invalid metadata position.".to_string());
    }
    f.seek(SeekFrom::Start(metadata_pos + 16))
        .map_err(|e| e.to_string())?;
    f.write_all(&name_bytes).map_err(|e| e.to_string())?;
    f.flush().map_err(|e| e.to_string())?;
    Ok(())
}

pub fn mark_files_dead<P: AsRef<Path>>(
    archive_path: P,
    metadata_positions: &[u64],
) -> Result<(), String> {
    let dead_name = encode_filename_padded(DEAD_SPACE_MARKER, false)?;
    let mut f = OpenOptions::new()
        .read(true)
        .write(true)
        .open(archive_path)
        .map_err(|e| e.to_string())?;
    let total = f.seek(SeekFrom::End(0)).map_err(|e| e.to_string())?;
    for &pos in metadata_positions {
        if pos < HEADER_SIZE as u64
            || pos.saturating_add(METADATA_BLOCK_SIZE as u64) > total.saturating_sub(FOOTER_SIZE as u64)
        {
            return Err("Invalid metadata position.".to_string());
        }
        f.seek(SeekFrom::Start(pos)).map_err(|e| e.to_string())?;
        f.write_all(&1u32.to_le_bytes()).map_err(|e| e.to_string())?;
        f.seek(SeekFrom::Start(pos + 16))
            .map_err(|e| e.to_string())?;
        f.write_all(&dead_name).map_err(|e| e.to_string())?;
    }
    f.flush().map_err(|e| e.to_string())?;
    Ok(())
}

pub fn export_file<P: AsRef<Path>, D: AsRef<Path>>(
    archive_path: P,
    offset: u64,
    size: u64,
    dest_path: D,
) -> Result<(), String> {
    let mut src = File::open(archive_path).map_err(|e| e.to_string())?;
    let mut dst = File::create(dest_path).map_err(|e| e.to_string())?;
    bounded_copy(&mut src, &mut dst, offset, size)?;
    dst.flush().map_err(|e| e.to_string())?;
    Ok(())
}

pub fn change_version<P: AsRef<Path>>(archive_path: P, target_version: &str) -> Result<(), String> {
    let final_magic = validate_version(target_version)?;
    let mut f = OpenOptions::new()
        .read(true)
        .write(true)
        .open(archive_path)
        .map_err(|e| e.to_string())?;
    let _ = read_header(&mut f)?;
    f.seek(SeekFrom::Start(4)).map_err(|e| e.to_string())?;
    f.write_all(&final_magic).map_err(|e| e.to_string())?;
    f.flush().map_err(|e| e.to_string())?;
    Ok(())
}

pub fn optimize<P: AsRef<Path>>(
    archive_path: P,
    target_version: Option<&str>,
) -> Result<(), String> {
    let (original_files, _) = parse(&archive_path)?;
    let live_files: Vec<FileEntry> = original_files
        .iter()
        .filter(|f| !f.is_dead && f.valid)
        .cloned()
        .collect();
    let needs_rebuild = live_files.len() != original_files.len();

    if let Some(tv) = target_version {
        if !needs_rebuild {
            return change_version(archive_path, tv);
        }
    } else if !needs_rebuild {
        return Ok(());
    }

    rebuild_archive(archive_path, &live_files, &[], target_version)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("pff_test_{}_{}", name, unique_suffix()));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn full_round_trip_and_footer_preservation() {
        let dir = temp_dir("roundtrip");
        let arch = dir.join("test.pff");
        let f1 = dir.join("alpha.txt");
        let f2 = dir.join("beta.bin");
        let empty = dir.join("empty.txt");
        let f1_v2 = dir.join("alpha.txt");
        let exp = dir.join("exported.bin");

        fs::write(&f1, b"hello delta force").unwrap();
        fs::write(&f2, [0xDE, 0xAD, 0xBE, 0xEF, 0x42]).unwrap();
        fs::write(&empty, b"").unwrap();

        // 1. Create PFF3 and verify exact empty binary size (20 + 12)
        create_new(&arch, "PFF3").unwrap();
        let raw = fs::read(&arch).unwrap();
        assert_eq!(raw.len(), 32);
        assert_eq!(&raw[4..8], b"PFF3");
        assert_eq!(&raw[28..32], b"KING");

        // 2. Patch non-null footer prefix bytes to simulate real-world PFF variant
        let custom_prefix = [1u8, 2, 3, 4, 5, 6, 7, 8];
        {
            let mut f = OpenOptions::new().read(true).write(true).open(&arch).unwrap();
            f.seek(SeekFrom::End(-12)).unwrap();
            f.write_all(&custom_prefix).unwrap();
        }

        // 3. Add files (empty file should be skipped)
        let imports = vec![
            ImportFile { path: f1.to_string_lossy().into(), name: "alpha.txt".into() },
            ImportFile { path: f2.to_string_lossy().into(), name: "beta.bin".into() },
            ImportFile { path: empty.to_string_lossy().into(), name: "empty.txt".into() },
        ];
        add_files(&arch, &imports, "skip", None).unwrap();
        let (files, stats) = parse(&arch).unwrap();
        assert_eq!(files.len(), 2);
        assert_eq!(stats.version.as_deref(), Some("PFF3"));
        assert_eq!(stats.dead_space, 0);

        // 4. Footer prefix must remain intact
        let bytes = fs::read(&arch).unwrap();
        assert_eq!(&bytes[bytes.len() - 12..bytes.len() - 4], &custom_prefix);
        assert_eq!(&bytes[bytes.len() - 4..], b"KING");

        // 5. Overwrite vs Skip
        fs::write(&f1_v2, b"NEW!").unwrap();
        add_files(
            &arch,
            &[ImportFile { path: f1_v2.to_string_lossy().into(), name: "alpha.txt".into() }],
            "skip",
            None,
        ).unwrap();
        let (files, _) = parse(&arch).unwrap();
        assert_eq!(files.iter().find(|f| f.filename == "alpha.txt").unwrap().size, 17);

        add_files(
            &arch,
            &[ImportFile { path: f1_v2.to_string_lossy().into(), name: "alpha.txt".into() }],
            "overwrite",
            None,
        ).unwrap();
        let (files, _) = parse(&arch).unwrap();
        assert_eq!(files.iter().find(|f| f.filename == "alpha.txt").unwrap().size, 4);

        // 6. Export byte-for-byte check
        let beta = files.iter().find(|f| f.filename == "beta.bin").unwrap();
        export_file(&arch, beta.offset as u64, beta.size as u64, &exp).unwrap();
        assert_eq!(fs::read(&exp).unwrap(), [0xDE, 0xAD, 0xBE, 0xEF, 0x42]);

        // 7. Rename validation & success
        assert!(rename_file(&arch, beta.metadata_pos, "this_name_is_far_too_long.bin").is_err());
        rename_file(&arch, beta.metadata_pos, "gamma.bin").unwrap();
        let (files, _) = parse(&arch).unwrap();
        assert!(files.iter().any(|f| f.filename == "gamma.bin"));

        // 8. Delete -> dead space tracked -> Optimize compacts & converts to PFF4
        let alpha_pos = files.iter().find(|f| f.filename == "alpha.txt").unwrap().metadata_pos;
        mark_files_dead(&arch, &[alpha_pos]).unwrap();
        let (files, stats) = parse(&arch).unwrap();
        assert_eq!(files.len(), 2);
        assert_eq!(stats.file_count, 1);
        assert_eq!(stats.dead_space, 4);

        optimize(&arch, Some("PFF4")).unwrap();
        let (files, stats) = parse(&arch).unwrap();
        assert_eq!(files.len(), 1);
        assert_eq!(stats.dead_space, 0);
        assert_eq!(stats.version.as_deref(), Some("PFF4"));

        // Footer prefix still preserved after optimize + version change
        let bytes = fs::read(&arch).unwrap();
        assert_eq!(&bytes[bytes.len() - 12..bytes.len() - 4], &custom_prefix);

        // 9. In-place version change back to PFF3 (no dead space -> magic-only flip)
        let size_before = bytes.len();
        optimize(&arch, Some("PFF3")).unwrap();
        let (_, stats) = parse(&arch).unwrap();
        assert_eq!(stats.version.as_deref(), Some("PFF3"));
        assert_eq!(fs::read(&arch).unwrap().len(), size_before);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_bad_footer() {
        let dir = temp_dir("badfooter");
        let arch = dir.join("bad.pff");
        let f = dir.join("a.txt");
        fs::write(&f, b"abc").unwrap();

        create_new(&arch, "PFF4").unwrap();
        add_files(
            &arch,
            &[ImportFile { path: f.to_string_lossy().into(), name: "a.txt".into() }],
            "skip",
            None,
        ).unwrap();

        let mut raw = fs::read(&arch).unwrap();
        let len = raw.len();
        raw[len - 1] = b'X';
        fs::write(&arch, &raw).unwrap();

        assert!(parse(&arch).is_err());
        let _ = fs::remove_dir_all(&dir);
    }
}