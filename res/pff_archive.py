# res/pff_archive.py
import os
import struct
import tempfile
import shutil
from typing import List, Dict, Any, Optional, Tuple


class PFFArchive:
    """PFF v3/v4 archive with block-level, bounded I/O compaction."""

    SUPPORTED_MAGICS = (b"PFF3", b"PFF4")

    CONTENT_MARKER = b"\x24\x00\x00\x00"
    FOOTER_MARKER = b"KING"  # only requirement: last 4 bytes

    METADATA_FORMAT = "<I I I I 16s 4x"
    METADATA_BLOCK_SIZE = struct.calcsize(METADATA_FORMAT)  # 36 bytes

    HEADER_SIZE = 20
    HEADER_SIZE_FIELD = struct.pack("<I", HEADER_SIZE)

    FOOTER_SIZE = 12  # preserve as-is; only last 4 must be "KING"
    DEAD_SPACE_MARKER = "<DEAD SPACE>"
    READ_CHUNK = 4 * 1024 * 1024

    def __init__(self, path: str):
        if not os.path.exists(path):
            raise FileNotFoundError(f"Archive not found at {path}")
        self.path = path
        self._magic: Optional[bytes] = None

    @staticmethod
    def create_new(path: str, version: str = "PFF4"):
        """Create an empty archive of the given version, with a canonical footer."""
        version = version.upper()
        if version not in ("PFF3", "PFF4"):
            raise ValueError("version must be 'PFF3' or 'PFF4'")
        magic = version.encode("ascii")
        with open(path, "wb") as f:
            # Header
            f.write(PFFArchive.HEADER_SIZE_FIELD)  # 0x14
            f.write(magic)  # "PFF3"/"PFF4"
            f.write(struct.pack("<I", 0))  # num_files
            f.write(PFFArchive.CONTENT_MARKER)  # 0x24 00 00 00
            f.write(struct.pack("<I", PFFArchive.HEADER_SIZE))  # offset_mapping
            # Footer: write a canonical 12-byte footer (8 arbitrary bytes + "KING")
            f.write(b"\x00" * 8)
            f.write(PFFArchive.FOOTER_MARKER)

    def _read_header(self, f) -> Dict[str, Any]:
        f.seek(0)
        header_bytes = f.read(self.HEADER_SIZE)
        if len(header_bytes) < self.HEADER_SIZE:
            raise ValueError("Invalid or incomplete PFF header.")

        first4 = header_bytes[0:4]
        magic = header_bytes[4:8]
        num_files = struct.unpack_from("<I", header_bytes, 8)[0]
        content_marker = header_bytes[12:16]
        offset_mapping = struct.unpack_from("<I", header_bytes, 16)[0]

        if first4 != self.HEADER_SIZE_FIELD:
            raise ValueError("Invalid header size field.")
        if magic not in self.SUPPORTED_MAGICS:
            raise ValueError(f"Unsupported PFF magic: {magic!r}")
        if content_marker != self.CONTENT_MARKER:
            raise ValueError("Invalid content marker.")

        self._magic = magic
        return {
            "first4": first4,
            "magic": magic,
            "version": magic.decode("ascii"),
            "num_files": num_files,
            "content_marker": content_marker,
            "offset_mapping": offset_mapping,
        }

    def _read_footer(self, f) -> bytes:
        """
        Read and return the 12-byte footer exactly as-is.
        Validate only that the last 4 bytes are 'KING'.
        """
        f.seek(-self.FOOTER_SIZE, os.SEEK_END)
        footer = f.read(self.FOOTER_SIZE)
        if len(footer) != self.FOOTER_SIZE:
            raise ValueError("Footer not found or incomplete.")
        if footer[-4:] != self.FOOTER_MARKER:
            raise ValueError("Footer marker 'KING' missing.")
        return footer

    def parse(self) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        files: List[Dict[str, Any]] = []
        dead_space_size = 0
        active_content_size = 0

        with open(self.path, "rb") as f:
            f.seek(0, os.SEEK_END)
            archive_total_size = f.tell()
            if archive_total_size < self.HEADER_SIZE + self.FOOTER_SIZE:
                return [], {
                    "total_size": 0,
                    "dead_space": 0,
                    "active_content_size": 0,
                    "file_count": 0,
                }

            header = self._read_header(f)
            num_files = header["num_files"]
            if num_files == 0:
                stats = {
                    "total_size": archive_total_size,
                    "dead_space": 0,
                    "active_content_size": 0,
                    "file_count": 0,
                    "version": header["version"],
                }
                return [], stats

            self._read_footer(f)
            metadata_start_offset = (
                archive_total_size
                - self.FOOTER_SIZE
                - (self.METADATA_BLOCK_SIZE * num_files)
            )
            if metadata_start_offset < self.HEADER_SIZE:
                raise ValueError("Invalid metadata offset calculation.")

            f.seek(metadata_start_offset)
            for i in range(num_files):
                meta_pos = f.tell()
                block = f.read(self.METADATA_BLOCK_SIZE)
                if len(block) < self.METADATA_BLOCK_SIZE:
                    raise ValueError("Incomplete metadata block found.")

                flag, offset, size, ts, name_bytes = struct.unpack(
                    self.METADATA_FORMAT, block
                )
                filename = name_bytes.split(b"\x00", 1)[0].decode("utf-8", "ignore")

                end = offset + size
                valid = (
                    size >= 0
                    and offset >= self.HEADER_SIZE
                    and end >= offset
                    and end <= metadata_start_offset
                )
                is_dead = (flag == 1) or (filename == self.DEAD_SPACE_MARKER)

                file_info = {
                    "id": i,
                    "filename": self.DEAD_SPACE_MARKER if is_dead else filename,
                    "size": size,
                    "timestamp": ts,
                    "offset": offset,
                    "metadata_pos": meta_pos,
                    "valid": valid,
                    "flag": flag,
                    "is_dead": is_dead,
                }
                files.append(file_info)

                if is_dead:
                    dead_space_size += max(size, 0)
                elif valid:
                    active_content_size += size

        stats = {
            "total_size": archive_total_size,
            "dead_space": dead_space_size,
            "active_content_size": active_content_size,
            "file_count": len([f for f in files if not f.get("is_dead")]),
            "version": (self._magic or b"").decode("ascii") if self._magic else None,
        }
        return files, stats

    def _bounded_copy(self, src_f, dst_f, offset: int, size: int):
        if size <= 0:
            return
        src_f.seek(offset, os.SEEK_SET)
        remaining = size
        while remaining > 0:
            to_read = min(self.READ_CHUNK, remaining)
            buf = src_f.read(to_read)
            if not buf:
                raise IOError(f"Unexpected EOF copying offset={offset}, size={size}")
            dst_f.write(buf)
            remaining -= len(buf)

    def _rebuild_archive(
        self,
        live_files: List[Dict[str, Any]],
        new_files_paths: Optional[List[str]] = None,
        target_version: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        new_files_paths = new_files_paths or []

        with open(self.path, "rb") as src:
            header_first4 = src.read(4)
            footer_data = self._read_footer(src)  # preserve full 12 bytes
            src_size = os.path.getsize(self.path)

        live_sorted = sorted(live_files, key=lambda f: f["offset"])
        last_end = 0
        for fmeta in live_sorted:
            offset, size = fmeta["offset"], fmeta["size"]
            end = offset + size
            if not (size > 0 and offset >= 0 and end >= offset and end <= src_size):
                raise ValueError(
                    f"Invalid file metadata detected for {fmeta['filename']}"
                )
            if offset < last_end:
                raise ValueError("Invalid archive format (overlapping file content)")
            last_end = end

        if target_version:
            tv = target_version.upper()
            if tv not in ("PFF3", "PFF4"):
                raise ValueError("target_version must be 'PFF3' or 'PFF4'")
            final_magic = tv.encode("ascii")
        else:
            final_magic = self._magic or b"PFF4"

        archive_dir = os.path.dirname(self.path) or "."
        tmp_fd, tmp_path = tempfile.mkstemp(
            prefix="pff_rebuild_", suffix=".pff", dir=archive_dir
        )
        os.close(tmp_fd)

        try:
            with open(self.path, "rb") as src, open(tmp_path, "wb") as dst:
                dst.write(b"\x00" * self.HEADER_SIZE)
                content_ptr = self.HEADER_SIZE
                updated_metadata: List[Dict[str, Any]] = []

                for fmeta in live_sorted:
                    self._bounded_copy(src, dst, fmeta["offset"], fmeta["size"])
                    updated_metadata.append(
                        {
                            "filename": fmeta["filename"],
                            "size": fmeta["size"],
                            "timestamp": fmeta["timestamp"],
                            "offset": content_ptr,
                            "flag": 0,
                        }
                    )
                    content_ptr += fmeta["size"]

                for new_path in new_files_paths:
                    size = os.path.getsize(new_path)
                    if size <= 0:
                        continue
                    with open(new_path, "rb") as nf:
                        remaining = size
                        while remaining > 0:
                            chunk = nf.read(min(self.READ_CHUNK, remaining))
                            if not chunk:
                                raise IOError(f"Unexpected EOF in new file {new_path}")
                            dst.write(chunk)
                            remaining -= len(chunk)
                    updated_metadata.append(
                        {
                            "filename": os.path.basename(new_path),
                            "size": size,
                            "timestamp": int(os.stat(new_path).st_mtime),
                            "offset": content_ptr,
                            "flag": 0,
                        }
                    )
                    content_ptr += size

                new_offset_mapping = content_ptr

                for m in updated_metadata:
                    m["metadata_pos"] = dst.tell()
                    name_bytes = m["filename"].encode("utf-8")[:15].ljust(16, b"\x00")
                    dst.write(
                        struct.pack(
                            self.METADATA_FORMAT,
                            m["flag"],
                            m["offset"],
                            m["size"],
                            m["timestamp"],
                            name_bytes,
                        )
                    )

                # Footer: write exactly what we read (preserves non-null prefix variants)
                dst.write(footer_data)

                # Finalize header
                dst.seek(0)
                dst.write(header_first4)
                dst.write(final_magic)
                dst.write(struct.pack("<I", len(updated_metadata)))
                dst.write(self.CONTENT_MARKER)
                dst.write(struct.pack("<I", new_offset_mapping))

            shutil.move(tmp_path, self.path)
            self._magic = final_magic
            return updated_metadata
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    def add_files(
        self,
        files_to_add: List[Dict[str, str]],
        resolution: str,
        target_version: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if not files_to_add:
            return []

        original_files, _ = self.parse()
        live_files = [
            f for f in original_files if not f.get("is_dead") and f.get("valid")
        ]
        existing_filenames = {f["filename"] for f in live_files}
        new_file_paths: List[str] = []

        if resolution == "overwrite":
            overwrite_names = {os.path.basename(f["path"]) for f in files_to_add}
            live_files = [f for f in live_files if f["filename"] not in overwrite_names]
            new_file_paths = [f["path"] for f in files_to_add]
        elif resolution == "skip":
            for file_info in files_to_add:
                basename = os.path.basename(file_info["path"])
                if basename not in existing_filenames:
                    new_file_paths.append(file_info["path"])
        else:
            new_file_paths = [f["path"] for f in files_to_add]

        return self._rebuild_archive(
            live_files, new_file_paths, target_version=target_version
        )

    def rename_file(self, metadata_pos: int, new_name: str):
        if len(new_name.encode("utf-8")) > 15:
            raise ValueError("New name is too long (max 15 UTF-8 bytes).")
        name_bytes = new_name.encode("utf-8").ljust(16, b"\x00")
        with open(self.path, "r+b") as f:
            f.seek(metadata_pos + 16)
            f.write(name_bytes)

    def mark_files_dead(self, metadata_positions: List[int]):
        dead_name_bytes = self.DEAD_SPACE_MARKER.encode("utf-8").ljust(16, b"\x00")
        with open(self.path, "r+b") as f:
            for pos in metadata_positions:
                f.seek(pos)
                f.write(struct.pack("<I", 1))
                f.seek(pos + 16)
                f.write(dead_name_bytes)

    def export_file(self, offset: int, size: int) -> str:
        with tempfile.NamedTemporaryFile(delete=False, prefix="pff_export_") as tmp:
            with open(self.path, "rb") as f:
                self._bounded_copy(f, tmp, offset, size)
            return tmp.name

    def optimize(self, target_version: Optional[str] = None) -> List[Dict[str, Any]]:
        original_files, _ = self.parse()
        live_files = [
            f for f in original_files if not f.get("is_dead") and f.get("valid", True)
        ]

        # If there are dead entries, we must rebuild to compact
        needs_rebuild = len(live_files) != len(original_files)

        # If only a version change is requested and no rebuild needed, only change the magic
        if target_version and not needs_rebuild:
            # change only the 4-byte magic header
            self.change_version(target_version)
            return original_files

        # Otherwise, fall back to normal rebuild behavior (compaction and optional version)
        if not needs_rebuild and not target_version:
            # nothing to do
            return original_files

        return self._rebuild_archive(live_files, target_version=target_version)

    def change_version(self, target_version: str):
        """
        Change only the 4-byte magic in the header to target_version ("PFF3" or "PFF4").
        Does not alter contents, metadata, footer, or offsets.
        """
        tv = target_version.upper()
        if tv not in ("PFF3", "PFF4"):
            raise ValueError("target_version must be 'PFF3' or 'PFF4'")
        final_magic = tv.encode("ascii")

        # Confirm file looks like a PFF before modifying
        with open(self.path, "r+b") as f:
            f.seek(0)
            header = f.read(self.HEADER_SIZE)
            if len(header) < self.HEADER_SIZE:
                raise ValueError("Invalid or incomplete PFF header.")
            # verify header size field and content marker to avoid corrupt writes
            first4 = header[0:4]
            content_marker = header[12:16]
            if first4 != self.HEADER_SIZE_FIELD:
                raise ValueError("Invalid header size field.")
            if content_marker != self.CONTENT_MARKER:
                raise ValueError("Invalid content marker.")
            # Write the new magic at header offset 4
            f.seek(4, os.SEEK_SET)
            f.write(final_magic)

        self._magic = final_magic
        return True
